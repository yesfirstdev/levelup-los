"""Pytest configuration, collection hooks, and shared opaque-box E2E fixtures."""

from __future__ import annotations

import glob
import os
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
shutil.rmtree(Path(__file__).resolve().parent / "__pycache__", ignore_errors=True)


def _ensure_playwright_on_path() -> None:
    """Bridge pyenv Playwright site-packages when pytest is launched via pipx."""
    try:
        import playwright  # noqa: F401
        return
    except ImportError:
        pass
    ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    candidates = sorted(
        glob.glob(f"/opt/pyenv/versions/{ver}.*/lib/python{ver}/site-packages"),
        reverse=True,
    )
    for path in candidates:
        if os.path.isdir(path) and path not in sys.path:
            sys.path.append(path)
            break


_ensure_playwright_on_path()

import contextlib
import json
import uuid
from collections.abc import Callable, Generator
from typing import Any
from urllib.parse import urlsplit

import pytest
from helpers.agent_client import AgentClient
from helpers.app_driver import AppDriver
from helpers.brand_guard import read_current_brand
from helpers.browser import (
    ReducedMotionMode,
    ThemeName,
    ViewportKind,
    launch_browser,
    new_context_and_page,
)
from helpers.config import (
    VALID_FEATURE_CODES,
    E2EConfig,
    extract_feature_codes,
    extract_mode_kinds,
    load_config,
)
from helpers.personas import get_persona
from helpers.supabase_opaque import SupabaseError, SupabaseOpaqueClient


def _parse_feature_options(raw_values: list[str]) -> set[str]:
    features: set[str] = set()
    for raw in raw_values:
        if not raw or not raw.strip():
            raise pytest.UsageError("Invalid empty --e2e-feature value. Expected F1..F18.")
        for token in raw.split(","):
            code = token.strip().upper()
            if not code:
                raise pytest.UsageError(
                    f"Invalid empty feature segment in --e2e-feature {raw!r}. Expected F1..F18."
                )
            if code not in VALID_FEATURE_CODES:
                raise pytest.UsageError(
                    f"Invalid --e2e-feature code {code!r}. Expected one of F1..F18."
                )
            features.add(code)
    return features


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("e2e", "Opaque-box E2E harness options")
    group.addoption(
        "--e2e-mode",
        action="store",
        choices=("local", "supabase"),
        default=None,
        help="Target data mode for the app under test (local or supabase; defaults to E2E_MODE or supabase).",
    )
    group.addoption(
        "--e2e-base-url",
        action="store",
        default=None,
        help="Base URL of the running web app (defaults to E2E_BASE_URL or http://127.0.0.1:5173).",
    )
    group.addoption(
        "--e2e-supabase-url",
        action="store",
        default=None,
        help="Base URL of local Supabase Kong gateway (defaults to E2E_SUPABASE_URL/VITE_SUPABASE_URL/.env.local).",
    )
    group.addoption(
        "--e2e-supabase-anon-key",
        action="store",
        default=None,
        help="Public Supabase anon key (never service_role).",
    )
    group.addoption(
        "--e2e-agent-url",
        action="store",
        default=None,
        help="Base URL of the Agent Connector Edge Function.",
    )
    group.addoption(
        "--e2e-chrome-path",
        action="store",
        default=None,
        help="Path to the Chrome executable.",
    )
    group.addoption(
        "--e2e-feature",
        action="append",
        default=[],
        help="Filter collected tests by feature marker F1..F18 (repeatable or comma-separated).",
    )
    group.addoption(
        "--e2e-headed",
        action="store_true",
        default=False,
        help="Launch Chrome headed instead of headless.",
    )
    group.addoption(
        "--e2e-slow-mo",
        action="store",
        type=int,
        default=None,
        help="Playwright slow_mo delay in milliseconds (defaults to E2E_SLOW_MO or 0).",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    requested_features = _parse_feature_options(list(config.getoption("--e2e-feature") or []))

    raw_mode = config.getoption("--e2e-mode")
    if raw_mode is None:
        raw_mode = os.environ.get("E2E_MODE")
    active_mode = raw_mode.strip().lower() if raw_mode is not None and raw_mode.strip() else "supabase"
    if active_mode not in ("local", "supabase"):
        raise pytest.UsageError(
            f"Invalid E2E mode {raw_mode!r}; expected 'local' or 'supabase'."
        )

    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []

    for item in items:
        item_features: set[str] = set()
        item_modes: set[str] = set()
        try:
            for mark in item.iter_markers("feature"):
                item_features.update(extract_feature_codes(mark, nodeid=item.nodeid))
            for mark in item.iter_markers("mode"):
                item_modes.update(extract_mode_kinds(mark, nodeid=item.nodeid))
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc

        if requested_features and not (item_features & requested_features):
            deselected.append(item)
            continue

        if item_modes and "both" not in item_modes and active_mode not in item_modes:
            deselected.append(item)
            continue

        selected.append(item)

    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


@pytest.fixture(scope="session")
def e2e_config(request: pytest.FixtureRequest) -> E2EConfig:
    """Session-scoped immutable configuration object."""
    cfg = request.config
    return load_config(
        mode=cfg.getoption("--e2e-mode"),
        base_url=cfg.getoption("--e2e-base-url"),
        supabase_url=cfg.getoption("--e2e-supabase-url"),
        anon_key=cfg.getoption("--e2e-supabase-anon-key"),
        agent_url=cfg.getoption("--e2e-agent-url"),
        chrome_path=cfg.getoption("--e2e-chrome-path"),
        headless=False if cfg.getoption("--e2e-headed") else None,
        slow_mo_ms=cfg.getoption("--e2e-slow-mo"),
    )


@pytest.fixture(scope="session")
def browser_instance(e2e_config: E2EConfig) -> Generator[Any, None, None]:
    """Lazy session-scoped Playwright Chrome instance shared across browser tests."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = launch_browser(playwright, e2e_config)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def desktop_page(browser_instance: Any, e2e_config: E2EConfig) -> Generator[Any, None, None]:
    """Function-scoped isolated desktop (1440x900) Page with ConsoleCollector attached."""
    context, page, _collector = new_context_and_page(
        browser_instance,
        viewport="desktop",
        default_timeout_ms=e2e_config.default_timeout_ms,
    )
    try:
        yield page
    finally:
        context.close()


@pytest.fixture
def mobile_page(browser_instance: Any, e2e_config: E2EConfig) -> Generator[Any, None, None]:
    """Function-scoped isolated mobile (375x812) Page with ConsoleCollector attached."""
    context, page, _collector = new_context_and_page(
        browser_instance,
        viewport="mobile",
        default_timeout_ms=e2e_config.default_timeout_ms,
    )
    try:
        yield page
    finally:
        context.close()


@pytest.fixture(scope="session")
def _storage_state_cache() -> dict[tuple[str, str, str], dict[str, Any]]:
    """Session-scoped storage_state cache used by ``app_session(..., via_ui=False)`` in Supabase mode."""
    return {}


def _auth_storage_key() -> str:
    """Resolve the brand-neutral Supabase JS ``localStorage`` auth key (``<storagePrefix>.auth``)."""
    prefix = (read_current_brand().get("storagePrefix") or "").strip() or "nmcrm"
    return f"{prefix}.auth"


@pytest.fixture
def app_session(
    browser_instance: Any,
    e2e_config: E2EConfig,
    _storage_state_cache: dict[tuple[str, str, str], dict[str, Any]],
    supabase_client: SupabaseOpaqueClient,
) -> Generator[Callable[..., AppDriver], None, None]:
    """Factory creating isolated authenticated ``AppDriver`` sessions.

    Defaults to ``via_ui=False`` so Supabase-mode tests share the session-cached
    GoTrue auth token from ``supabase_client`` (seeded into browser
    ``localStorage``) and reuse cached browser ``storage_state`` to stay well
    under GoTrue's ``sign_in_sign_ups`` rate limit. Supports spawning multiple
    simultaneous personas in a single test (e.g., upline + downline or admin +
    member) and guarantees LIFO cleanup + context teardown even when assertions
    fail.
    """
    active_drivers: list[AppDriver] = []

    def _factory(
        persona_key: str,
        viewport: ViewportKind = "desktop",
        *,
        via_ui: bool = False,
        reduced_motion: ReducedMotionMode = "no-preference",
        color_scheme: ThemeName = "light",
    ) -> AppDriver:
        persona = get_persona(persona_key)
        use_cache = e2e_config.mode == "supabase" and not via_ui
        cache_key = (e2e_config.mode, e2e_config.base_url, persona.key)
        cached_state = _storage_state_cache.get(cache_key) if use_cache else None
        seeded_from_gotrue = False

        if use_cache and cached_state is None:
            auth_payload: dict[str, Any] | None = None
            try:
                sb_session = supabase_client.as_persona(persona.key)
                auth_payload = sb_session._browser_auth_payload()
            except (OSError, SupabaseError, ValueError):
                auth_payload = None
            if auth_payload is not None:
                parsed_base = urlsplit(e2e_config.base_url)
                origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
                cached_state = {
                    "cookies": [],
                    "origins": [
                        {
                            "origin": origin,
                            "localStorage": [
                                {
                                    "name": _auth_storage_key(),
                                    "value": json.dumps(auth_payload),
                                }
                            ],
                        }
                    ],
                }
                seeded_from_gotrue = True

        context, page, collector = new_context_and_page(
            browser_instance,
            viewport=viewport,
            storage_state=cached_state,
            reduced_motion=reduced_motion,
            color_scheme=color_scheme,
            default_timeout_ms=e2e_config.default_timeout_ms,
        )
        driver = AppDriver(
            page=page,
            context=context,
            collector=collector,
            config=e2e_config,
            persona=None,
        )
        active_drivers.append(driver)

        driver.login_as(persona.key, via_ui=(not use_cache) or (cached_state is None))
        if use_cache and (
            cache_key not in _storage_state_cache
            or seeded_from_gotrue
            or driver._last_login_used_ui
        ):
            with contextlib.suppress(Exception):
                _storage_state_cache[cache_key] = context.storage_state()
        return driver

    try:
        yield _factory
    finally:
        errors: list[Exception] = []
        for driver in reversed(active_drivers):
            try:
                driver.run_cleanups()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                with contextlib.suppress(Exception):
                    driver.context.close()
        if errors:
            if len(errors) == 1:
                raise errors[0]
            details = "; ".join(f"{type(e).__name__}: {e}" for e in errors)
            raise RuntimeError(f"Multiple app_session cleanup errors: {details}") from errors[0]


@pytest.fixture(scope="session")
def supabase_client(e2e_config: E2EConfig) -> Generator[SupabaseOpaqueClient, None, None]:
    """Session-scoped GoTrue + PostgREST + RPC client with per-persona JWT caching."""
    client = SupabaseOpaqueClient(e2e_config)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def agent_client(
    e2e_config: E2EConfig,
    supabase_client: SupabaseOpaqueClient,
) -> Generator[AgentClient, None, None]:
    """Function-scoped Agent Connector client with automatic connection revocation on teardown."""
    client = AgentClient(e2e_config)
    try:
        yield client
    finally:
        if client.tracked_connections:
            client.revoke_all_tracked(supabase_client)


@pytest.fixture
def unique_tag() -> str:
    """Short collision-free per-test identifier for test-created records and cleanup."""
    return f"e2e-{uuid.uuid4().hex[:8]}"
