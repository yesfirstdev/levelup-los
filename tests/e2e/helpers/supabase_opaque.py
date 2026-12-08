"""Opaque-box stdlib HTTP client for local Supabase GoTrue, PostgREST, and RPCs.

Authenticates strictly via public anon key + standard demo user password sign-in.
NEVER uses ``service_role`` or direct Postgres connections. Caches per-persona
JWTs across a pytest session to stay well below GoTrue's ``sign_in_sign_ups``
rate limit (30 per 5 minutes per IP) while also offering uncached login helpers
for explicit authentication and negative-credential tests.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from helpers.config import E2EConfig, assert_not_service_role_key
from helpers.personas import WORKSPACE_ID, Persona, get_persona

AGENT_CONNECTIONS_COLUMNS = (
    "id,user_id,person_id,workspace_id,label,access,"
    "created_at,last_used_at,revoked_at,downline_write_until"
)


@dataclass(frozen=True)
class SupabaseResponse:
    """Normalized HTTP response returned by GoTrue, PostgREST, or RPC calls."""

    status: int
    data: Any
    headers: dict[str, str]
    raw_text: str

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def error_code(self) -> str | None:
        if isinstance(self.data, dict):
            code = self.data.get("code") or self.data.get("error_code") or self.data.get("error")
            return str(code) if code is not None else None
        return None

    @property
    def error_message(self) -> str | None:
        if isinstance(self.data, dict):
            msg = (
                self.data.get("message")
                or self.data.get("error_description")
                or self.data.get("msg")
                or self.data.get("error")
            )
            return str(msg) if msg is not None else None
        return self.raw_text or None


class SupabaseError(RuntimeError):
    """Exception raised when ``raise_for_status=True`` on a non-2xx Supabase response."""

    def __init__(self, response: SupabaseResponse, *, context: str = "") -> None:
        self.response = response
        self.status = response.status
        self.code = response.error_code
        self.message = response.error_message or f"HTTP {response.status}"
        self.details = response.data.get("details") if isinstance(response.data, dict) else None
        self.hint = response.data.get("hint") if isinstance(response.data, dict) else None
        prefix = f"{context}: " if context else ""
        code_part = f" [{self.code}]" if self.code else ""
        super().__init__(f"{prefix}Supabase HTTP {self.status}{code_part}: {self.message}")


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: Any = None,
    timeout: float = 15.0,
) -> SupabaseResponse:
    data_bytes: bytes | None = None
    req_headers = dict(headers)
    if body is not None:
        data_bytes = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    request = urllib.request.Request(url=url, data=data_bytes, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            parsed = _parse_json_maybe(raw)
            return SupabaseResponse(status=resp.status, data=parsed, headers=resp_headers, raw_text=raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        parsed = _parse_json_maybe(raw)
        return SupabaseResponse(status=exc.code, data=parsed, headers=resp_headers, raw_text=raw)


def _parse_json_maybe(raw: str) -> Any:
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return stripped


def _encode_query(params: list[tuple[str, str]]) -> str:
    return urllib.parse.urlencode(params, safe="(),.*:")


class SupabaseSession:
    """Authenticated PostgREST + RPC session bound to a single demo persona."""

    def __init__(
        self,
        *,
        client: SupabaseOpaqueClient,
        persona: Persona,
        access_token: str,
        refresh_token: str,
        user_id: str,
        expires_at: float,
    ) -> None:
        self._client = client
        self.persona = persona
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.user_id = user_id
        self.expires_at = expires_at
        self._auth_session_payload: dict[str, Any] = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": max(0, int(expires_at - time.time())),
            "expires_at": int(expires_at),
            "user": {
                "id": user_id,
                "email": persona.email,
            },
        }

    def _browser_auth_payload(self) -> dict[str, Any]:
        """Return a fresh GoTrue session dict suitable for Supabase JS ``localStorage``."""
        self._client._ensure_fresh_session(self)
        payload = dict(self._auth_session_payload)
        payload["access_token"] = self.access_token
        payload["refresh_token"] = self.refresh_token
        payload.setdefault("token_type", "bearer")
        payload["expires_at"] = int(self.expires_at)
        payload["expires_in"] = max(0, int(self.expires_at - time.time()))
        user_val = payload.get("user")
        if isinstance(user_val, dict):
            user_copy = dict(user_val)
            user_copy.setdefault("id", self.user_id)
            user_copy.setdefault("email", self.persona.email)
            payload["user"] = user_copy
        else:
            payload["user"] = {"id": self.user_id, "email": self.persona.email}
        return payload

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        self._client._ensure_fresh_session(self)
        headers = {
            "apikey": self._client.anon_key,
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def _maybe_raise(
        self,
        resp: SupabaseResponse,
        *,
        raise_for_status: bool,
        context: str,
    ) -> SupabaseResponse:
        if raise_for_status and not resp.ok:
            raise SupabaseError(resp, context=context)
        return resp

    # ------------------------------------------------------------------
    # Raw PostgREST CRUD & RPC primitives
    # ------------------------------------------------------------------
    def select(
        self,
        table: str,
        *,
        columns: str = "*",
        filters: dict[str, str] | None = None,
        order: str | None = None,
        limit: int | None = None,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        params: list[tuple[str, str]] = [("select", columns)]
        if filters:
            for col, expr in filters.items():
                params.append((col, expr))
        if order:
            params.append(("order", order))
        if limit is not None:
            params.append(("limit", str(limit)))
        url = f"{self._client.supabase_url}/rest/v1/{table}?{_encode_query(params)}"
        resp = _http_json("GET", url, headers=self._auth_headers(), timeout=self._client.timeout)
        return self._maybe_raise(resp, raise_for_status=raise_for_status, context=f"SELECT {table}")

    def insert(
        self,
        table: str,
        payload: dict[str, Any] | list[dict[str, Any]],
        *,
        returning: bool = True,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        extra = {"Prefer": "return=representation"} if returning else {"Prefer": "return=minimal"}
        url = f"{self._client.supabase_url}/rest/v1/{table}"
        resp = _http_json(
            "POST",
            url,
            headers=self._auth_headers(extra),
            body=payload,
            timeout=self._client.timeout,
        )
        return self._maybe_raise(resp, raise_for_status=raise_for_status, context=f"INSERT {table}")

    def upsert(
        self,
        table: str,
        payload: dict[str, Any] | list[dict[str, Any]],
        *,
        on_conflict: str,
        returning: bool = True,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        prefer_parts = ["resolution=merge-duplicates"]
        prefer_parts.append("return=representation" if returning else "return=minimal")
        extra = {"Prefer": ",".join(prefer_parts)}
        query = _encode_query([("on_conflict", on_conflict)])
        url = f"{self._client.supabase_url}/rest/v1/{table}?{query}"
        resp = _http_json(
            "POST",
            url,
            headers=self._auth_headers(extra),
            body=payload,
            timeout=self._client.timeout,
        )
        return self._maybe_raise(resp, raise_for_status=raise_for_status, context=f"UPSERT {table}")

    def update(
        self,
        table: str,
        patch: dict[str, Any],
        *,
        filters: dict[str, str],
        returning: bool = True,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        if not filters:
            raise ValueError("Refusing unfiltered UPDATE; provide explicit PostgREST filters.")
        extra = {"Prefer": "return=representation"} if returning else {"Prefer": "return=minimal"}
        query = _encode_query(list(filters.items()))
        url = f"{self._client.supabase_url}/rest/v1/{table}?{query}"
        resp = _http_json(
            "PATCH",
            url,
            headers=self._auth_headers(extra),
            body=patch,
            timeout=self._client.timeout,
        )
        return self._maybe_raise(resp, raise_for_status=raise_for_status, context=f"UPDATE {table}")

    def delete(
        self,
        table: str,
        *,
        filters: dict[str, str],
        returning: bool = True,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        if not filters:
            raise ValueError("Refusing unfiltered DELETE; provide explicit PostgREST filters.")
        extra = {"Prefer": "return=representation"} if returning else {"Prefer": "return=minimal"}
        query = _encode_query(list(filters.items()))
        url = f"{self._client.supabase_url}/rest/v1/{table}?{query}"
        resp = _http_json(
            "DELETE",
            url,
            headers=self._auth_headers(extra),
            timeout=self._client.timeout,
        )
        return self._maybe_raise(resp, raise_for_status=raise_for_status, context=f"DELETE {table}")

    def rpc(
        self,
        fn: str,
        params: dict[str, Any] | None = None,
        *,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        url = f"{self._client.supabase_url}/rest/v1/rpc/{fn}"
        resp = _http_json(
            "POST",
            url,
            headers=self._auth_headers(),
            body={} if params is None else params,
            timeout=self._client.timeout,
        )
        return self._maybe_raise(resp, raise_for_status=raise_for_status, context=f"RPC {fn}")

    # ------------------------------------------------------------------
    # Domain ergonomics covering F1..F18 (including confirmed A1..A5)
    # ------------------------------------------------------------------
    def get_session(self) -> dict[str, Any]:
        resp = self.rpc("get_session", {})
        if isinstance(resp.data, list):
            if not resp.data:
                raise AssertionError("RPC get_session returned an empty list.")
            return dict(resp.data[0])
        if isinstance(resp.data, dict):
            return dict(resp.data)
        raise AssertionError(f"Unexpected get_session payload: {resp.data!r}")

    def is_app_admin(self) -> bool:
        resp = self.rpc("is_app_admin", {})
        return bool(resp.data)

    def set_upline_privacy(
        self,
        *,
        contacts_access: Literal["edit", "view", "private"] = "edit",
        sales_access: Literal["detailed", "totals_only"] = "detailed",
        recruiting_access: Literal["edit", "view", "private"] = "edit",
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        return self.upsert(
            "upline_privacy",
            {
                "person_id": self.persona.person_id,
                "workspace_id": WORKSPACE_ID,
                "contacts_access": contacts_access,
                "sales_access": sales_access,
                "recruiting_access": recruiting_access,
            },
            on_conflict="person_id",
            raise_for_status=raise_for_status,
        )

    def reset_upline_privacy(self, *, raise_for_status: bool = True) -> SupabaseResponse:
        return self.delete(
            "upline_privacy",
            filters={"person_id": f"eq.{self.persona.person_id}"},
            raise_for_status=raise_for_status,
        )

    def move_pipeline_card(
        self,
        person_id: str,
        to_column: str,
        *,
        revisit_at: str | None = None,
        revisit_note: str | None = None,
        rating: str | None = None,
        hot: bool | None = None,
        source: str | None = None,
        next_column: str | None = None,
        next_step_date: str | None = None,
        next_step_time: str | None = None,
        move_id: str | None = None,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        params: dict[str, Any] = {
            "p_person_id": person_id,
            "p_to": to_column,
        }
        if move_id is not None:
            params["p_move_id"] = move_id
        if next_column is not None:
            params["p_next_column"] = next_column
        if next_step_date is not None:
            params["p_next_step_date"] = next_step_date
        if next_step_time is not None:
            params["p_next_step_time"] = next_step_time
        if source is not None:
            params["p_source"] = source
        if hot is not None:
            params["p_hot"] = hot
        if rating is not None:
            params["p_rating"] = rating
        if revisit_at is not None:
            params["p_revisit_at"] = revisit_at
        if revisit_note is not None:
            params["p_revisit_note"] = revisit_note
        return self.rpc("move_pipeline_card", params, raise_for_status=raise_for_status)

    def move_customer_card(
        self,
        entry_id: str,
        to_column: str,
        *,
        revisit_at: str | None = None,
        revisit_note: str | None = None,
        customer_id: str | None = None,
        next_column: str | None = None,
        next_step_date: str | None = None,
        next_step_time: str | None = None,
        move_id: str | None = None,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        params: dict[str, Any] = {
            "p_entry_id": entry_id,
            "p_to": to_column,
        }
        if move_id is not None:
            params["p_move_id"] = move_id
        if customer_id is not None:
            params["p_customer_id"] = customer_id
        if next_column is not None:
            params["p_next_column"] = next_column
        if next_step_date is not None:
            params["p_next_step_date"] = next_step_date
        if next_step_time is not None:
            params["p_next_step_time"] = next_step_time
        if revisit_at is not None:
            params["p_revisit_at"] = revisit_at
        if revisit_note is not None:
            params["p_revisit_note"] = revisit_note
        return self.rpc("move_customer_card", params, raise_for_status=raise_for_status)

    def downline_monthly_sales_totals(self) -> list[dict[str, Any]]:
        resp = self.rpc("downline_monthly_sales_totals", {})
        return list(resp.data or [])

    def customer_person_counts(
        self,
        owner_ids: list[str],
        date_from: str,
        date_to: str,
    ) -> list[dict[str, Any]]:
        resp = self.rpc(
            "customer_person_counts",
            {
                "p_owner_ids": owner_ids,
                "p_from": date_from,
                "p_to": date_to,
            },
        )
        return list(resp.data or [])

    def pipeline_person_counts(
        self,
        owner_ids: list[str],
        date_from: str,
        date_to: str,
    ) -> list[dict[str, Any]]:
        resp = self.rpc(
            "pipeline_person_counts",
            {
                "p_owner_ids": owner_ids,
                "p_from": date_from,
                "p_to": date_to,
            },
        )
        return list(resp.data or [])

    def archive_contact(
        self,
        person_id: str,
        *,
        archived_at: str | None = None,
        archived_by: str | None = None,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        """Archive a contact via ``people.archived_at`` / ``archived_by`` (A5)."""
        stamp = archived_at or datetime.now(UTC).isoformat()
        actor = archived_by if archived_by is not None else self.persona.person_id
        return self.update(
            "people",
            {"archived_at": stamp, "archived_by": actor},
            filters={"id": f"eq.{person_id}"},
            raise_for_status=raise_for_status,
        )

    def restore_contact(
        self,
        person_id: str,
        *,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        """Restore an archived contact by clearing ``archived_at`` / ``archived_by`` (A5)."""
        return self.update(
            "people",
            {"archived_at": None, "archived_by": None},
            filters={"id": f"eq.{person_id}"},
            raise_for_status=raise_for_status,
        )

    def create_agent_pairing(
        self,
        access: str = "write",
        *,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        """Mint a one-time agent pairing code (A1 supports 'read' | 'write' | 'delete')."""
        return self.rpc(
            "create_agent_pairing",
            {"p_access": access},
            raise_for_status=raise_for_status,
        )

    def set_agent_connection_access(
        self,
        connection_id: str,
        access: str,
        *,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        """Live-update an existing connection's access level ('read'|'write'|'delete') (A1)."""
        return self.rpc(
            "set_agent_connection_access",
            {"p_id": connection_id, "p_access": access},
            raise_for_status=raise_for_status,
        )

    def set_agent_connection_downline_grant(
        self,
        connection_id: str,
        minutes: int | None,
        *,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        """Set or clear the time-boxed downline write/delete grant (max 240 min) (A4)."""
        return self.rpc(
            "set_agent_connection_downline_grant",
            {"p_id": connection_id, "p_minutes": minutes},
            raise_for_status=raise_for_status,
        )

    def revoke_agent_connection(
        self,
        connection_id: str,
        *,
        raise_for_status: bool = True,
    ) -> SupabaseResponse:
        return self.rpc(
            "revoke_agent_connection",
            {"p_id": connection_id},
            raise_for_status=raise_for_status,
        )

    def list_agent_connections(
        self,
        *,
        columns: str | None = None,
    ) -> list[dict[str, Any]]:
        """List caller's agent connections using an explicit non-secret column list (never ``*``)."""
        if columns is None:
            selected = AGENT_CONNECTIONS_COLUMNS
        else:
            selected = columns.strip()
            if not selected:
                raise ValueError(
                    "columns must be a non-empty explicit column list on agent_connections "
                    "(blank select defaults to * in PostgREST, which is forbidden)."
                )
        if "*" in selected:
            raise ValueError(
                "select=* / wildcard selection is forbidden on agent_connections because secret hash "
                "columns are not granted to authenticated users; pass an explicit column list."
            )
        resp = self.select(
            "agent_connections",
            columns=selected,
            order="created_at.desc",
        )
        return list(resp.data or [])

    def list_agent_audit(
        self,
        connection_id: str | None = None,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        filters = {"connection_id": f"eq.{connection_id}"} if connection_id else None
        resp = self.select(
            "agent_audit",
            columns="id,connection_id,person_id,workspace_id,tool,arguments,result,old_values,new_values,at",
            filters=filters,
            order="at.desc",
            limit=limit,
        )
        return list(resp.data or [])


class SupabaseOpaqueClient:
    """Session-caching GoTrue + PostgREST client factory (zero ``service_role``)."""

    def __init__(self, config: E2EConfig, *, timeout: float = 15.0) -> None:
        assert_not_service_role_key(config.anon_key)
        self.config = config
        self.supabase_url = config.supabase_url.rstrip("/")
        self.anon_key = config.anon_key
        self.timeout = timeout
        self._cache: dict[tuple[str, str], SupabaseSession] = {}

    def health(self) -> SupabaseResponse:
        url = f"{self.supabase_url}/auth/v1/health"
        return _http_json(
            "GET",
            url,
            headers={"apikey": self.anon_key, "Accept": "application/json"},
            timeout=self.timeout,
        )

    def sign_in_raw(self, email: str, password: str) -> SupabaseResponse:
        """Uncached GoTrue password sign-in returning the raw ``SupabaseResponse``."""
        url = f"{self.supabase_url}/auth/v1/token?grant_type=password"
        return _http_json(
            "POST",
            url,
            headers={"apikey": self.anon_key, "Accept": "application/json"},
            body={"email": email, "password": password},
            timeout=self.timeout,
        )

    def _build_session(self, persona: Persona, resp: SupabaseResponse) -> SupabaseSession:
        if not resp.ok or not isinstance(resp.data, dict):
            raise SupabaseError(resp, context=f"GoTrue sign_in({persona.email})")
        access_token = str(resp.data.get("access_token") or "")
        refresh_token = str(resp.data.get("refresh_token") or "")
        if not access_token:
            raise SupabaseError(resp, context=f"GoTrue sign_in({persona.email}) missing access_token")
        user_obj = resp.data.get("user") or {}
        user_id = str(user_obj.get("id") or persona.user_id)
        if resp.data.get("expires_at") is not None:
            expires_at = float(resp.data["expires_at"])
        else:
            expires_in = float(resp.data.get("expires_in") or 3600)
            expires_at = time.time() + expires_in
        session = SupabaseSession(
            client=self,
            persona=persona,
            access_token=access_token,
            refresh_token=refresh_token,
            user_id=user_id,
            expires_at=expires_at,
        )
        raw_payload = dict(resp.data)
        raw_payload["access_token"] = access_token
        raw_payload["refresh_token"] = refresh_token
        raw_payload.setdefault("token_type", "bearer")
        raw_payload["expires_at"] = int(expires_at)
        raw_payload.setdefault("expires_in", max(0, int(expires_at - time.time())))
        if isinstance(raw_payload.get("user"), dict):
            user_copy = dict(raw_payload["user"])
            user_copy.setdefault("id", user_id)
            user_copy.setdefault("email", persona.email)
            raw_payload["user"] = user_copy
        else:
            raw_payload["user"] = {"id": user_id, "email": persona.email}
        session._auth_session_payload = raw_payload
        return session

    def sign_in_fresh(self, persona_key: str) -> SupabaseSession:
        """Uncached password sign-in returning a fresh ``SupabaseSession``."""
        persona = get_persona(persona_key)
        resp = self.sign_in_raw(persona.email, persona.password)
        return self._build_session(persona, resp)

    def _ensure_fresh_session(self, session: SupabaseSession) -> None:
        if time.time() < session.expires_at - 60:
            return
        if session.refresh_token:
            url = f"{self.supabase_url}/auth/v1/token?grant_type=refresh_token"
            resp = _http_json(
                "POST",
                url,
                headers={"apikey": self.anon_key, "Accept": "application/json"},
                body={"refresh_token": session.refresh_token},
                timeout=self.timeout,
            )
            if resp.ok and isinstance(resp.data, dict) and resp.data.get("access_token"):
                refreshed = self._build_session(session.persona, resp)
                session.access_token = refreshed.access_token
                session.refresh_token = refreshed.refresh_token
                session.expires_at = refreshed.expires_at
                session._auth_session_payload = dict(refreshed._auth_session_payload)
                return
        # Fallback to password grant if refresh token expired
        fresh = self.sign_in_fresh(session.persona.key)
        session.access_token = fresh.access_token
        session.refresh_token = fresh.refresh_token
        session.expires_at = fresh.expires_at
        session._auth_session_payload = dict(fresh._auth_session_payload)

    def as_persona(self, persona_key: str) -> SupabaseSession:
        """Return a cached (or newly authenticated) session for ``persona_key``."""
        persona = get_persona(persona_key)
        cache_key = (self.supabase_url, persona.email)
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._ensure_fresh_session(cached)
            return cached
        session = self.sign_in_fresh(persona.key)
        self._cache[cache_key] = session
        return session

    def clear_cache(self) -> None:
        self._cache.clear()

    def close(self) -> None:
        self._cache.clear()
