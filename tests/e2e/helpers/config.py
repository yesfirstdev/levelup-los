"""Immutable configuration loader for the opaque-box E2E harness.

Resolves URLs and the public anon key strictly from CLI overrides, environment
variables, optional repo-local ``.env.local``, or the standard local CLI public
anon key. Explicitly refuses any ``service_role`` or secret key so opaque-box
tests can never bypass Row Level Security.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

DataMode = Literal["local", "supabase"]

DEFAULT_BASE_URL = "http://127.0.0.1:5173"
DEFAULT_SUPABASE_URL = "http://127.0.0.1:54321"
DEFAULT_CHROME_PATH = "/usr/bin/google-chrome-stable"
DEFAULT_TIMEOUT_MS = 15_000

FEATURE_CODES: tuple[str, ...] = tuple(f"F{i}" for i in range(1, 19))
VALID_FEATURE_CODES: frozenset[str] = frozenset(FEATURE_CODES)
VALID_MODES: frozenset[str] = frozenset({"both", "local", "supabase"})

# Deterministic public local-development anon key issued by the local Supabase CLI.
# Matches vitest.integration.config.ts and contains role="anon" only.
DEFAULT_LOCAL_ANON_KEY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJpc3MiOiJzdXBhYmFzZS1kZW1vIiwicm9sZSI6ImFub24iLCJleHAiOjE5ODM4MTI5OTZ9."
    "CRXP1A7WOeoJeXxjNni43kdQwgnWNReilDMblYTn_I0"
)

_PLACEHOLDER_PREFIXES = ("your-", "replace-", "<", "changeme", "example-")


def extract_feature_codes(mark: Any, *, nodeid: str = "<unknown>") -> set[str]:
    """Extract and validate ``F1``..``F18`` codes from ``@pytest.mark.feature(...)``.

    Accepts positional arguments and the documented ``code=`` keyword argument.
    Raises ``ValueError`` on empty markers, unrecognized kwargs, or invalid codes.
    """
    unexpected = set(mark.kwargs.keys()) - {"code"}
    if unexpected:
        raise ValueError(
            f"{nodeid}: unexpected keyword argument(s) {sorted(unexpected)!r} in "
            "@pytest.mark.feature(...); only 'code' is supported."
        )

    raw_values: list[Any] = list(mark.args)
    if "code" in mark.kwargs:
        kw_val = mark.kwargs["code"]
        if isinstance(kw_val, (list, tuple, set, frozenset)):
            raw_values.extend(kw_val)
        else:
            raw_values.append(kw_val)

    if not raw_values:
        raise ValueError(
            f"{nodeid}: empty @pytest.mark.feature() marker; expected one or more codes F1..F18."
        )

    codes: set[str] = set()
    for val in raw_values:
        if not isinstance(val, str):
            raise ValueError(  # noqa: TRY004
                f"{nodeid}: invalid @pytest.mark.feature({val!r}); expected string code F1..F18."
            )
        code = val.strip().upper()
        if code not in VALID_FEATURE_CODES:
            raise ValueError(
                f"{nodeid}: invalid @pytest.mark.feature({val!r}); expected F1..F18."
            )
        codes.add(code)
    return codes


def extract_mode_kinds(mark: Any, *, nodeid: str = "<unknown>") -> set[str]:
    """Extract and validate mode values from ``@pytest.mark.mode(...)``.

    Accepts positional arguments and the documented ``kind=`` keyword argument.
    Raises ``ValueError`` on empty markers, unrecognized kwargs, or invalid modes.
    """
    unexpected = set(mark.kwargs.keys()) - {"kind"}
    if unexpected:
        raise ValueError(
            f"{nodeid}: unexpected keyword argument(s) {sorted(unexpected)!r} in "
            "@pytest.mark.mode(...); only 'kind' is supported."
        )

    raw_values: list[Any] = list(mark.args)
    if "kind" in mark.kwargs:
        kw_val = mark.kwargs["kind"]
        if isinstance(kw_val, (list, tuple, set, frozenset)):
            raw_values.extend(kw_val)
        else:
            raw_values.append(kw_val)

    if not raw_values:
        raise ValueError(
            f"{nodeid}: empty @pytest.mark.mode() marker; expected both|local|supabase."
        )

    modes: set[str] = set()
    for val in raw_values:
        if not isinstance(val, str):
            raise ValueError(  # noqa: TRY004
                f"{nodeid}: invalid @pytest.mark.mode({val!r}); expected both|local|supabase."
            )
        kind = val.strip().lower()
        if kind not in VALID_MODES:
            raise ValueError(
                f"{nodeid}: invalid @pytest.mark.mode({val!r}); expected both|local|supabase."
            )
        modes.add(kind)
    return modes


def resolve_repo_root() -> Path:
    """Resolve the repository root dynamically without hardcoding directory names."""
    here = Path(__file__).resolve()
    # Expected layout: <repo>/tests/e2e/helpers/config.py
    candidate = here.parents[3]
    if (candidate / "tests" / "e2e").is_dir():
        return candidate
    for parent in here.parents:
        if (parent / "package.json").is_file() and (parent / "tests" / "e2e").is_dir():
            return parent
    return candidate


def _decode_jwt_payload(token: str) -> dict[str, Any] | None:
    """Best-effort decode of a JWT payload segment without external libraries."""
    parts = token.strip().split(".")
    if len(parts) != 3:
        return None
    payload_b64 = parts[1]
    padding = "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode((payload_b64 + padding).encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, UnicodeDecodeError, TypeError):
        return None


def assert_not_service_role_key(key: str) -> None:
    """Reject any service_role JWT or secret API key to preserve opaque-box RLS."""
    stripped = (key or "").strip()
    if not stripped:
        raise ValueError("Supabase anon key must be a non-empty string.")
    if stripped.lower().startswith("sb_secret_"):
        raise ValueError(
            "Refusing secret key in opaque-box E2E harness; only anon/publishable keys are permitted."
        )
    payload = _decode_jwt_payload(stripped)
    if payload is not None:
        role = str(payload.get("role", "")).strip().lower()
        if role == "service_role":
            raise ValueError(
                "Refusing service_role JWT in opaque-box E2E harness; only anon keys are permitted."
            )


def _read_env_local(repo_root: Path | None = None) -> dict[str, str]:
    """Read simple KEY=VALUE entries from repo .env.local (never reads service keys)."""
    root = repo_root or resolve_repo_root()
    env_file = root / ".env.local"
    if not env_file.is_file():
        return {}
    values: dict[str, str] = {}
    try:
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if key not in ("VITE_SUPABASE_URL", "VITE_SUPABASE_ANON_KEY", "VITE_DATA_SOURCE"):
                continue
            val = val.strip().strip('"').strip("'")
            if val:
                values[key] = val
    except OSError:
        return {}
    return values


def _is_usable_value(value: str | None) -> bool:
    if not value:
        return False
    lowered = value.strip().lower()
    if not lowered:
        return False
    return not any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _first_non_blank(*candidates: str | None, default: str) -> str:
    for candidate in candidates:
        if candidate is not None:
            stripped = candidate.strip()
            if stripped:
                return stripped
    return default


@dataclass(frozen=True)
class E2EConfig:
    """Immutable runtime configuration for the E2E suite."""

    mode: DataMode
    base_url: str
    supabase_url: str
    anon_key: str
    agent_url: str
    chrome_path: str
    headless: bool = True
    slow_mo_ms: int = 0
    default_timeout_ms: int = DEFAULT_TIMEOUT_MS

    def __post_init__(self) -> None:
        if self.mode not in ("local", "supabase"):
            raise ValueError(f"Unsupported E2E mode: {self.mode!r}. Expected 'local' or 'supabase'.")
        if not self.base_url or not self.base_url.strip():
            raise ValueError("base_url must be a non-empty URL string.")
        if not self.supabase_url or not self.supabase_url.strip():
            raise ValueError("supabase_url must be a non-empty URL string.")
        if not self.agent_url or not self.agent_url.strip():
            raise ValueError("agent_url must be a non-empty URL string.")
        assert_not_service_role_key(self.anon_key)
        if self.slow_mo_ms < 0:
            raise ValueError("slow_mo_ms must be >= 0.")
        if self.default_timeout_ms <= 0:
            raise ValueError("default_timeout_ms must be > 0.")


def load_config(
    *,
    mode: str | None = None,
    base_url: str | None = None,
    supabase_url: str | None = None,
    anon_key: str | None = None,
    agent_url: str | None = None,
    chrome_path: str | None = None,
    headless: bool | None = None,
    slow_mo_ms: int | None = None,
    default_timeout_ms: int | None = None,
    repo_root: Path | None = None,
    env: dict[str, str] | None = None,
) -> E2EConfig:
    """Resolve and validate an immutable ``E2EConfig``."""
    environ = os.environ if env is None else env
    dotenv = _read_env_local(repo_root)

    raw_mode = _first_non_blank(mode, environ.get("E2E_MODE"), default="supabase").lower()
    if raw_mode not in ("local", "supabase"):
        raise ValueError(f"Unsupported E2E mode: {raw_mode!r}. Expected 'local' or 'supabase'.")
    resolved_mode: DataMode = raw_mode  # type: ignore[assignment]

    resolved_base = _first_non_blank(
        base_url,
        environ.get("E2E_BASE_URL"),
        default=DEFAULT_BASE_URL,
    ).rstrip("/")

    supabase_candidates = (
        supabase_url,
        environ.get("E2E_SUPABASE_URL"),
        environ.get("VITE_SUPABASE_URL"),
        dotenv.get("VITE_SUPABASE_URL"),
        DEFAULT_SUPABASE_URL,
    )
    resolved_supabase = next(
        (c.strip().rstrip("/") for c in supabase_candidates if _is_usable_value(c)),
        DEFAULT_SUPABASE_URL,
    )

    anon_candidates = (
        anon_key,
        environ.get("E2E_SUPABASE_ANON_KEY"),
        environ.get("VITE_SUPABASE_ANON_KEY"),
        dotenv.get("VITE_SUPABASE_ANON_KEY"),
        DEFAULT_LOCAL_ANON_KEY,
    )
    resolved_anon = next(
        (c.strip() for c in anon_candidates if _is_usable_value(c)),
        DEFAULT_LOCAL_ANON_KEY,
    )
    assert_not_service_role_key(resolved_anon)

    resolved_agent = _first_non_blank(
        agent_url,
        environ.get("E2E_AGENT_URL"),
        default=f"{resolved_supabase}/functions/v1/agent",
    ).rstrip("/")

    if chrome_path is not None:
        resolved_chrome = chrome_path.strip()
    elif "E2E_CHROME_PATH" in environ:
        resolved_chrome = environ["E2E_CHROME_PATH"].strip()
    else:
        resolved_chrome = DEFAULT_CHROME_PATH

    if headless is None:
        env_headed = environ.get("E2E_HEADED", "").strip().lower()
        resolved_headless = env_headed not in ("1", "true", "yes")
    else:
        resolved_headless = bool(headless)

    if slow_mo_ms is None:
        raw_slow = environ.get("E2E_SLOW_MO", "0").strip()
        resolved_slow_mo = int(raw_slow) if raw_slow else 0
    else:
        resolved_slow_mo = int(slow_mo_ms)

    if default_timeout_ms is None:
        raw_timeout = environ.get("E2E_TIMEOUT_MS", "").strip()
        resolved_timeout = int(raw_timeout) if raw_timeout else DEFAULT_TIMEOUT_MS
    else:
        resolved_timeout = int(default_timeout_ms)

    return E2EConfig(
        mode=resolved_mode,
        base_url=resolved_base,
        supabase_url=resolved_supabase,
        anon_key=resolved_anon,
        agent_url=resolved_agent,
        chrome_path=resolved_chrome,
        headless=resolved_headless,
        slow_mo_ms=resolved_slow_mo,
        default_timeout_ms=resolved_timeout,
    )
