"""Opaque-box stdlib HTTP, MCP JSON-RPC 2.0, and OAuth 2.1 client for Connected Agents.

Uses Python stdlib only (``urllib.request``, ``json``, ``hashlib``, ``base64``,
``secrets``, ``re``) so it runs identically in every Python 3.12 environment.
Supports full F17 + confirmed A1..A5 F18 flows (3-level access, ``crm:delete``,
``destructiveHint`` inspection, zero-secret-leak recursive assertions, and
automatic connection revocation on teardown to honor the 10-connection cap).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from helpers.config import E2EConfig
from helpers.personas import SEEDED_SECRET_IDS

if TYPE_CHECKING:
    from helpers.supabase_opaque import SupabaseOpaqueClient, SupabaseSession

AccessLevel = Literal["read", "write", "delete"]

_PKCE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"

_FORBIDDEN_KEY_RE = re.compile(
    r"(?:ibo|ltd)[_\s-]?(?:numbers?(?![A-Za-z0-9])|#)",
    re.IGNORECASE,
)

_SECRET_ID_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(?:IBO|LTD)-\d{3,}(?![A-Za-z0-9])",
    re.IGNORECASE,
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent urllib from automatically chasing 3xx redirects when inspecting OAuth flows."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


@dataclass(frozen=True)
class AgentResponse:
    """Normalized HTTP response returned by the Agent Connector surface."""

    status: int
    body: Any
    headers: dict[str, str]
    raw_text: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


@dataclass(frozen=True)
class McpResult:
    """Parsed JSON-RPC 2.0 response from ``POST /mcp``."""

    http_status: int
    jsonrpc_id: int | str | None
    result: Any | None
    error: dict[str, Any] | None
    is_tool_error: bool
    text: str | None
    parsed_json: Any | None
    raw: AgentResponse


@dataclass
class AgentConnectionHandle:
    """Tracked agent connection handle cleaned up automatically during test teardown."""

    connection_id: str
    connection_key: str
    access: str
    label: str
    owner_persona: str
    refresh_token: str | None = None
    _session: SupabaseSession | None = None


@dataclass(frozen=True)
class PkcePair:
    """RFC 7636 PKCE verifier and S256 challenge pair."""

    verifier: str
    challenge: str
    method: str = "S256"


def generate_pkce(length: int = 64) -> PkcePair:
    """Generate a compliant RFC 7636 PKCE verifier (43..128 chars) and ``S256`` challenge."""
    if not (43 <= length <= 128):
        raise ValueError("PKCE code_verifier length must be between 43 and 128 characters.")
    verifier = "".join(secrets.choice(_PKCE_ALPHABET) for _ in range(length))
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return PkcePair(verifier=verifier, challenge=challenge, method="S256")


def _parse_json_maybe(raw: str) -> Any:
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return stripped


def _extract_tools_list(tools_result: Any) -> list[dict[str, Any]]:
    if isinstance(tools_result, McpResult):
        if isinstance(tools_result.result, dict) and isinstance(tools_result.result.get("tools"), list):
            return list(tools_result.result["tools"])
        raise AssertionError(
            f"McpResult does not contain a result.tools list: error={tools_result.error!r}, result={tools_result.result!r}"
        )
    if isinstance(tools_result, AgentResponse):
        return _extract_tools_list(tools_result.body)
    if isinstance(tools_result, dict):
        if isinstance(tools_result.get("tools"), list):
            return list(tools_result["tools"])
        if isinstance(tools_result.get("result"), dict) and isinstance(tools_result["result"].get("tools"), list):
            return list(tools_result["result"]["tools"])
    if isinstance(tools_result, list):
        return list(tools_result)
    raise TypeError(f"Unsupported tools_result payload type: {type(tools_result).__name__}")


def get_tool_annotations(tools_result: Any, tool_name: str) -> dict[str, Any]:
    """Return the ``annotations`` dict for ``tool_name`` from an MCP ``tools/list`` payload."""
    tools = _extract_tools_list(tools_result)
    for tool in tools:
        if isinstance(tool, dict) and tool.get("name") == tool_name:
            annotations = tool.get("annotations")
            return dict(annotations) if isinstance(annotations, dict) else {}
    available = sorted(str(t.get("name")) for t in tools if isinstance(t, dict) and t.get("name"))
    raise KeyError(f"Tool {tool_name!r} not found in tools list. Available: {available}")


def assert_destructive_hint(tools_result: Any, tool_name: str, expected: bool = True) -> None:
    """Assert that MCP ``tools/list`` advertises ``annotations.destructiveHint == expected``."""
    annotations = get_tool_annotations(tools_result, tool_name)
    actual = annotations.get("destructiveHint")
    if actual is not expected:
        raise AssertionError(
            f"Expected tool {tool_name!r} annotations.destructiveHint={expected!r}, "
            f"got {actual!r} (annotations={annotations!r})"
        )
    if expected and annotations.get("readOnlyHint") is True:
        raise AssertionError(
            f"Destructive tool {tool_name!r} must not advertise readOnlyHint=True "
            f"(annotations={annotations!r})"
        )


def _check_secret_text(
    text: str,
    *,
    path: str,
    context: str,
    forbidden_values: Sequence[str],
    leaks: list[str],
) -> None:
    lowered = text.lower()
    for secret_val in forbidden_values:
        if secret_val.lower() in lowered:
            leaks.append(f"{path}: leaked secret value {secret_val!r} in {context} {text[:120]!r}")
    for match in _SECRET_ID_PATTERN.finditer(text):
        token = match.group(0)
        if all(token.lower() != s.lower() for s in forbidden_values):
            leaks.append(f"{path}: leaked ID-number pattern {token!r} in {context} {text[:120]!r}")
    for match in _FORBIDDEN_KEY_RE.finditer(text):
        field_tok = match.group(0)
        leaks.append(f"{path}: forbidden secret field reference {field_tok!r} in {context} {text[:120]!r}")


def _walk_for_secret_leaks(
    obj: Any,
    *,
    path: str,
    forbidden_values: Sequence[str],
    leaks: list[str],
    depth: int = 0,
) -> None:
    if isinstance(obj, McpResult):
        _walk_for_secret_leaks(
            obj.result, path=f"{path}.result", forbidden_values=forbidden_values, leaks=leaks, depth=depth
        )
        _walk_for_secret_leaks(
            obj.error, path=f"{path}.error", forbidden_values=forbidden_values, leaks=leaks, depth=depth
        )
        if obj.text is not None:
            _walk_for_secret_leaks(
                obj.text, path=f"{path}.text", forbidden_values=forbidden_values, leaks=leaks, depth=depth
            )
        if obj.parsed_json is not None:
            _walk_for_secret_leaks(
                obj.parsed_json,
                path=f"{path}.parsed_json",
                forbidden_values=forbidden_values,
                leaks=leaks,
                depth=depth,
            )
        if obj.raw is not None:
            _walk_for_secret_leaks(
                obj.raw, path=f"{path}.raw", forbidden_values=forbidden_values, leaks=leaks, depth=depth
            )
        return
    if isinstance(obj, AgentResponse):
        _walk_for_secret_leaks(
            obj.body, path=f"{path}.body", forbidden_values=forbidden_values, leaks=leaks, depth=depth
        )
        if obj.raw_text:
            _walk_for_secret_leaks(
                obj.raw_text,
                path=f"{path}.raw_text",
                forbidden_values=forbidden_values,
                leaks=leaks,
                depth=depth,
            )
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_str = str(k)
            if _FORBIDDEN_KEY_RE.search(key_str):
                leaks.append(f"{path}.{key_str}: forbidden secret key {key_str!r}")
            lowered_key = key_str.lower()
            for secret_val in forbidden_values:
                if secret_val.lower() in lowered_key:
                    leaks.append(
                        f"{path}.{key_str}: leaked secret value {secret_val!r} in key {key_str!r}"
                    )
            for match in _SECRET_ID_PATTERN.finditer(key_str):
                token = match.group(0)
                if all(token.lower() != s.lower() for s in forbidden_values):
                    leaks.append(
                        f"{path}.{key_str}: leaked ID-number pattern {token!r} in key {key_str!r}"
                    )
            _walk_for_secret_leaks(
                v, path=f"{path}.{key_str}", forbidden_values=forbidden_values, leaks=leaks, depth=depth
            )
        return
    if isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _walk_for_secret_leaks(
                item, path=f"{path}[{idx}]", forbidden_values=forbidden_values, leaks=leaks, depth=depth
            )
        return
    if isinstance(obj, str):
        _check_secret_text(
            obj,
            path=path,
            context="text",
            forbidden_values=forbidden_values,
            leaks=leaks,
        )
        # Also recursively inspect JSON-stringified & double-encoded JSON payloads
        stripped = obj.strip()
        if depth < 8 and (
            (stripped.startswith("{") and stripped.endswith("}"))
            or (stripped.startswith("[") and stripped.endswith("]"))
            or (len(stripped) >= 2 and stripped.startswith('"') and stripped.endswith('"'))
        ):
            try:
                nested = json.loads(stripped)
            except json.JSONDecodeError:
                nested = None
            if nested is not None and nested != obj:
                _walk_for_secret_leaks(
                    nested,
                    path=f"{path}<json>",
                    forbidden_values=forbidden_values,
                    leaks=leaks,
                    depth=depth + 1,
                )


def assert_no_secret_leak(payload: Any, *, extra_secrets: Sequence[str] = ()) -> None:
    """Assert zero IBO#/LTD# field keys or values leak anywhere in a response or audit record."""
    if isinstance(extra_secrets, (str, bytes)):
        raise TypeError(
            "extra_secrets must be a sequence of strings (e.g. ['CUSTOM-SECRET']), not a bare str/bytes."
        )
    forbidden = tuple(
        dict.fromkeys(
            val.strip()
            for val in (*SEEDED_SECRET_IDS, *extra_secrets)
            if isinstance(val, str) and val.strip()
        )
    )
    leaks: list[str] = []
    _walk_for_secret_leaks(payload, path="$", forbidden_values=forbidden, leaks=leaks)
    if leaks:
        deduped = list(dict.fromkeys(leaks))
        formatted = "\n".join(f"  - {item}" for item in deduped)
        raise AssertionError(
            f"Secret IBO#/LTD# leak detected in agent payload ({len(deduped)}):\n{formatted}"
        )


class AgentClient:
    """Opaque-box client for Agent Connector pairing, HTTP tools, MCP 2.0, and OAuth 2.1."""

    def __init__(self, config: E2EConfig, *, timeout: float = 15.0) -> None:
        self.config = config
        self.base_url = config.agent_url.rstrip("/")
        self.timeout = timeout
        self._rpc_id = 0
        self._tracked_connections: list[AgentConnectionHandle] = []

    @property
    def tracked_connections(self) -> tuple[AgentConnectionHandle, ...]:
        return tuple(self._tracked_connections)

    def _next_rpc_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    def http_request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        form_body: dict[str, str] | None = None,
        raw_body: str | bytes | None = None,
        allow_redirects: bool = False,
    ) -> AgentResponse:
        """Issue a raw HTTP request relative to ``self.base_url`` (or absolute URL)."""
        url = path if path.startswith(("http://", "https://")) else f"{self.base_url}{path}"
        req_headers: dict[str, str] = {"Accept": "application/json"}
        if headers:
            req_headers.update(headers)

        data_bytes: bytes | None = None
        if raw_body is not None:
            data_bytes = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
            req_headers.setdefault("Content-Type", "application/json")
        elif form_body is not None:
            data_bytes = urllib.parse.urlencode(form_body).encode("utf-8")
            req_headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            data_bytes = json.dumps(json_body).encode("utf-8")
            req_headers["Content-Type"] = "application/json"

        request = urllib.request.Request(url=url, data=data_bytes, headers=req_headers, method=method)
        opener = urllib.request.urlopen if allow_redirects else _NO_REDIRECT_OPENER.open
        try:
            with opener(request, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return AgentResponse(
                    status=resp.status,
                    body=_parse_json_maybe(raw),
                    headers=resp_headers,
                    raw_text=raw,
                )
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            return AgentResponse(
                status=exc.code,
                body=_parse_json_maybe(raw),
                headers=resp_headers,
                raw_text=raw,
            )

    # ------------------------------------------------------------------
    # Reachability / readiness probe
    # ------------------------------------------------------------------
    def probe(self) -> dict[str, Any]:
        """Non-mutating probe distinguishing unreachable vs 503 unconfigured vs live (+ OAuth)."""
        try:
            tools_resp = self.http_request("GET", "/tools")
        except Exception as exc:  # noqa: BLE001
            return {
                "reachable": False,
                "configured": False,
                "oauth_enabled": False,
                "status": None,
                "detail": f"Agent endpoint unreachable at {self.base_url}: {exc}",
            }

        if tools_resp.status in (500, 502, 504):
            return {
                "reachable": False,
                "configured": False,
                "oauth_enabled": False,
                "status": tools_resp.status,
                "detail": (
                    f"Agent runtime returned HTTP {tools_resp.status} at {self.base_url} "
                    "(edge runtime may be stopped)"
                ),
            }

        if tools_resp.status == 503:
            err = tools_resp.body.get("error") if isinstance(tools_resp.body, dict) else None
            msg = tools_resp.body.get("message") if isinstance(tools_resp.body, dict) else tools_resp.raw_text
            return {
                "reachable": True,
                "configured": False,
                "oauth_enabled": False,
                "status": 503,
                "detail": f"Agent connector unconfigured ({err or '503'}): {msg}",
            }

        # Live unauthenticated GET /tools answers 401 invalid_key
        oauth_enabled = False
        try:
            oauth_resp = self.discover_auth_server()
            oauth_enabled = oauth_resp.status == 200
        except Exception:  # noqa: BLE001
            oauth_enabled = False

        return {
            "reachable": True,
            "configured": tools_resp.status in (200, 401),
            "oauth_enabled": oauth_enabled,
            "status": tools_resp.status,
            "detail": f"Agent endpoint live at {self.base_url} (status={tools_resp.status}, oauth={oauth_enabled})",
        }

    # ------------------------------------------------------------------
    # Pairing & Plain HTTP Surface
    # ------------------------------------------------------------------
    def track_connection(self, handle: AgentConnectionHandle) -> AgentConnectionHandle:
        self._tracked_connections.append(handle)
        return handle

    def pair(
        self,
        code: str,
        label: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> AgentResponse:
        return self.http_request(
            "POST",
            "/pair",
            headers=extra_headers,
            json_body={"code": code, "label": label},
        )

    def pair_for_persona(
        self,
        session: SupabaseSession,
        *,
        access: AccessLevel = "write",
        label: str = "E2E Agent",
    ) -> AgentConnectionHandle:
        """Create a pairing code via ``session``, exchange via ``POST /pair``, and register teardown."""
        pairing = session.create_agent_pairing(access=access, raise_for_status=True)
        if not isinstance(pairing.data, dict) or not pairing.data.get("code"):
            raise AssertionError(f"create_agent_pairing did not return a code: {pairing.data!r}")
        code = str(pairing.data["code"])
        resp = self.pair(code, label)
        if resp.status != 201 or not isinstance(resp.body, dict):
            raise AssertionError(
                f"POST /pair failed with HTTP {resp.status}: {resp.body!r}"
            )
        conn = resp.body.get("connection") or {}
        handle = AgentConnectionHandle(
            connection_id=str(conn.get("id") or ""),
            connection_key=str(resp.body.get("connection_key") or ""),
            access=str(conn.get("access") or access),
            label=str(conn.get("label") or label),
            owner_persona=session.persona.key,
            _session=session,
        )
        if not handle.connection_id or not handle.connection_key:
            raise AssertionError(f"POST /pair missing connection id/key: {resp.body!r}")
        return self.track_connection(handle)

    def list_tools_http(
        self,
        key: str | None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> AgentResponse:
        headers: dict[str, str] = {}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        if extra_headers:
            headers.update(extra_headers)
        return self.http_request("GET", "/tools", headers=headers)

    def call_tool_http(
        self,
        key: str | None,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> AgentResponse:
        headers: dict[str, str] = {}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        if extra_headers:
            headers.update(extra_headers)
        return self.http_request(
            "POST",
            f"/tools/{urllib.parse.quote(tool_name, safe='')}",
            headers=headers,
            json_body={} if arguments is None else arguments,
        )

    # ------------------------------------------------------------------
    # MCP JSON-RPC 2.0 Surface (POST /mcp)
    # ------------------------------------------------------------------
    def mcp_raw(
        self,
        key: str | None,
        payload: dict[str, Any] | list[dict[str, Any]] | None = None,
        *,
        protocol_version: str | None = "2025-11-25",
        extra_headers: dict[str, str] | None = None,
        raw_body: str | bytes | None = None,
    ) -> AgentResponse:
        headers: dict[str, str] = {}
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        if protocol_version is not None:
            headers["MCP-Protocol-Version"] = protocol_version
        if extra_headers:
            headers.update(extra_headers)
        return self.http_request(
            "POST",
            "/mcp",
            headers=headers,
            json_body=None if raw_body is not None else payload,
            raw_body=raw_body,
        )

    def _parse_mcp_result(self, resp: AgentResponse) -> McpResult:
        body = resp.body if isinstance(resp.body, dict) else {}
        jsonrpc_id = body.get("id")
        error = body.get("error") if isinstance(body.get("error"), dict) else None
        result = body.get("result")
        is_tool_error = False
        text: str | None = None
        parsed_json: Any | None = None
        if isinstance(result, dict):
            is_tool_error = result.get("isError") is True
            content = result.get("content")
            if isinstance(content, list) and content:
                first = content[0]
                if isinstance(first, dict) and isinstance(first.get("text"), str):
                    text = first["text"]
                    stripped = text.strip()
                    if stripped.startswith(("{", "[")):
                        try:
                            parsed_json = json.loads(stripped)
                        except json.JSONDecodeError:
                            parsed_json = None
        return McpResult(
            http_status=resp.status,
            jsonrpc_id=jsonrpc_id,
            result=result,
            error=error,
            is_tool_error=is_tool_error,
            text=text,
            parsed_json=parsed_json,
            raw=resp,
        )

    def mcp_initialize(
        self,
        key: str,
        *,
        protocol_version: str = "2025-11-25",
        client_name: str = "e2e-harness",
        client_version: str = "1.0.0",
    ) -> McpResult:
        resp = self.mcp_raw(
            key,
            {
                "jsonrpc": "2.0",
                "id": self._next_rpc_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": protocol_version,
                    "capabilities": {},
                    "clientInfo": {"name": client_name, "version": client_version},
                },
            },
            protocol_version=protocol_version,
        )
        return self._parse_mcp_result(resp)

    def mcp_ping(self, key: str) -> McpResult:
        resp = self.mcp_raw(
            key,
            {"jsonrpc": "2.0", "id": self._next_rpc_id(), "method": "ping"},
        )
        return self._parse_mcp_result(resp)

    def mcp_list_tools(self, key: str) -> McpResult:
        resp = self.mcp_raw(
            key,
            {"jsonrpc": "2.0", "id": self._next_rpc_id(), "method": "tools/list"},
        )
        return self._parse_mcp_result(resp)

    def mcp_call_tool(
        self,
        key: str,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> McpResult:
        resp = self.mcp_raw(
            key,
            {
                "jsonrpc": "2.0",
                "id": self._next_rpc_id(),
                "method": "tools/call",
                "params": {
                    "name": name,
                    "arguments": {} if arguments is None else arguments,
                },
            },
        )
        return self._parse_mcp_result(resp)

    def mcp_notify(
        self,
        key: str,
        method: str = "notifications/initialized",
        params: dict[str, Any] | None = None,
        *,
        protocol_version: str | None = "2025-11-25",
    ) -> AgentResponse:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        return self.mcp_raw(key, payload, protocol_version=protocol_version)

    # ------------------------------------------------------------------
    # OAuth 2.1 Discovery, DCR, Authorization URL, Token, Revocation
    # ------------------------------------------------------------------
    def discover_protected_resource(self, *, subpath_mcp: bool = False) -> AgentResponse:
        suffix = "/mcp" if subpath_mcp else ""
        return self.http_request("GET", f"/.well-known/oauth-protected-resource{suffix}")

    def discover_auth_server(self, *, oidc: bool = False) -> AgentResponse:
        path = "/.well-known/openid-configuration" if oidc else "/.well-known/oauth-authorization-server"
        return self.http_request("GET", path)

    def oauth_register(
        self,
        redirect_uris: list[str],
        *,
        client_name: str = "E2E OAuth Client",
        token_endpoint_auth_method: str = "none",
        extra_fields: dict[str, Any] | None = None,
    ) -> AgentResponse:
        body: dict[str, Any] = {
            "redirect_uris": redirect_uris,
            "client_name": client_name,
            "token_endpoint_auth_method": token_endpoint_auth_method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }
        if extra_fields:
            body.update(extra_fields)
        return self.http_request("POST", "/oauth/register", json_body=body)

    def build_authorize_url(
        self,
        app_base_url: str,
        *,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        state: str,
        scope: str = "crm:write",
        resource: str | None = None,
        code_challenge_method: str = "S256",
    ) -> str:
        """Build the ``/oauth/authorize`` consent URL (supports ``crm:read``/``crm:write``/``crm:delete``)."""
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
            "state": state,
            "scope": scope,
        }
        if resource is not None:
            params["resource"] = resource
        return f"{app_base_url.rstrip('/')}/oauth/authorize?{urllib.parse.urlencode(params)}"

    def oauth_exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        client_id: str,
        resource: str | None = None,
        as_json: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> AgentResponse:
        fields: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
        }
        if resource is not None:
            fields["resource"] = resource
        if as_json:
            return self.http_request("POST", "/oauth/token", headers=extra_headers, json_body=fields)
        return self.http_request("POST", "/oauth/token", headers=extra_headers, form_body=fields)

    def oauth_refresh(
        self,
        *,
        refresh_token: str,
        client_id: str | None = None,
        resource: str | None = None,
        as_json: bool = False,
    ) -> AgentResponse:
        fields: dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        if client_id is not None:
            fields["client_id"] = client_id
        if resource is not None:
            fields["resource"] = resource
        if as_json:
            return self.http_request("POST", "/oauth/token", json_body=fields)
        return self.http_request("POST", "/oauth/token", form_body=fields)

    def oauth_revoke(
        self,
        token: str,
        *,
        client_id: str | None = None,
        as_json: bool = False,
    ) -> AgentResponse:
        fields: dict[str, str] = {"token": token}
        if client_id is not None:
            fields["client_id"] = client_id
        if as_json:
            return self.http_request("POST", "/oauth/revoke", json_body=fields)
        return self.http_request("POST", "/oauth/revoke", form_body=fields)

    # ------------------------------------------------------------------
    # Inspection, Security Assertions & Guaranteed Teardown
    # ------------------------------------------------------------------
    @staticmethod
    def get_tool_annotations(tools_result: Any, tool_name: str) -> dict[str, Any]:
        return get_tool_annotations(tools_result, tool_name)

    @staticmethod
    def assert_destructive_hint(tools_result: Any, tool_name: str, expected: bool = True) -> None:
        assert_destructive_hint(tools_result, tool_name, expected=expected)

    @staticmethod
    def assert_no_secret_leak(payload: Any, *, extra_secrets: Sequence[str] = ()) -> None:
        assert_no_secret_leak(payload, extra_secrets=extra_secrets)

    def revoke_all_tracked(self, supabase_client: SupabaseOpaqueClient | None = None) -> list[str]:
        """Revoke every connection tracked on this client so tests never hit the 10-connection cap."""
        revoked: list[str] = []
        handles = list(self._tracked_connections)
        self._tracked_connections.clear()
        for handle in reversed(handles):
            revoked_via_supabase = False
            if handle.connection_id:
                # Fall through to OAuth token revocation if Supabase session lookup/RPC fails.
                with contextlib.suppress(Exception):
                    session = handle._session
                    if session is None and supabase_client is not None and handle.owner_persona:
                        session = supabase_client.as_persona(handle.owner_persona)
                    if session is not None:
                        resp = session.revoke_agent_connection(
                            handle.connection_id,
                            raise_for_status=False,
                        )
                        if resp.status in (200, 204, 404):
                            revoked.append(handle.connection_id)
                            revoked_via_supabase = True

            if revoked_via_supabase:
                continue

            # Best-effort idempotent teardown across partial failures.
            with contextlib.suppress(Exception):
                if handle.refresh_token:
                    revoke_resp = self.oauth_revoke(handle.refresh_token)
                    if revoke_resp.ok:
                        revoked.append(handle.connection_id or handle.refresh_token)
                elif handle.connection_key:
                    revoke_resp = self.oauth_revoke(handle.connection_key)
                    if revoke_resp.ok:
                        revoked.append(handle.connection_id or handle.connection_key)
        return revoked
