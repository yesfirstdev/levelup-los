# E2E Test Infrastructure & Harness Contract

This document is the authoritative contract for the opaque-box 4-tier end-to-end test suite under `tests/e2e/`. It covers toolchain setup, CLI invocation, demo personas, frozen fixture and helper APIs for parallel test authors, coverage thresholds for features `F1`–`F18`, and the local execution runbook.

All test code, fixtures, and documentation strictly follow `AGENTS.md`: **100% brand-neutral** (zero hardcoded team or product names, zero workspace directory paths, demo fixtures limited to `@demo.test`, `@example.com`, `demo-local`, and `Demo Team`) and **strictly opaque-box** (zero imports from `src/`, zero React/Zustand inspection, zero `service_role` RLS bypasses).

---

## 1. Environment & Zero-Install Toolchain Bridge

| Component | Path / Binary | Version / Notes |
|---|---|---|
| Primary Python (Playwright host) | `/opt/pyenv/shims/python` (`python` / `python3`) | Python 3.12 (`playwright` + compiled `greenlet`, no `pytest`, no `requests`/`httpx`) |
| Standalone Pytest | `/opt/pipx/bin/pytest` | `pytest 9.2.0` under Python 3.12 (pure-Python deps, no `playwright`) |
| Browser Binary | `/usr/bin/google-chrome-stable` | Headless Chrome launched with `["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]` (falls back to Playwright Chromium only if `E2E_CHROME_PATH` is empty or missing) |
| HTTP Clients (`supabase_opaque.py`, `agent_client.py`) | Python stdlib (`urllib.request`, `json`, `hashlib`, `base64`, `secrets`) | Zero third-party dependencies — works identically under both interpreters |

### Bidirectional `sys.path` Bridge & Cache Hygiene
- **`tests/e2e/run.py`** automatically bridges `/opt/pipx/venvs/pytest/lib/python3.12/site-packages` (and glob fallback) plus `/opt/pyenv/versions/3.12.*/lib/python3.12/site-packages` into `sys.path` before importing `pytest`.
- **`tests/e2e/conftest.py`** bridges pyenv Playwright `site-packages` so direct `/opt/pipx/bin/pytest -c tests/e2e/pytest.ini ...` invocations also work out of the box.
- **Zero bytecode/cache pollution**: `tests/e2e/run.py` and `tests/e2e/conftest.py` set `sys.dont_write_bytecode = True` and `PYTHONDONTWRITEBYTECODE=1`, and `tests/e2e/pytest.ini` sets `addopts = --strict-markers -p no:cacheprovider -p no:anyio`. When invoking `/opt/pipx/bin/pytest` directly, prefix `PYTHONDONTWRITEBYTECODE=1` to keep the working tree free of `__pycache__`.

---

## 2. CLI Commands (`tests/e2e/run.py`)

Run from the repository root:

```sh
# 1. Run E2E-0 harness self-checks (no DB mutation, no live app required)
/opt/pyenv/shims/python tests/e2e/run.py --tier infra -v

# 2. Direct pytest invocation (bidirectional bridge check)
PYTHONDONTWRITEBYTECODE=1 /opt/pipx/bin/pytest -c tests/e2e/pytest.ini -m infra -v

# 3. Collection summary & coverage table (tier infra skips F1..F18 thresholds)
/opt/pyenv/shims/python tests/e2e/run.py --tier infra --summary

# 4. Run full 4-tier suite (Tiers 1..4; excludes infra)
/opt/pyenv/shims/python tests/e2e/run.py --tier all --mode supabase

# 5. Run a single tier or feature slice
/opt/pyenv/shims/python tests/e2e/run.py --tier 1 --mode supabase
/opt/pyenv/shims/python tests/e2e/run.py --tier 2 --feature F6 --feature F18 -v
/opt/pyenv/shims/python tests/e2e/run.py --tier 3 --mode supabase
/opt/pyenv/shims/python tests/e2e/run.py --tier 4 --mode supabase

# 6. Validate full 4-tier coverage thresholds without executing tests
/opt/pyenv/shims/python tests/e2e/run.py --tier all --summary --check-thresholds
```

### Supported CLI Flags

| Flag | Default | Description |
|---|---|---|
| `--tier {1,2,3,4,all,infra}` | `all` | Selects tier marker expression (`1`..`4` = `tierN and not infra`, `all` = `(tier1 or tier2 or tier3 or tier4) and not infra`, `infra` = `infra`) |
| `--mode {local,supabase}` | `E2E_MODE` or `supabase` | Active data source mode; filters `@pytest.mark.mode(...)` tests |
| `--base-url <url>` | `E2E_BASE_URL` or `http://127.0.0.1:5173` | Running web app origin |
| `--supabase-url <url>` | `E2E_SUPABASE_URL` / `VITE_SUPABASE_URL` / `.env.local` / `http://127.0.0.1:54321` | Local Supabase API gateway |
| `--supabase-anon-key <key>` | env / `.env.local` / local CLI anon key | Public anon key only (**explicitly rejects `service_role` JWTs and `sb_secret_*`**) |
| `--agent-url <url>` | `E2E_AGENT_URL` or `<supabase-url>/functions/v1/agent` | Agent Connector Edge Function base URL |
| `--chrome-path <path>` | `E2E_CHROME_PATH` or `/usr/bin/google-chrome-stable` | Chrome binary path |
| `--feature <F1..F18>` | none (all features) | Repeatable or comma-separated feature filter (strictly validated against `F1`..`F18`; empty values/segments fail with exit `2`) |
| `--collect-only` | off | Collects matching tests without executing |
| `--summary` | off | Collects and prints a per-tier and per-feature `F1`..`F18` table; auto-enforces coverage thresholds when `--tier all` is run in `supabase` mode without `--feature` (explicit `--check-thresholds` strictly enforces in any mode) |
| `--check-thresholds` | off | Exits non-zero (`1`) if any Tier 1–4 / `F1`–`F18` minimum count is unmet |
| `--headed` / `--slow-mo <ms>` | `E2E_HEADED` / `E2E_SLOW_MO` (headless / `0`) | Debugging pass-through options (CLI overrides env; omitted flags inherit env) |
| Extra trailing args | forwarded | Standard pytest options (`-k`, `-m` repeatable combined with `and`, `-v`, `-x`, `--tb=short`, `--junitxml`, `--basetemp`, in-tree or out-of-tree test file paths) |

### Zero-Test Non-Zero Exit Guard & Error-Code Preservation
If pytest returns `ExitCode.OK` (`0`) or `ExitCode.NO_TESTS_COLLECTED` (`5`) with `0` collected items after filtering, `tests/e2e/run.py` prints `ERROR: 0 tests collected for selection` to `stderr` and exits with code **`5`** (non-zero). Silent empty passes are impossible. If pytest returns any other non-zero exit code (`2` collection/syntax/strict-marker error, `3` internal error, `4` CLI usage error or `pytest.UsageError`), `run.py` returns that exact exit code immediately without masking it as `5` or running threshold checks.

---

## 3. Environment Variables

| Variable | Default | Notes |
|---|---|---|
| `E2E_MODE` | `supabase` | `local` or `supabase` |
| `E2E_BASE_URL` | `http://127.0.0.1:5173` | Vite dev/preview origin |
| `E2E_SUPABASE_URL` | `http://127.0.0.1:54321` | Fallback also reads `VITE_SUPABASE_URL` and repo `.env.local` |
| `E2E_SUPABASE_ANON_KEY` | local CLI public anon key | Fallback also reads `VITE_SUPABASE_ANON_KEY` and repo `.env.local`; **`service_role` is strictly refused** |
| `E2E_AGENT_URL` | `<supabase-url>/functions/v1/agent` | Override when serving the Agent Edge Function on a custom local port |
| `E2E_CHROME_PATH` | `/usr/bin/google-chrome-stable` | Set empty string to use Playwright bundled Chromium |
| `E2E_HEADED` | `0` | Set `1` to launch headed Chrome |
| `E2E_SLOW_MO` | `0` | Milliseconds between Playwright actions |
| `E2E_TIMEOUT_MS` | `15000` | Default Playwright wait timeout |
| `E2E_FORBIDDEN_BRAND_TERMS` | empty | Optional comma-separated extra terms for `brand_guard.py` |
| `E2E_ALLOW_BRANDED` | `0` | Set `1` only when intentionally running against a branded branch |

---

## 4. Seeded Demo Personas (`tests/e2e/helpers/personas.py`)

Workspace: **`Demo Team`** (`id = "w1"`), Local Password: **`demo-local`**, Auth Domain: **`@demo.test`**, CRM Profile Emails: **`@example.com`**.

| Canonical Key | Aliases | `person_id` | Login Email | Display Name | `biz_class` | `member_role` | `app_role` | `sponsor_id` | `is_admin` | `is_deputy` | `can_change_look` | IBO# / LTD# (Zero-Leak Only) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `leader` | `maria` | `"1"` | `maria@demo.test` | Maria Reyes | `ibo` | `leader` | `leader` | `None` | `False` | `False` | `True` | `IBO-1001` / `LTD-501` |
| `admin` | — | `"800"` | `admin@demo.test` | Admin Tester | `ibo` | `member` | `ibo` | `"1"` | `True` | `True` | `False` | `IBO-1800` / `LTD-501` |
| `ibo` | `mid_leader`, `anita` | `"2"` | `anita@demo.test` | Anita Patel | `ibo` | `moderator` | `ibo` | `"1"` | `False` | `False` | `False` | `IBO-1002` / `LTD-501` |
| `deputy` | `downline_ibo`, `marcus` | `"6"` | `marcus@demo.test` | Marcus Hill | `ibo` | `member` | `ibo` | `"1"` | `False` | `True` | `False` | `IBO-1006` / `LTD-501` |
| `apprentice` | `downline_apprentice`, `jamal` | `"4"` | `jamal@demo.test` | Jamal Brown | `apprentice` | `member` | `apprentice` | `"2"` | `False` | `False` | `False` | `IBO-1004` / `LTD-501` |
| `new_apprentice` | `tasha` | `"700"` | `tasha@demo.test` | Tasha Greene | `apprentice` | `member` | `apprentice` | `"4"` | `False` | `False` | `False` | `IBO-1700` / `LTD-501` |
| `candidate` | `beau` | `"20"` | `beau@demo.test` | Beau Foster | `prospect` | `member` | `candidate` | `"6"` | `False` | `False` | `False` | `None` / `None` |

### Key Isolation & Role Semantics (Avoid Test Pitfalls)
1. **App Admin (`admin`, `"800"`) ≠ Workspace Leader (`leader`, `"1"`)**:
   - Only `admin` (`is_app_admin() = true`) can access `/settings/feedback` and `FeedbackInboxCard`. `leader` (`Maria Reyes`) is NOT an app admin and must never see the admin feedback inbox (`F15`).
   - Only `leader` (`members.role = 'leader'`) has `can_change_look = True` and deputy management rights.
2. **4-Tier Upline Chain (`UPLINE_CHAIN`)**:
   - `leader ("1")` → `ibo ("2")` → `apprentice ("4")` → `new_apprentice ("700")`.
   - Use this chain for `F6`/`F7`/`F8` `upline_privacy` toggles, `F14` Team Map deep-links, and `F18` 4-hour downline agent grant checks.
3. **Deputy vs Crossline Isolation Trap**:
   - `deputy` (`"6"`, Marcus Hill) is seeded as Maria's deputy (`public.deputies`), so `deputy` sees Maria's entire org tree (including Anita, Jamal, Tasha).
   - For strict **crossline isolation** assertions, use the verified per-viewer target lists in `SEEDED_FIXTURES["crossline_isolation"]`: team `"3"` (David Chen) and `"8"` (Priya Singh) plus contacts `"c7"`, `"c9"`, `"10"`, `"le-6-1"`, `"c1"` are crossline to `ibo` (`"2"`), `apprentice` (`"4"`), `new_apprentice` (`"700"`), and `candidate` (`"20"`); team `"17"` (Ed Miller, sponsored by `"2"`) is crossline to `apprentice`, `new_apprentice`, and `candidate` (not `ibo`).

---

## 5. Markers & Confirmed 4-Tier Coverage Thresholds (`F1`–`F18`)

Registered strictly (`--strict-markers`) in `tests/e2e/pytest.ini`:

- **Tiers**: `tier1`, `tier2`, `tier3`, `tier4`, `infra`
- **Feature tagging**: `@pytest.mark.feature("F1")` or `@pytest.mark.feature(code="F1")` where `code` is strictly one of `F1`..`F18` (multiple markers/codes allowed on Tier 3/4 tests; empty or invalid values raise `pytest.UsageError`)
- **Data mode**: `@pytest.mark.mode("local")` or `@pytest.mark.mode(kind="local")` where `kind` is `"both"`, `"local"`, or `"supabase"` (unmarked tests run in both modes; empty or invalid values raise `pytest.UsageError`)
- **Cross-cutting tags**: `mobile`, `visual`, `agent`

### Confirmed Coverage Minimums (Including Confirmed A1–A5 for `F1`–`F18`)

| Tier | Marker | Minimum Requirement |
|---|---|---|
| Tier 1 (Feature Happy-Path) | `@pytest.mark.tier1` | `>= 5` per feature (`F1`..`F18`) AND `>= 90` total |
| Tier 2 (Boundary, Negative, RLS) | `@pytest.mark.tier2` | `>= 5` per feature (`F1`..`F18`) AND `>= 90` total |
| Tier 3 (Pairwise Cross-Feature) | `@pytest.mark.tier3` | `>= 25` total across major feature pairs (incl. Archive × Pipelines × Growth Path PV, Agent 4h downline grant × `upline_privacy`, live access change × MCP) |
| Tier 4 (Real-World Journeys) | `@pytest.mark.tier4` | `>= 10` total multi-step end-to-end user journeys |
| Harness Self-Check | `@pytest.mark.infra` | Isolated from `--tier 1..4` and `--tier all`; zero DB mutation, zero `src/` imports |

---

## 6. Frozen Fixtures & Helpers API Reference (For Parallel Test Writers)

Import helpers canonically via `from helpers.<module> import ...` (`pythonpath = .` in `tests/e2e/pytest.ini`). Every signature below matches Python's `inspect.signature(...)` verbatim (including `*` keyword-only separators and defaults).

### 6.1 Shared Fixtures (`tests/e2e/conftest.py`)
- `e2e_config` *(session)* → `E2EConfig` (`mode`, `base_url`, `supabase_url`, `anon_key`, `agent_url`, `chrome_path`, `headless`, `slow_mo_ms`, `default_timeout_ms`).
- `browser_instance` *(session, lazy)* → Playwright `Browser` launched only when a browser fixture is requested.
- `desktop_page` *(function)* → isolated `Page` at `1440×900` with `ConsoleCollector` attached (`assert_no_console_errors(desktop_page)` works directly).
- `mobile_page` *(function)* → isolated `Page` at `375×812` (`is_mobile=True`, `has_touch=True`) with `ConsoleCollector` attached.
- `app_session` *(function factory)* → `app_session(persona_key, viewport="desktop", *, via_ui=False, reduced_motion="no-preference", color_scheme="light") -> AppDriver`. Defaults to `via_ui=False` to seed browser `localStorage` (`<storagePrefix>.auth`) from `supabase_client.as_persona(...)` and cache/refresh browser `storage_state` in `supabase` mode (falling back cleanly to UI `/login` if rejected or unreachable, and skipping cache/Supabase completely in `local` mode), supports multiple simultaneous personas in one test, runs `driver.run_cleanups()` LIFO, aggregates all multi-driver cleanup errors, and closes all contexts in teardown.
- `supabase_client` *(session)* → `SupabaseOpaqueClient` (per-persona JWT cache).
- `agent_client` *(function)* → `AgentClient` (automatically revokes all tracked connections on teardown).
- `unique_tag` *(function)* → short collision-free token `e2e-<8 hex chars>`.

### 6.2 `tests/e2e/helpers/browser.py`
- `DESKTOP_VIEWPORT = {"width": 1440, "height": 900}`, `MOBILE_VIEWPORT = {"width": 375, "height": 812}`
- `CHROME_LAUNCH_ARGS = ("--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu")`
- `ConsoleCollector(console_errors=[], page_errors=[], failed_requests=[])`:
  - `attach(page) -> None`
  - `clear() -> None`
  - `errors(*, include_5xx=False) -> list[str]`
- `get_console_collector(page) -> ConsoleCollector`
- `launch_browser(playwright, config) -> Browser`
- `new_context_and_page(browser, viewport="desktop", *, storage_state=None, reduced_motion="no-preference", color_scheme="light", default_timeout_ms=15000) -> tuple[BrowserContext, Page, ConsoleCollector]`
- `assert_no_console_errors(target, *, allow_patterns=(), fail_on_5xx=False) -> None` *(rejects bare `str`/`bytes` for `allow_patterns` with `TypeError`)*
- `assert_no_horizontal_overflow(page, *, tolerance_px=1) -> None` *(checks document root overflow, visible `position: fixed` left/right-edge overflow, and unclipped overflowing children inside `position: fixed` containers)*
- `set_theme_mode(page, theme="light", *, glass=False, reduced_motion=None) -> None` *(unconditionally clears stale `*.theme` keys in `localStorage`)*
- `set_reduced_motion(page, reduce=True) -> None`

### 6.3 `tests/e2e/helpers/sensitive.py`
- `SENSITIVE_ATTR = "data-sensitive"`
- `SENSITIVE_KINDS = frozenset({"name", "phone", "email", "address", "id-number", "note", "message", "photo"})`
- `ALWAYS_SENSITIVE_SELECTOR = "[data-sonner-toast] [data-title], [data-sonner-toast] [data-description]"`
- `SensitiveAuditResult(counts_by_kind, invalid_kinds, unmarked_leaks, leak_details=[])`
- `audit_sensitive_dom(page, *, forbidden_raw_values=(), root_selector="body") -> SensitiveAuditResult` *(rejects bare `str`/`bytes` for `forbidden_raw_values` with `TypeError`)*
- `assert_sensitive_redaction(page, expected_kinds, *, forbidden_raw_values=(), root_selector="body") -> SensitiveAuditResult` *(rejects bare `str`/`bytes` for `expected_kinds` / `forbidden_raw_values` with `TypeError`)*

### 6.4 `tests/e2e/helpers/app_driver.py`
- `AppDriver(*, page, context, collector, config, persona=None)`:
  - Teardown: `add_cleanup(fn) -> None`, `run_cleanups() -> None`
  - Auth: `login_as(persona_key, *, via_ui=True) -> Persona`, `logout() -> None`, `switch_persona(persona_key, *, via_ui=True) -> Persona`
  - Navigation: `url(path, query=None) -> str`, `goto(path, *, query=None, wait_ready=True) -> None`, `wait_app_ready(*, timeout_ms=None) -> None`
  - Canonical routes: `open_people(*, seg=None, query=None) -> None`, `open_person(person_id) -> None`, `open_pipeline(*, board=None, person=None, extra=None) -> None`, `open_mindmap() -> None`, `open_settings() -> None`, `open_settings_team() -> None`, `open_settings_feedback(*, feedback_id=None) -> None`, `open_inbox(*, feedback_id=None) -> None`
  - UI & assertions: `dialog(name=None) -> Locator`, `alert_dialog(name=None) -> Locator`, `toasts() -> list[str]`, `wait_for_toast(pattern, *, timeout_ms=8000) -> str`, `dismiss_apprentice_notice() -> bool`, `set_theme(theme, *, glass=False, reduced_motion=None) -> None`, `set_theme_via_ui(theme) -> None`, `assert_healthy(*, check_overflow=True, allow_console_patterns=(), fail_on_5xx=False) -> None`, `assert_sensitive(expected_kinds, *, forbidden_raw_values=(), root_selector="body") -> SensitiveAuditResult`

### 6.5 `tests/e2e/helpers/supabase_opaque.py`
- `AGENT_CONNECTIONS_COLUMNS = "id,user_id,person_id,workspace_id,label,access,created_at,last_used_at,revoked_at,downline_write_until"`
- `SupabaseResponse(status, data, headers, raw_text)` (properties: `.ok`, `.error_code`, `.error_message`)
- `SupabaseError(response, *, context="")` *(subclass of `RuntimeError`; attributes `.status`, `.code`, `.message`, `.details`, `.hint`, `.response`)*
- `SupabaseOpaqueClient(config, *, timeout=15.0)`:
  - `health() -> SupabaseResponse`
  - `sign_in_raw(email, password) -> SupabaseResponse`
  - `sign_in_fresh(persona_key) -> SupabaseSession`
  - `as_persona(persona_key) -> SupabaseSession`
  - `clear_cache() -> None`
  - `close() -> None`
- `SupabaseSession(*, client, persona, access_token, refresh_token, user_id, expires_at)`:
  - Primitives:
    - `select(table, *, columns="*", filters=None, order=None, limit=None, raise_for_status=True) -> SupabaseResponse`
    - `insert(table, payload, *, returning=True, raise_for_status=True) -> SupabaseResponse`
    - `upsert(table, payload, *, on_conflict, returning=True, raise_for_status=True) -> SupabaseResponse`
    - `update(table, patch, *, filters, returning=True, raise_for_status=True) -> SupabaseResponse`
    - `delete(table, *, filters, returning=True, raise_for_status=True) -> SupabaseResponse`
    - `rpc(fn, params=None, *, raise_for_status=True) -> SupabaseResponse`
  - Domain helpers:
    - `get_session() -> dict[str, Any]`
    - `is_app_admin() -> bool`
    - `set_upline_privacy(*, contacts_access="edit", sales_access="detailed", recruiting_access="edit", raise_for_status=True) -> SupabaseResponse`
    - `reset_upline_privacy(*, raise_for_status=True) -> SupabaseResponse`
    - `move_pipeline_card(person_id, to_column, *, revisit_at=None, revisit_note=None, rating=None, hot=None, source=None, next_column=None, next_step_date=None, next_step_time=None, move_id=None, raise_for_status=True) -> SupabaseResponse`
    - `move_customer_card(entry_id, to_column, *, revisit_at=None, revisit_note=None, customer_id=None, next_column=None, next_step_date=None, next_step_time=None, move_id=None, raise_for_status=True) -> SupabaseResponse`
    - `downline_monthly_sales_totals() -> list[dict[str, Any]]`
    - `customer_person_counts(owner_ids, date_from, date_to) -> list[dict[str, Any]]`
    - `pipeline_person_counts(owner_ids, date_from, date_to) -> list[dict[str, Any]]`
    - `archive_contact(person_id, *, archived_at=None, archived_by=None, raise_for_status=True) -> SupabaseResponse`
    - `restore_contact(person_id, *, raise_for_status=True) -> SupabaseResponse`
    - `create_agent_pairing(access="write", *, raise_for_status=True) -> SupabaseResponse`
    - `set_agent_connection_access(connection_id, access, *, raise_for_status=True) -> SupabaseResponse`
    - `set_agent_connection_downline_grant(connection_id, minutes, *, raise_for_status=True) -> SupabaseResponse`
    - `revoke_agent_connection(connection_id, *, raise_for_status=True) -> SupabaseResponse`
    - `list_agent_connections(*, columns=None) -> list[dict[str, Any]]` *(rejects blank `columns` and any `*` wildcard)*
    - `list_agent_audit(connection_id=None, *, limit=50) -> list[dict[str, Any]]`

### 6.6 `tests/e2e/helpers/agent_client.py`
- Data models & PKCE:
  - `AgentResponse(status, body, headers, raw_text)` (property: `.ok`)
  - `McpResult(http_status, jsonrpc_id, result, error, is_tool_error, text, parsed_json, raw)`
  - `AgentConnectionHandle(connection_id, connection_key, access, label, owner_persona, refresh_token=None, _session=None)`
  - `PkcePair(verifier, challenge, method="S256")`
  - `generate_pkce(length=64) -> PkcePair`
- `AgentClient(config, *, timeout=15.0)` (property: `.tracked_connections`):
  - Reachability & raw HTTP:
    - `probe() -> dict[str, Any]`
    - `http_request(method, path, *, headers=None, json_body=None, form_body=None, raw_body=None, allow_redirects=False) -> AgentResponse`
  - Pairing & HTTP tools:
    - `track_connection(handle) -> AgentConnectionHandle`
    - `pair(code, label, *, extra_headers=None) -> AgentResponse`
    - `pair_for_persona(session, *, access="write", label="E2E Agent") -> AgentConnectionHandle`
    - `list_tools_http(key, *, extra_headers=None) -> AgentResponse`
    - `call_tool_http(key, tool_name, arguments=None, *, extra_headers=None) -> AgentResponse`
  - MCP JSON-RPC 2.0:
    - `mcp_raw(key, payload=None, *, protocol_version="2025-11-25", extra_headers=None, raw_body=None) -> AgentResponse`
    - `mcp_initialize(key, *, protocol_version="2025-11-25", client_name="e2e-harness", client_version="1.0.0") -> McpResult`
    - `mcp_ping(key) -> McpResult`
    - `mcp_list_tools(key) -> McpResult`
    - `mcp_call_tool(key, name, arguments=None) -> McpResult`
    - `mcp_notify(key, method="notifications/initialized", params=None, *, protocol_version="2025-11-25") -> AgentResponse`
  - OAuth 2.1:
    - `discover_protected_resource(*, subpath_mcp=False) -> AgentResponse`
    - `discover_auth_server(*, oidc=False) -> AgentResponse`
    - `oauth_register(redirect_uris, *, client_name="E2E OAuth Client", token_endpoint_auth_method="none", extra_fields=None) -> AgentResponse`
    - `build_authorize_url(app_base_url, *, client_id, redirect_uri, code_challenge, state, scope="crm:write", resource=None, code_challenge_method="S256") -> str` *(supports `crm:read`/`crm:write`/`crm:delete`)*
    - `oauth_exchange_code(*, code, code_verifier, redirect_uri, client_id, resource=None, as_json=False, extra_headers=None) -> AgentResponse`
    - `oauth_refresh(*, refresh_token, client_id=None, resource=None, as_json=False) -> AgentResponse`
    - `oauth_revoke(token, *, client_id=None, as_json=False) -> AgentResponse`
  - Inspection, security & teardown (first three also exported as module-level functions and `@staticmethod`s on `AgentClient`):
    - `get_tool_annotations(tools_result, tool_name) -> dict[str, Any]`
    - `assert_destructive_hint(tools_result, tool_name, expected=True) -> None`
    - `assert_no_secret_leak(payload, *, extra_secrets=()) -> None`
    - `revoke_all_tracked(supabase_client=None) -> list[str]`

### 6.7 `tests/e2e/helpers/brand_guard.py`
- `read_current_brand(repo_root=None) -> dict[str, str]`
- `discover_forbidden_brand_terms(repo_root=None, *, extra_forbidden=None) -> set[str]`
- `check_email_domains(text, *, path="<memory>") -> list[str]`
- `find_brand_leaks(text, forbidden_terms, *, path="<memory>") -> list[str]`
- `scan_text_for_brand_leaks(text, *, path="<memory>", repo_root=None, extra_forbidden=None) -> list[str]`
- `scan_directory_for_brand_leaks(paths, *, repo_root=None, extra_forbidden=None) -> list[str]`
- `assert_files_brand_neutral(paths, *, repo_root=None, extra_forbidden=None) -> None`
- `assert_page_brand_neutral(page, *, repo_root=None, extra_forbidden=None) -> None`

### 6.8 `tests/e2e/helpers/config.py`
- Constants: `DEFAULT_BASE_URL`, `DEFAULT_SUPABASE_URL`, `DEFAULT_CHROME_PATH`, `DEFAULT_TIMEOUT_MS`, `DEFAULT_LOCAL_ANON_KEY`, `FEATURE_CODES`, `VALID_FEATURE_CODES`, `VALID_MODES`
- `E2EConfig(mode, base_url, supabase_url, anon_key, agent_url, chrome_path, headless=True, slow_mo_ms=0, default_timeout_ms=15000)`
- `load_config(*, mode=None, base_url=None, supabase_url=None, anon_key=None, agent_url=None, chrome_path=None, headless=None, slow_mo_ms=None, default_timeout_ms=None, repo_root=None, env=None) -> E2EConfig`
- `assert_not_service_role_key(key) -> None`
- `resolve_repo_root() -> Path`
- `extract_feature_codes(mark, *, nodeid="<unknown>") -> set[str]`
- `extract_mode_kinds(mark, *, nodeid="<unknown>") -> set[str]`

### 6.9 `tests/e2e/helpers/personas.py`
- Constants: `WORKSPACE_ID`, `WORKSPACE_NAME`, `DEMO_PASSWORD`, `PERSONAS`, `PERSONA_ALIASES`, `UPLINE_CHAIN`, `SEEDED_SECRET_IDS`, `SEEDED_FIXTURES`
- `Persona(key, person_id, user_id, name, email, password, biz_class, member_role, app_role, sponsor_id, is_admin, is_deputy, can_change_look, crm_email, phone, location, ibo_number, ltd_number, unlock_stage)`
- `get_persona(key) -> Persona`

---

## 7. Cross-Cutting Quality, Isolation & Operational Rules

1. **Viewports & Overflow**: Every UI feature is checked at Desktop (`1440×900`) and relevant screens at Mobile (`375×812`) with `assert_no_horizontal_overflow(page)` (`tolerance_px=1`). Intentional horizontal scrollers (e.g., Kanban boards) scroll inside their own `overflow-x-auto` child container while both the document root and visible `position: fixed` overlays remain overflow-free.
2. **Themes & Glass**: Verify light, dark (`html.dark` + `colorScheme`), glass (`html[data-glass="on"]`), and `prefers-reduced-motion` via `set_theme_mode()` without mutating workspace-wide team appearance settings.
3. **Zero Console/Page Errors**: Every browser test calls `assert_no_console_errors(...)` or `driver.assert_healthy()`.
4. **`<Sensitive>` PII Redaction**: Every view displaying person PII calls `assert_sensitive_redaction(page, expected_kinds, forbidden_raw_values=...)` verifying valid `data-sensitive` kinds and zero leaked raw text/input/select/SVG values outside `[data-sensitive]` (or implicit Sonner toast elements).
5. **GoTrue Rate-Limit Safety**: Local GoTrue limits `sign_in_sign_ups = 30` per 5-minute window per IP. Always use `supabase_client.as_persona(...)` (session-cached JWTs) and `app_session(...)` (which defaults to `via_ui=False`, primes browser `localStorage` directly from `supabase_client`'s cached GoTrue session so browser and PostgREST share **1** sign-in per persona per process, and reuses cached `storage_state`) for non-auth tests; reserve `sign_in_raw` / `via_ui=True` for explicit login tests.
6. **10-Connection Agent Cap**: Always create agent connections via `agent_client.pair_for_persona(...)` or register OAuth handles with `agent_client.track_connection(...)` so teardown revokes connections deterministically.
7. **Test Data Hygiene & Progressive Testability**: Tag every test-created record with `unique_tag`, register cleanups via `driver.add_cleanup(...)` or `try/finally`, reset any modified `upline_privacy` rows back to open defaults, and keep simple feature tests (`F1`–`F4`, `F16`) independent of complex features (`F14`, `F18`).

---

## 8. Local Agent Edge Runtime Status & Final Execution Runbook

### Local Edge Runtime Note
In `supabase/config.toml`, `[edge_runtime] enabled = false` by default and `[functions.agent] verify_jwt = false`. As a result, `http://127.0.0.1:54321/functions/v1/agent` is stopped unless the Agent Edge Function is explicitly started with `AGENT_DB_URL` (and `AGENT_APP_URL` for OAuth 2.1). `AgentClient.probe()` distinguishes unreachable, `503 not_configured`, and live (`+ oauth_enabled`) states explicitly so agent tests report actionable diagnostics rather than silent skips.

### Runbook for Final Full-Stack Execution (M6 Phase 1)
1. Reset and verify local Supabase (owned by implementation track / M6 only — never run during E2E authoring):
   ```sh
   npx supabase db reset
   npm run db:test
   ```
2. Start the web app in Supabase mode on port `5173`:
   ```sh
   VITE_DATA_SOURCE=supabase VITE_SUPABASE_URL=http://127.0.0.1:54321 npm run dev -- --port 5173 --strictPort --host 127.0.0.1
   ```
3. Start the Agent Connector Edge Function (with `AGENT_DB_URL` and `AGENT_APP_URL=http://127.0.0.1:5173`) and export `E2E_AGENT_URL` if serving on a custom port.
4. Verify full coverage counts and execute the full 4-tier suite cleanly within GoTrue's `30 / 5 min` sign-in budget (because `app_session` shares `supabase_client`'s cached GoTrue session, single-process `--tier all` performs `<= 7` GoTrue logins total — recommended — and even 4 separate per-tier processes perform `<= 24` logins total):
   ```sh
   /opt/pyenv/shims/python tests/e2e/run.py --tier all --summary --check-thresholds
   # Recommended single-process execution (<= 7 GoTrue logins total):
   /opt/pyenv/shims/python tests/e2e/run.py --tier all --mode supabase -v
   # Or per-tier sequential execution (<= 24 GoTrue logins total across 4 processes):
   /opt/pyenv/shims/python tests/e2e/run.py --tier 1 --mode supabase -v
   /opt/pyenv/shims/python tests/e2e/run.py --tier 2 --mode supabase -v
   /opt/pyenv/shims/python tests/e2e/run.py --tier 3 --mode supabase -v
   /opt/pyenv/shims/python tests/e2e/run.py --tier 4 --mode supabase -v
   ```
5. Optionally verify local-demo-mode UI flows against a `VITE_DATA_SOURCE=local` dev server:
   ```sh
   /opt/pyenv/shims/python tests/e2e/run.py --tier 1 --mode local -v
   ```
