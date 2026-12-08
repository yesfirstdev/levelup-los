"""Opaque-box E2E tests for Feature F18: Connected Agent Delete Permissions (Confirmed A1-A5).

Covers Tiers 1 & 2 (8 Tier 1 + 9 Tier 2 = 17 tests, ZERO provisional markers):
- A1: 3-level access (read/write/delete) at pairing & OAuth 2.1 consent + live change without re-pairing.
- A2 & A3: Full-parity CRUD/delete across card tasks, card notes, manual check-ins, learning, sales,
  events, customer pipeline moves/undo, recruiting move undo, and unified contact fields.
- A4: Per-connection time-boxed downline write/delete grant (OFF/null by default, 4h/240m hard cap,
  instant revoke via 0/None, evaluated in SQL against now(), never overrides upline_privacy).
- A5: Reversible Contact Archive (archive_contact/delete_contact, list_archived_contacts, restore_contact)
  preserving historical sales & exact downline_monthly_sales_totals() PV, with strict safety floor
  forbidding archiving registered team members (apprentice/ibo), self, or accounts with members logins.
- MCP annotations.destructiveHint: true on destructive tools, sanitized agent_audit.old_values,
  zero IBO#/LTD# secret leaks, and Settings UI live controls on Desktop (1440x900) & Mobile (375x812).
"""

from __future__ import annotations

import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from helpers.agent_client import (
    AgentClient,
    AgentConnectionHandle,
    AgentResponse,
    McpResult,
    assert_destructive_hint,
    assert_no_secret_leak,
    generate_pkce,
)
from helpers.app_driver import AppDriver
from helpers.brand_guard import assert_page_brand_neutral
from helpers.config import E2EConfig
from helpers.personas import (
    SEEDED_SECRET_IDS,
    WORKSPACE_ID,
    get_persona,
)
from helpers.supabase_opaque import SupabaseOpaqueClient, SupabaseSession
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

# ---------------------------------------------------------------------------
# Opaque-box helpers (zero src/ imports, zero silent skips)
# ---------------------------------------------------------------------------


def _require_agent_ready(
    agent_client: AgentClient,
    *,
    require_oauth: bool = False,
) -> dict[str, Any]:
    """Fail with actionable diagnostics when the local Agent Edge Function is unavailable."""
    info = agent_client.probe()
    if not info.get("reachable"):
        pytest.fail(
            f"Agent Connector unreachable at {agent_client.base_url} "
            f"(status={info.get('status')}): {info.get('detail')}. "
            "Start the local Agent Edge Function with AGENT_DB_URL before running F18 tests."
        )
    if not info.get("configured"):
        pytest.fail(
            f"Agent Connector unconfigured at {agent_client.base_url} "
            f"(status={info.get('status')}): {info.get('detail')}. "
            "Configure AGENT_DB_URL for the agent connector role."
        )
    if require_oauth and not info.get("oauth_enabled"):
        pytest.fail(
            f"Agent Connector OAuth 2.1 disabled at {agent_client.base_url}: {info.get('detail')}. "
            "Set AGENT_APP_URL when starting the local Agent Edge Function."
        )
    return info


def _mcp_ok(res: McpResult, tool_name: str) -> Any:
    assert res.http_status == 200, f"MCP {tool_name} HTTP {res.http_status}: {res.raw.raw_text}"
    assert res.error is None, f"MCP {tool_name} protocol error: {res.error!r}"
    assert res.is_tool_error is False, f"MCP {tool_name} unexpected tool error: {res.text!r}"
    return res.parsed_json if res.parsed_json is not None else res.text


def _mcp_refused(res: McpResult, tool_name: str) -> str:
    assert res.http_status == 200, f"MCP {tool_name} HTTP {res.http_status}: {res.raw.raw_text}"
    assert res.error is None, f"MCP {tool_name} expected tool error, got RPC error: {res.error!r}"
    assert res.is_tool_error is True, (
        f"MCP {tool_name} expected isError=True refusal, got result={res.result!r}"
    )
    assert isinstance(res.text, str) and res.text.strip(), f"MCP {tool_name} missing refusal text"
    return res.text


def _http_ok(resp: AgentResponse, tool_name: str) -> Any:
    assert resp.status == 200, f"HTTP {tool_name} expected 200, got {resp.status}: {resp.raw_text}"
    assert isinstance(resp.body, dict), f"HTTP {tool_name} non-dict body: {resp.body!r}"
    assert resp.body.get("ok") is True, f"HTTP {tool_name} ok!=True: {resp.body!r}"
    return resp.body.get("result")


def _http_refused(
    resp: AgentResponse,
    tool_name: str,
    *,
    statuses: tuple[int, ...] = (400, 403, 422),
) -> str:
    assert resp.status in statuses, (
        f"HTTP {tool_name} expected status in {statuses}, got {resp.status}: {resp.raw_text}"
    )
    if isinstance(resp.body, dict):
        return str(resp.body.get("error") or resp.body.get("message") or resp.raw_text)
    return resp.raw_text


def _tool_schemas(agent_client: AgentClient, key: str) -> dict[str, dict[str, Any]]:
    """Discover each MCP tool's declared inputSchema from tools/list."""
    tools_res = agent_client.mcp_list_tools(key)
    assert tools_res.http_status == 200 and tools_res.error is None
    tools = (tools_res.result or {}).get("tools") or []
    return {str(t["name"]): dict(t) for t in tools if isinstance(t, dict) and t.get("name")}


def _pick_param(
    schemas: dict[str, dict[str, Any]],
    tool_name: str,
    candidates: tuple[str, ...],
) -> str:
    """Resolve parameter name from the tool's advertised MCP inputSchema."""
    tool = schemas.get(tool_name)
    if not tool:
        pytest.fail(f"Required F18 MCP tool {tool_name!r} missing from tools/list.")
    props = (tool.get("inputSchema") or {}).get("properties") or {}
    for cand in candidates:
        if cand in props:
            return cand
    return candidates[0]


def _id_arg(
    schemas: dict[str, dict[str, Any]],
    tool_name: str,
    value: str,
    candidates: tuple[str, ...],
) -> dict[str, Any]:
    return {_pick_param(schemas, tool_name, candidates): value}


def _extract_id(payload: Any, *nested_keys: str) -> str:
    if isinstance(payload, dict):
        if payload.get("id"):
            return str(payload["id"])
        for key in (
            *nested_keys,
            "person",
            "contact",
            "prospect",
            "customer",
            "task",
            "note",
            "check_in",
            "entry",
            "sale",
            "event",
        ):
            sub = payload.get(key)
            if isinstance(sub, dict) and sub.get("id"):
                return str(sub["id"])
    raise AssertionError(f"Could not extract entity id from payload: {payload!r}")


def _extract_move_id(
    payload: Any,
    session: SupabaseSession,
    table: str,
    id_col: str,
    contact_id: str,
) -> str:
    """Resolve move row ID from tool payload (move_id / move.id) or DB move history.

    NEVER falls through to payload['person']['id'] (which is the contact ID, not move ID).
    """
    if isinstance(payload, dict):
        if payload.get("move_id"):
            move_id = str(payload["move_id"])
            assert move_id != contact_id, f"move_id {move_id!r} unexpectedly equals contact_id"
            return move_id
        move_obj = payload.get("move")
        if isinstance(move_obj, dict) and move_obj.get("id"):
            move_id = str(move_obj["id"])
            assert move_id != contact_id, f"move.id {move_id!r} unexpectedly equals contact_id"
            return move_id
    rows = session.select(
        table,
        columns="id",
        filters={id_col: f"eq.{contact_id}"},
        order="moved_at.desc",
        limit=1,
    ).data
    assert rows and rows[0].get("id"), (
        f"Expected move row in {table} for {id_col}={contact_id!r} (payload={payload!r})"
    )
    move_id = str(rows[0]["id"])
    assert move_id != contact_id, f"Queried move_id {move_id!r} unexpectedly equals contact_id"
    return move_id


def _extract_list(payload: Any, *list_keys: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in (*list_keys, "contacts", "archived", "items", "sales", "events", "tasks", "entries"):
            val = payload.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


def _month_pv_for(totals: list[dict[str, Any]], person_id: str, month_prefix: str) -> float:
    return sum(
        float(row.get("total_pv") or 0)
        for row in totals
        if str(row.get("person_id")) == person_id
        and str(row.get("month") or "").startswith(month_prefix)
    )


def _delete_person_moves(
    session: SupabaseSession,
    person_id: str,
    *,
    mover_sessions: Sequence[SupabaseSession] = (),
) -> None:
    """Undo all ``pipeline_moves`` and ``customer_moves`` for ``person_id`` in strict LIFO order.

    Deleting ``public.people`` cascades cards/tasks/notes but NOT move history
    tables (no FK), and DELETE RLS requires ``moved_by = current_person_id()``
    plus ``board_card_access(..., true)`` while the person row still exists.
    """
    candidates: list[SupabaseSession] = []
    by_person_id: dict[str, SupabaseSession] = {}
    for cand in (*mover_sessions, session):
        pid = cand.persona.person_id
        if pid not in by_person_id:
            by_person_id[pid] = cand
            candidates.append(cand)

    readers = [session, *[cand for cand in candidates if cand is not session]]

    for table, col in (("pipeline_moves", "person_id"), ("customer_moves", "entry_id")):
        rows: list[dict[str, Any]] = []
        for reader in readers:
            resp = reader.select(
                table,
                columns="id,moved_by",
                filters={col: f"eq.{person_id}"},
                order="moved_at.desc,id.desc",
                raise_for_status=False,
            )
            if resp.ok and isinstance(resp.data, list) and resp.data:
                rows = [r for r in resp.data if isinstance(r, dict) and r.get("id")]
                break
        if not rows:
            continue
        remaining: list[tuple[str, str | None]] = [
            (str(r["id"]), str(r["moved_by"]) if r.get("moved_by") is not None else None)
            for r in rows
        ]
        # Up to len(remaining) + 1 passes handle same-millisecond timestamp ties safely.
        for _ in range(len(remaining) + 1):
            if not remaining:
                break
            progressed = False
            next_remaining: list[tuple[str, str | None]] = []
            for move_id, moved_by in remaining:
                ordered_deleters: list[SupabaseSession] = []
                if moved_by and moved_by in by_person_id:
                    ordered_deleters.append(by_person_id[moved_by])
                for cand in candidates:
                    if cand not in ordered_deleters:
                        ordered_deleters.append(cand)
                deleted = False
                for deleter in ordered_deleters:
                    del_resp = deleter.delete(
                        table,
                        filters={"id": f"eq.{move_id}"},
                        raise_for_status=False,
                    )
                    if del_resp.ok and isinstance(del_resp.data, list) and len(del_resp.data) > 0:
                        deleted = True
                        break
                if deleted:
                    progressed = True
                else:
                    next_remaining.append((move_id, moved_by))
            remaining = next_remaining
            if not progressed:
                break


def _cleanup_person(
    session: SupabaseSession,
    person_id: str | None,
    *,
    mover_sessions: Sequence[SupabaseSession] = (),
) -> None:
    """Zero-leak teardown for an ephemeral contact: restore, undo moves LIFO, delete (or archive)."""
    if not person_id:
        return
    session.restore_contact(person_id, raise_for_status=False)
    _delete_person_moves(session, person_id, mover_sessions=mover_sessions)
    del_resp = session.delete("people", filters={"id": f"eq.{person_id}"}, raise_for_status=False)
    deleted = del_resp.ok and isinstance(del_resp.data, list) and len(del_resp.data) > 0
    if not deleted:
        session.archive_contact(person_id, raise_for_status=False)


def _cleanup_row(session: SupabaseSession, table: str, row_id: str | None) -> None:
    if not row_id:
        return
    session.delete(table, filters={"id": f"eq.{row_id}"}, raise_for_status=False)


def _create_contact_via_rest(
    session: SupabaseSession,
    *,
    person_id: str,
    name: str,
    biz_class: str = "contact",
    list_tier: str = "A",
    rating: str = "warm",
    email: str | None = None,
) -> str:
    owner_id = session.persona.person_id
    payload: dict[str, Any] = {
        "id": person_id,
        "workspace_id": WORKSPACE_ID,
        "name": name,
        "biz_class": biz_class,
        "sponsor_id": owner_id,
        "owner_id": owner_id,
        "added_by": owner_id,
        "list_tier": list_tier,
        "rating": rating,
        "location": "Austin, TX",
    }
    if email is not None:
        payload["email"] = email
    resp = session.insert("people", payload)
    assert resp.ok, f"Failed inserting contact {person_id}: {resp.raw_text}"
    return person_id


class _OAuthCallbackServer:
    """Ephemeral 127.0.0.1 loopback server capturing OAuth 2.1 authorization callback params."""

    def __init__(self) -> None:
        self.received: dict[str, str] = {}
        self.event = threading.Event()
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                parent.received = {k: v[0] for k, v in params.items() if v}
                parent.event.set()
                body = b"<!doctype html><html><body><h1>Authorized</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._server.server_address[1]
        self.callback_url = f"http://127.0.0.1:{self.port}/callback"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def wait_for_callback(self, timeout_s: float = 15.0) -> dict[str, str]:
        assert self.event.wait(timeout=timeout_s), "Timed out waiting for OAuth callback redirect."
        return dict(self.received)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _probe_supabase_rejects_opaque_token(e2e_config: E2EConfig, token: str) -> int:
    """Confirm an opaque crmak_ token is NOT a Supabase JWT and is refused by PostgREST."""
    url = f"{e2e_config.supabase_url.rstrip('/')}/rest/v1/people?select=id&limit=1"
    req = urllib.request.Request(
        url,
        headers={
            "apikey": e2e_config.anon_key,
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


_DOWNLINE_CTRL_RE = re.compile(
    r"downline|team\s+(?:changes?|edits?|writes?|access|rework|cleanup|data)",
    re.IGNORECASE,
)
_GRANT_ENABLE_BTN_RE = re.compile(
    r"(?:allow|enable|grant)\s+.*(?:downline|team\s+(?:changes?|edits?|writes?|access))"
    r"|(?:downline|team\s+(?:changes?|edits?|writes?|access)).*(?:allow|enable|grant|off|\d+\s*(?:m|min|h|hr|hour))",
    re.IGNORECASE,
)
_DURATION_OPT_RE = re.compile(
    r"^(?:15|30|60)\s*(?:m|min|mins|minutes?)$|^(?:1|2|4)\s*(?:h|hr|hrs|hours?)$"
    r"|(?:allow|grant|enable)\s+(?:for\s+)?(?:15\s*min|30\s*min|1\s*h|1\s*hour|2\s*h|4\s*h)",
    re.IGNORECASE,
)
_GRANT_OFF_OPT_RE = re.compile(
    r"^(?:off|none|disabled?|revoke|turn off|end|stop|clear)$"
    r"|(?:revoke|turn off|end|stop|disable|clear)\s+.*(?:downline|grant|access|window)",
    re.IGNORECASE,
)
_GRANT_ACTIVE_TEXT_RE = re.compile(
    r"remaining|left|expires?|until|active|revoke|turn off|end\s+window",
    re.IGNORECASE,
)
_ACCESS_LEVEL_TEXT_RE = re.compile(
    r"read only|read\s*(&|and)\s*change|read,\s*change",
    re.IGNORECASE,
)
_ACCESS_COMBO_NAME_RE = re.compile(
    r"^(?!.*(?:downline|team\s+(?:changes?|edits?|writes?|access|rework|cleanup|data))).*(?:access|permission|read)",
    re.IGNORECASE,
)
_ACCESS_BTN_ANCHORED_RE = re.compile(
    r"^\s*(?:read only|read\s*(&|and)\s*change|read,\s*change\s*(&|and)\s*delete)\b",
    re.IGNORECASE,
)


def _access_select_locator(row_item: Any) -> Any:
    """Locate the 3-level access <select>/combobox, strictly excluding downline/team grant controls."""
    by_text = (
        row_item.locator("select:not([aria-hidden='true'])")
        .filter(has_text=_ACCESS_LEVEL_TEXT_RE)
        .filter(has_not_text=_DOWNLINE_CTRL_RE)
        .or_(
            row_item.get_by_role("combobox")
            .filter(has_text=_ACCESS_LEVEL_TEXT_RE)
            .filter(has_not_text=_DOWNLINE_CTRL_RE)
        )
    )
    by_name = row_item.get_by_role("combobox", name=_ACCESS_COMBO_NAME_RE).filter(
        has_not_text=_DOWNLINE_CTRL_RE
    )
    return by_text.or_(by_name)


def _locate_downline_zone(driver: AppDriver, row_item: Any) -> Any:
    """Locate the interactive downline-grant sub-container inside a Connected agents row."""
    interactive = driver.page.locator(
        "button, select:not([aria-hidden='true']), input, [role='switch'], [role='radio'], [role='combobox']"
    )
    return (
        row_item.locator("fieldset, [role='radiogroup'], [role='group'], div")
        .filter(has_text=_DOWNLINE_CTRL_RE)
        .filter(has=interactive)
    )


def _poll_downline_grant(
    session: SupabaseSession,
    connection_id: str,
    *,
    expect_active: bool,
    timeout_s: float = 8.0,
) -> str | None:
    """Poll agent_connections.downline_write_until until active/cleared or timeout."""
    deadline = time.monotonic() + timeout_s
    last_until: Any = None
    while time.monotonic() < deadline:
        rows = session.list_agent_connections()
        mine = next((c for c in rows if str(c.get("id")) == connection_id), None)
        assert mine is not None, f"Connection {connection_id!r} missing from list_agent_connections()"
        last_until = mine.get("downline_write_until")
        if expect_active and last_until is not None:
            return str(last_until)
        if not expect_active and last_until is None:
            return None
        time.sleep(0.2)
    raise AssertionError(
        f"Timed out waiting for downline_write_until expect_active={expect_active} "
        f"(last={last_until!r}, connection_id={connection_id!r})"
    )


def _select_duration_option_in_select(select_el: Any, option_re: re.Pattern[str]) -> bool:
    """Select an option matching option_re (or numeric minutes 1..240) in a native <select>."""
    chosen = select_el.evaluate(
        """(sel, pat) => {
            const re = new RegExp(pat, "i");
            for (const o of sel.options) {
                const label = (o.textContent || "").replace(/\\s+/g, " ").trim();
                const val = (o.value || "").trim();
                if (re.test(label) || /^(?:15|30|60|120|240)$/.test(val)) return o.value;
            }
            return null;
        }""",
        option_re.pattern,
    )
    if chosen is None:
        return False
    select_el.select_option(chosen)
    return True


def _enable_downline_grant_in_settings_ui(
    driver: AppDriver,
    session: SupabaseSession,
    *,
    label: str,
    connection_id: str,
) -> str:
    """Enable the 4h-capped time-boxed downline grant via Settings UI and verify DB + UI state."""
    row_item = driver.page.locator("ul[aria-label='Connected agents'] li").filter(has_text=label).first
    row_item.wait_for(state="visible", timeout=15_000)

    downline_zone = _locate_downline_zone(driver, row_item)
    direct_switch = row_item.get_by_role("switch", name=_DOWNLINE_CTRL_RE)
    direct_rg = row_item.get_by_role("radiogroup", name=_DOWNLINE_CTRL_RE)
    direct_combo = row_item.get_by_role("combobox", name=_DOWNLINE_CTRL_RE)
    direct_btn = row_item.get_by_role("button", name=_GRANT_ENABLE_BTN_RE)

    direct_switch.or_(direct_rg).or_(direct_combo).or_(direct_btn).or_(downline_zone).first.wait_for(
        state="visible", timeout=10_000
    )

    if direct_switch.count() > 0 and direct_switch.first.is_visible():
        if direct_switch.first.get_attribute("aria-checked") != "true":
            direct_switch.first.click()
    elif direct_rg.count() > 0 and direct_rg.first.is_visible():
        dur_radio = direct_rg.first.get_by_role("radio", name=_DURATION_OPT_RE).first
        dur_radio.wait_for(state="visible", timeout=8_000)
        dur_radio.click()
    elif direct_combo.count() > 0 and direct_combo.first.is_visible():
        tag = str(direct_combo.first.evaluate("el => el.tagName.toLowerCase()"))
        if tag == "select":
            assert _select_duration_option_in_select(direct_combo.first, _DURATION_OPT_RE)
        else:
            direct_combo.first.click()
            opt = driver.page.get_by_role("option", name=_DURATION_OPT_RE).first
            opt.wait_for(state="visible", timeout=8_000)
            opt.click()
    elif direct_btn.count() > 0 and direct_btn.first.is_visible():
        direct_btn.first.click()
        popup = driver.page.locator(
            "[role='dialog']:visible, [role='menu']:visible, [data-radix-popper-content-wrapper]:visible"
        )
        try:
            popup.last.wait_for(state="visible", timeout=1_500)
        except PlaywrightTimeoutError:
            pass
        else:
            p_choice = (
                popup.last.get_by_role("menuitem", name=_DURATION_OPT_RE)
                .or_(popup.last.get_by_role("option", name=_DURATION_OPT_RE))
                .or_(popup.last.get_by_role("radio", name=_DURATION_OPT_RE))
                .or_(popup.last.get_by_role("button", name=_DURATION_OPT_RE))
                .or_(popup.last.get_by_role("button", name=re.compile(r"^(?:Allow|Enable|Confirm|Save)\b", re.IGNORECASE)))
            )
            p_choice.first.wait_for(state="visible", timeout=6_000)
            p_choice.first.click()
    elif downline_zone.count() > 0:
        zone = downline_zone.last
        z_switch = zone.get_by_role("switch")
        z_radio = zone.get_by_role("radio", name=_DURATION_OPT_RE)
        z_dur_btn = zone.get_by_role("button", name=_DURATION_OPT_RE)
        z_enable_btn = zone.get_by_role("button", name=_GRANT_ENABLE_BTN_RE)
        z_select = (
            zone.locator("select:not([aria-hidden='true'])")
            .or_(zone.get_by_role("combobox"))
            .filter(has_not_text=_ACCESS_LEVEL_TEXT_RE)
        )
        if z_switch.count() > 0 and z_switch.first.is_visible():
            if z_switch.first.get_attribute("aria-checked") != "true":
                z_switch.first.click()
        elif z_radio.count() > 0 and z_radio.first.is_visible():
            z_radio.first.click()
        elif z_dur_btn.count() > 0 and z_dur_btn.first.is_visible():
            z_dur_btn.first.click()
        elif z_enable_btn.count() > 0 and z_enable_btn.first.is_visible():
            z_enable_btn.first.click()
            popup = driver.page.locator(
                "[role='dialog']:visible, [role='menu']:visible, [data-radix-popper-content-wrapper]:visible"
            )
            try:
                popup.last.wait_for(state="visible", timeout=1_500)
            except PlaywrightTimeoutError:
                pass
            else:
                p_choice = (
                    popup.last.get_by_role("menuitem", name=_DURATION_OPT_RE)
                    .or_(popup.last.get_by_role("option", name=_DURATION_OPT_RE))
                    .or_(popup.last.get_by_role("radio", name=_DURATION_OPT_RE))
                    .or_(popup.last.get_by_role("button", name=_DURATION_OPT_RE))
                    .or_(popup.last.get_by_role("button", name=re.compile(r"^(?:Allow|Enable|Confirm|Save)\b", re.IGNORECASE)))
                )
                p_choice.first.wait_for(state="visible", timeout=6_000)
                p_choice.first.click()
        elif z_select.count() > 0 and z_select.first.is_visible():
            tag = str(z_select.first.evaluate("el => el.tagName.toLowerCase()"))
            if tag == "select":
                assert _select_duration_option_in_select(z_select.first, _DURATION_OPT_RE)
            else:
                z_select.first.click()
                opt = driver.page.get_by_role("option", name=_DURATION_OPT_RE).first
                opt.wait_for(state="visible", timeout=8_000)
                opt.click()
        else:
            pytest.fail(f"Downline grant zone in Settings row for {label!r} had no recognized interactive control.")
    else:
        pytest.fail(f"No interactive downline grant control found in Settings row for {label!r}.")

    until_raw = _poll_downline_grant(session, connection_id, expect_active=True)
    assert until_raw is not None
    until_dt = datetime.fromisoformat(until_raw)
    now_utc = datetime.now(UTC)
    assert now_utc < until_dt <= now_utc + timedelta(hours=4, minutes=1), (
        f"UI-enabled downline_write_until out of (now, now+4h] bounds: {until_raw!r}"
    )

    # Poll UI up to 5s until React re-renders active grant state after DB commit
    ui_deadline = time.monotonic() + 5.0
    has_ui_active = False
    while time.monotonic() < ui_deadline:
        cur_zone = _locate_downline_zone(driver, row_item)
        has_zone = cur_zone.count() > 0
        zone_scope = cur_zone.last if has_zone else row_item

        sw = row_item.get_by_role("switch", name=_DOWNLINE_CTRL_RE)
        z_sw = zone_scope.get_by_role("switch")
        sw_vis = sw.count() > 0 and sw.first.is_visible()
        z_sw_vis = has_zone and z_sw.count() > 0 and z_sw.first.is_visible()
        switch_on = (
            (sw_vis and sw.first.get_attribute("aria-checked") == "true")
            or (z_sw_vis and z_sw.first.get_attribute("aria-checked") == "true")
        )
        if sw_vis or z_sw_vis:
            if switch_on:
                has_ui_active = True
                break
            driver.page.wait_for_timeout(150)
            continue

        off_btn = row_item.get_by_role("button", name=_GRANT_OFF_OPT_RE).filter(
            has_not_text=re.compile(r"disconnect", re.IGNORECASE)
        )
        off_btn_visible = off_btn.count() > 0 and off_btn.first.is_visible()

        dur_radio_checked = False
        for rg_scope in (
            *([direct_rg.first] if direct_rg.count() > 0 and direct_rg.first.is_visible() else []),
            *([zone_scope] if has_zone else []),
        ):
            checked_radios = rg_scope.locator("[role='radio'][aria-checked='true'], input[type='radio']:checked")
            for idx in range(checked_radios.count()):
                r_el = checked_radios.nth(idx)
                if r_el.is_visible():
                    r_label = str(
                        r_el.evaluate(
                            """el => (
                                (el.closest("label") && el.closest("label").textContent)
                                || el.getAttribute("aria-label")
                                || el.textContent
                                || el.value
                                || ""
                            ).replace(/\\s+/g, " ").trim()"""
                        )
                    )
                    if _DURATION_OPT_RE.search(r_label) or re.fullmatch(r"(?:15|30|60|120|240)", r_label):
                        dur_radio_checked = True
                        break
            if dur_radio_checked:
                break

        select_active = False
        z_sel_loc = (
            zone_scope.locator("select:not([aria-hidden='true'])")
            .or_(zone_scope.get_by_role("combobox"))
            .filter(has_not_text=_ACCESS_LEVEL_TEXT_RE)
        )
        for sel_loc in (
            *([direct_combo.first] if direct_combo.count() > 0 and direct_combo.first.is_visible() else []),
            *([z_sel_loc.first] if has_zone and z_sel_loc.count() > 0 else []),
        ):
            if sel_loc.is_visible():
                s_tag = str(sel_loc.evaluate("el => el.tagName.toLowerCase()"))
                if s_tag == "select":
                    s_val = str(sel_loc.evaluate("el => (el.value || '').trim().toLowerCase()"))
                    if s_val not in ("", "0", "off", "none", "false", "disabled"):
                        select_active = True
                        break
                elif _DURATION_OPT_RE.search((sel_loc.inner_text() or "").strip()):
                    select_active = True
                    break

        text_active = bool(
            _GRANT_ACTIVE_TEXT_RE.search(zone_scope.inner_text())
            or _GRANT_ACTIVE_TEXT_RE.search(row_item.inner_text())
        )

        if off_btn_visible or dur_radio_checked or select_active or text_active:
            has_ui_active = True
            break
        driver.page.wait_for_timeout(150)

    assert has_ui_active, f"Expected active downline grant indicator in Settings row: {row_item.inner_text()!r}"
    return until_raw


def _revoke_downline_grant_in_settings_ui(
    driver: AppDriver,
    session: SupabaseSession,
    *,
    label: str,
    connection_id: str,
) -> None:
    """Revoke an active downline grant via Settings UI and verify DB downline_write_until is None."""
    row_item = driver.page.locator("ul[aria-label='Connected agents'] li").filter(has_text=label).first
    row_item.wait_for(state="visible", timeout=15_000)

    downline_zone = _locate_downline_zone(driver, row_item)
    active_switch = row_item.get_by_role("switch", name=_DOWNLINE_CTRL_RE)
    direct_rg = row_item.get_by_role("radiogroup", name=_DOWNLINE_CTRL_RE)
    direct_combo = row_item.get_by_role("combobox", name=_DOWNLINE_CTRL_RE)
    off_btn = row_item.get_by_role("button", name=_GRANT_OFF_OPT_RE).filter(
        has_not_text=re.compile(r"disconnect", re.IGNORECASE)
    )

    active_switch.or_(direct_rg).or_(direct_combo).or_(off_btn).or_(downline_zone).first.wait_for(
        state="visible", timeout=10_000
    )

    if active_switch.count() > 0 and active_switch.first.is_visible():
        if active_switch.first.get_attribute("aria-checked") == "true":
            active_switch.first.click()
    elif off_btn.count() > 0 and off_btn.first.is_visible():
        off_btn.first.click()
    elif direct_rg.count() > 0 and direct_rg.first.is_visible():
        off_radio = direct_rg.first.get_by_role("radio", name=_GRANT_OFF_OPT_RE).first
        off_radio.wait_for(state="visible", timeout=8_000)
        off_radio.click()
    elif direct_combo.count() > 0 and direct_combo.first.is_visible():
        tag = str(direct_combo.first.evaluate("el => el.tagName.toLowerCase()"))
        if tag == "select":
            chosen = direct_combo.first.evaluate(
                """(sel, pat) => {
                    const re = new RegExp(pat, "i");
                    for (const o of sel.options) {
                        const label = (o.textContent || "").replace(/\\s+/g, " ").trim();
                        const val = (o.value || "").trim();
                        if (re.test(label) || val === "0" || val === "") return o.value;
                    }
                    return null;
                }""",
                _GRANT_OFF_OPT_RE.pattern,
            )
            assert chosen is not None
            direct_combo.first.select_option(chosen)
        else:
            direct_combo.first.click()
            opt = driver.page.get_by_role("option", name=_GRANT_OFF_OPT_RE).first
            opt.wait_for(state="visible", timeout=8_000)
            opt.click()
    elif downline_zone.count() > 0:
        zone = downline_zone.last
        z_switch = zone.get_by_role("switch")
        z_off_radio = zone.get_by_role("radio", name=_GRANT_OFF_OPT_RE)
        z_off_btn = zone.get_by_role("button", name=_GRANT_OFF_OPT_RE).filter(
            has_not_text=re.compile(r"disconnect", re.IGNORECASE)
        )
        z_select = (
            zone.locator("select:not([aria-hidden='true'])")
            .or_(zone.get_by_role("combobox"))
            .filter(has_not_text=_ACCESS_LEVEL_TEXT_RE)
        )
        if z_switch.count() > 0 and z_switch.first.is_visible():
            if z_switch.first.get_attribute("aria-checked") == "true":
                z_switch.first.click()
        elif z_off_btn.count() > 0 and z_off_btn.first.is_visible():
            z_off_btn.first.click()
        elif z_off_radio.count() > 0 and z_off_radio.first.is_visible():
            z_off_radio.first.click()
        elif z_select.count() > 0 and z_select.first.is_visible():
            tag = str(z_select.first.evaluate("el => el.tagName.toLowerCase()"))
            if tag == "select":
                chosen = z_select.first.evaluate(
                    """(sel, pat) => {
                        const re = new RegExp(pat, "i");
                        for (const o of sel.options) {
                            const label = (o.textContent || "").replace(/\\s+/g, " ").trim();
                            const val = (o.value || "").trim();
                            if (re.test(label) || val === "0" || val === "") return o.value;
                        }
                        return null;
                    }""",
                    _GRANT_OFF_OPT_RE.pattern,
                )
                assert chosen is not None
                z_select.first.select_option(chosen)
            else:
                z_select.first.click()
                opt = driver.page.get_by_role("option", name=_GRANT_OFF_OPT_RE).first
                opt.wait_for(state="visible", timeout=8_000)
                opt.click()
        else:
            pytest.fail(f"Downline grant zone in Settings row for {label!r} had no revoke/off control.")
    else:
        pytest.fail(f"No interactive downline grant revoke control found in Settings row for {label!r}.")

    after_until = _poll_downline_grant(session, connection_id, expect_active=False)
    assert after_until is None


def _set_access_in_settings_ui(
    driver: AppDriver,
    *,
    label: str,
    option_pattern: str,
    select_value: str,
) -> None:
    """Live-switch a connection's 3-level access in Settings UI (disambiguated from downline controls)."""
    row_item = driver.page.locator("ul[aria-label='Connected agents'] li").filter(has_text=label).first
    row_item.wait_for(state="visible", timeout=15_000)

    opt_re = re.compile(option_pattern, re.IGNORECASE)
    ctrl = row_item.get_by_role("radio", name=opt_re).or_(
        row_item.locator("button:not([aria-expanded])").filter(has_text=opt_re)
    )
    access_select = _access_select_locator(row_item)
    ctrl.or_(access_select).first.wait_for(state="visible", timeout=10_000)
    if ctrl.count() > 0:
        ctrl.first.click()
    elif access_select.count() > 0:
        by_text = (
            row_item.locator("select:not([aria-hidden='true'])")
            .filter(has_text=_ACCESS_LEVEL_TEXT_RE)
            .filter(has_not_text=_DOWNLINE_CTRL_RE)
            .or_(
                row_item.get_by_role("combobox")
                .filter(has_text=_ACCESS_LEVEL_TEXT_RE)
                .filter(has_not_text=_DOWNLINE_CTRL_RE)
            )
        )
        sel_target = by_text.first if by_text.count() > 0 and by_text.first.is_visible() else access_select.first
        tag = str(sel_target.evaluate("el => el.tagName.toLowerCase()"))
        if tag == "select":
            sel_target.select_option(select_value)
        else:
            sel_target.click()
            opt = driver.page.get_by_role("option", name=opt_re).first
            opt.wait_for(state="visible", timeout=10_000)
            opt.click()
    else:
        pytest.fail(f"No live 3-level access control found in Settings row for {label!r}.")


# ===========================================================================
# TIER 1 — Confirmed A1-A5 Happy Path (8 tests, >= 7 required)
# ===========================================================================


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t1_a1_three_level_pairing_and_live_upgrade_downgrade(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A1: 3-level access at pairing and live read->write->delete->read change without re-pairing."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")

    # Pair initially as read-only and keep the EXACT same connection_key across live changes
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="read",
        label=f"E2E F18 LiveAccess {unique_tag}",
    )
    same_key = handle.connection_key
    schemas = _tool_schemas(agent_client, same_key)

    contact_id: str | None = None
    try:
        # 1) Read-only level
        w_read = _mcp_ok(agent_client.mcp_call_tool(same_key, "whoami"), "whoami(read)")
        assert w_read["access"] == "read"
        _http_refused(
            agent_client.call_tool_http(same_key, "add_prospect", {"name": f"Denied {unique_tag}"}),
            "add_prospect(read)",
            statuses=(403,),
        )
        _http_refused(
            agent_client.call_tool_http(
                same_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", "c5", ("id", "person_id", "contact_id")),
            ),
            "archive_contact(read)",
            statuses=(403,),
        )

        # 2) Live upgrade to write (no re-pairing)
        ibo_sess.set_agent_connection_access(handle.connection_id, "write")
        w_write = _mcp_ok(agent_client.mcp_call_tool(same_key, "whoami"), "whoami(write)")
        assert w_write["access"] == "write"
        created = _mcp_ok(
            agent_client.mcp_call_tool(same_key, "add_prospect", {"name": f"LiveA1 {unique_tag}"}),
            "add_prospect(write)",
        )
        contact_id = _extract_id(created, "prospect", "person")
        _http_refused(
            agent_client.call_tool_http(
                same_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(write)",
            statuses=(403,),
        )

        # 3) Live upgrade to delete (same connection_key)
        ibo_sess.set_agent_connection_access(handle.connection_id, "delete")
        w_del = _mcp_ok(agent_client.mcp_call_tool(same_key, "whoami"), "whoami(delete)")
        assert w_del["access"] == "delete"
        assert "archive_contact" in w_del.get("can", [])
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(delete)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "restore_contact(delete)",
        )

        # 4) Live downgrade back to read (same connection_key immediately locked down)
        ibo_sess.set_agent_connection_access(handle.connection_id, "read")
        w_down = _mcp_ok(agent_client.mcp_call_tool(same_key, "whoami"), "whoami(downgraded)")
        assert w_down["access"] == "read"
        _http_refused(
            agent_client.call_tool_http(same_key, "add_prospect", {"name": f"Blocked {unique_tag}"}),
            "add_prospect(downgraded)",
            statuses=(403,),
        )
        _http_refused(
            agent_client.call_tool_http(
                same_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(downgraded)",
            statuses=(403,),
        )

        # 5) Direct pairing at delete level + MCP initialize.instructions updated for F18
        direct_handle = agent_client.pair_for_persona(
            ibo_sess,
            access="delete",
            label=f"E2E F18 DirectDelete {unique_tag}",
        )
        init_del = agent_client.mcp_initialize(direct_handle.connection_key, protocol_version="2025-11-25")
        assert init_del.http_status == 200 and init_del.error is None
        assert isinstance(init_del.result, dict)
        instructions = str(init_del.result.get("instructions") or "")
        assert instructions.strip(), "Expected non-empty MCP initialize instructions"
        assert "nothing can be deleted" not in instructions.lower(), (
            f"Stale pre-M5 MCP instructions still say nothing can be deleted: {instructions!r}"
        )
        assert "nothing can ever be deleted" not in instructions.lower(), (
            f"Stale pre-M5 MCP instructions still say nothing can ever be deleted: {instructions!r}"
        )
        assert_no_secret_leak(init_del)

        w_direct = _mcp_ok(
            agent_client.mcp_call_tool(direct_handle.connection_key, "whoami"),
            "whoami(direct delete)",
        )
        assert w_direct["access"] == "delete"
        assert_no_secret_leak(w_direct)
    finally:
        _cleanup_person(ibo_sess, contact_id)


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.visual
@pytest.mark.mode("supabase")
def test_f18_t1_a1_oauth_21_three_scopes_consent_pkce_and_refresh(
    e2e_config: E2EConfig,
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A1: OAuth 2.1 discovery (crm:read/write/delete), 3-option consent UI, PKCE S256, opaque token, refresh."""
    _require_agent_ready(agent_client, require_oauth=True)
    ibo_sess = supabase_client.as_persona("ibo")
    ibo = get_persona("ibo")

    # 1) Discovery metadata advertises all 3 scopes
    pr_resp = agent_client.discover_protected_resource()
    assert pr_resp.status == 200 and isinstance(pr_resp.body, dict)
    assert {"crm:read", "crm:write", "crm:delete"} <= set(pr_resp.body.get("scopes_supported") or [])

    as_resp = agent_client.discover_auth_server()
    assert as_resp.status == 200 and isinstance(as_resp.body, dict)
    assert {"crm:read", "crm:write", "crm:delete"} <= set(as_resp.body.get("scopes_supported") or [])

    oidc_resp = agent_client.discover_auth_server(oidc=True)
    assert oidc_resp.status == 200 and isinstance(oidc_resp.body, dict)
    assert {"crm:read", "crm:write", "crm:delete"} <= set(oidc_resp.body.get("scopes_supported") or [])

    callback_server = _OAuthCallbackServer()
    try:
        reg = agent_client.oauth_register(
            [callback_server.callback_url],
            client_name=f"E2E F18 OAuth {unique_tag}",
        )
        assert reg.status == 201 and isinstance(reg.body, dict)
        client_id = str(reg.body["client_id"])
        assert client_id.startswith("crmoc_")

        pkce = generate_pkce()
        state = f"st-{unique_tag}"
        resource = f"{e2e_config.agent_url.rstrip('/')}/mcp"
        auth_url = agent_client.build_authorize_url(
            e2e_config.base_url,
            client_id=client_id,
            redirect_uri=callback_server.callback_url,
            code_challenge=pkce.challenge,
            state=state,
            scope="crm:delete",
            resource=resource,
        )

        driver = app_session("ibo", viewport="desktop")
        driver.page.goto(auth_url, wait_until="domcontentloaded")
        driver.wait_app_ready()

        # Wait unconditionally past <AuthLoading> for Allow button and all 3 interactive access options
        allow_btn = driver.page.get_by_role(
            "button", name=re.compile(r"^(Allow|Approve|Connect|Authorize)\b", re.IGNORECASE)
        )
        allow_btn.first.wait_for(state="visible", timeout=15_000)

        read_opt = (
            driver.page.get_by_role("radio", name=re.compile(r"^\s*read only\b", re.IGNORECASE))
            .or_(driver.page.get_by_role("button", name=re.compile(r"^\s*read only\b", re.IGNORECASE)))
            .or_(driver.page.get_by_label(re.compile(r"^\s*read only\b", re.IGNORECASE)))
        )
        write_opt = (
            driver.page.get_by_role("radio", name=re.compile(r"^\s*read\s*(&|and)\s*change\b", re.IGNORECASE))
            .or_(driver.page.get_by_role("button", name=re.compile(r"^\s*read\s*(&|and)\s*change\b", re.IGNORECASE)))
            .or_(driver.page.get_by_label(re.compile(r"^\s*read\s*(&|and)\s*change\b", re.IGNORECASE)))
        )
        delete_opt = (
            driver.page.get_by_role("radio", name=re.compile(r"read,\s*change.*delete", re.IGNORECASE))
            .or_(driver.page.get_by_role("button", name=re.compile(r"read,\s*change.*delete", re.IGNORECASE)))
            .or_(driver.page.get_by_label(re.compile(r"read,\s*change.*delete", re.IGNORECASE)))
        )
        read_opt.first.wait_for(state="visible", timeout=10_000)
        write_opt.first.wait_for(state="visible", timeout=10_000)
        delete_opt.first.wait_for(state="visible", timeout=10_000)

        # Outdated pre-M5 "Nothing can ever be deleted" copy must be gone
        body_text = driver.page.locator("body").inner_text()
        assert "nothing can ever be deleted" not in body_text.lower()
        assert "nothing can be deleted" not in body_text.lower()

        driver.assert_healthy(check_overflow=True)
        driver.assert_sensitive(["name"], forbidden_raw_values=[ibo.name, *SEEDED_SECRET_IDS])
        assert_page_brand_neutral(driver.page)

        # Unconditionally click Read, change & delete, then Allow
        delete_opt.first.click()
        allow_btn.first.click()

        cb = callback_server.wait_for_callback()
        assert cb.get("error") is None, f"OAuth consent returned error: {cb!r}"
        assert cb.get("state") == state
        code = cb.get("code")
        assert code

        tok_resp = agent_client.oauth_exchange_code(
            code=code,
            code_verifier=pkce.verifier,
            redirect_uri=callback_server.callback_url,
            client_id=client_id,
            resource=resource,
        )
        assert tok_resp.status == 200 and isinstance(tok_resp.body, dict)
        access_token = str(tok_resp.body.get("access_token") or "")
        refresh_token = str(tok_resp.body.get("refresh_token") or "")

        # Track IMMEDIATELY on HTTP 200 BEFORE any assertions or DB lookups
        handle = agent_client.track_connection(
            AgentConnectionHandle(
                connection_id="",
                connection_key=access_token,
                access="delete",
                label=f"E2E F18 OAuth {unique_tag}",
                owner_persona="ibo",
                refresh_token=refresh_token or None,
                _session=ibo_sess,
            )
        )

        # Resolve & assert persisted connection row before validating tokens/scope
        conns = ibo_sess.list_agent_connections()
        matching = [c for c in conns if not c.get("revoked_at") and unique_tag in str(c.get("label") or "")]
        assert matching, f"Expected persisted OAuth connection for {unique_tag!r} in list_agent_connections()"
        handle.connection_id = str(matching[0]["id"])
        assert handle.connection_id
        assert matching[0].get("access") == "delete"

        assert access_token.startswith("crmak_")
        assert refresh_token.startswith("crmrt_")
        assert "crm:delete" in str(tok_resp.body.get("scope") or "")

        # Verify opaque crmak_ token is NOT a Supabase JWT
        rest_status = _probe_supabase_rejects_opaque_token(e2e_config, access_token)
        assert rest_status == 401

        w1 = _mcp_ok(agent_client.mcp_call_tool(access_token, "whoami"), "whoami(oauth)")
        assert w1["access"] == "delete"
        assert_no_secret_leak(w1)

        # Refresh rotates both tokens and preserves delete access
        ref_resp = agent_client.oauth_refresh(
            refresh_token=refresh_token,
            client_id=client_id,
            resource=resource,
        )
        assert ref_resp.status == 200 and isinstance(ref_resp.body, dict)
        new_access = str(ref_resp.body["access_token"])
        new_refresh = str(ref_resp.body["refresh_token"])
        assert new_access.startswith("crmak_") and new_access != access_token
        assert new_refresh.startswith("crmrt_") and new_refresh != refresh_token
        handle.connection_key = new_access
        handle.refresh_token = new_refresh

        assert agent_client.call_tool_http(access_token, "whoami").status == 401
        w2 = _mcp_ok(agent_client.mcp_call_tool(new_access, "whoami"), "whoami(refreshed)")
        assert w2["access"] == "delete"
        assert_no_secret_leak(w2)
    finally:
        callback_server.close()


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t1_a5_reversible_contact_archive_alias_list_restore_preserves_pv(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A5: archive_contact + alias delete_contact, list_archived_contacts, restore_contact preserve sales & PV."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 Archive {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    month_prefix = date.today().strftime("%Y-%m")
    c_a: str | None = None
    c_b: str | None = None
    try:
        res_a = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_customer",
                {"full_name": f"Archive Alpha {unique_tag}", "email": f"a-{unique_tag}@example.com"},
            ),
            "add_customer(a)",
        )
        c_a = _extract_id(res_a, "customer", "person")

        res_b = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": f"Archive Beta {unique_tag}"},
            ),
            "add_prospect(b)",
        )
        c_b = _extract_id(res_b, "prospect", "person")

        # Insert current-month sale on c_a to verify PV/sales preservation across archive
        ibo_sess.insert(
            "sales",
            {
                "id": f"e2e-s-{unique_tag}",
                "workspace_id": WORKSPACE_ID,
                "customer_id": c_a,
                "product": f"Starter Kit {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 195,
                "pv": 65,
                "person_id": "2",
            },
        )
        pv_before = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix)

        # Archive c_a with archive_contact and c_b with delete_contact alias
        arch_a = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", c_a, ("id", "person_id", "contact_id")),
            ),
            "archive_contact",
        )
        arch_b = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_contact",
                _id_arg(schemas, "delete_contact", c_b, ("id", "person_id", "contact_id")),
            ),
            "delete_contact",
        )
        assert_no_secret_leak(arch_a)
        assert_no_secret_leak(arch_b)

        # Verify rows are soft-archived in public.people (NOT hard-deleted)
        rows = ibo_sess.select(
            "people",
            columns="id,archived_at,archived_by",
            filters={"id": f"in.({c_a},{c_b})"},
        ).data
        assert len(rows) == 2
        for row in rows:
            assert row["archived_at"] is not None
            assert row["archived_by"] == "2"

        # Hidden from default active list tools
        active_custs = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_customers", {"search": unique_tag}),
            "list_customers",
        )
        assert not any(c["id"] == c_a for c in active_custs.get("customers", []))
        active_pros = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_prospects", {"search": unique_tag}),
            "list_prospects",
        )
        assert not any(p["id"] == c_b for p in active_pros.get("prospects", []))

        # Visible in list_archived_contacts
        archived_res = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_archived_contacts", {}),
            "list_archived_contacts",
        )
        archived_ids = {str(r.get("id")) for r in _extract_list(archived_res)}
        assert c_a in archived_ids and c_b in archived_ids
        assert_no_secret_leak(archived_res)

        # Historical sales row and exact monthly PV preserved
        sales_rows = ibo_sess.select("sales", columns="id,pv,amount", filters={"customer_id": f"eq.{c_a}"}).data
        assert len(sales_rows) == 1 and float(sales_rows[0]["pv"]) == 65.0
        pv_after = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix)
        assert pv_after == pytest.approx(pv_before)

        # Restore c_a and verify return to active lists
        restored = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", c_a, ("id", "person_id", "contact_id")),
            ),
            "restore_contact",
        )
        assert_no_secret_leak(restored)
        restored_row = ibo_sess.select(
            "people",
            columns="id,archived_at,archived_by",
            filters={"id": f"eq.{c_a}"},
        ).data[0]
        assert restored_row["archived_at"] is None
        assert restored_row["archived_by"] is None

        active_after = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_customers", {"search": unique_tag}),
            "list_customers(restored)",
        )
        assert any(c["id"] == c_a for c in active_after.get("customers", []))
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=30))
    finally:
        _cleanup_person(ibo_sess, c_a)
        _cleanup_person(ibo_sess, c_b)


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t1_a2_delete_card_task_card_note_check_in_and_learning(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A2: Full-parity delete of own card_task, card_note, manual check-in, and learning entry."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 DelCore {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    person_id: str | None = None
    learning_id: str | None = None
    try:
        added = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {"name": f"DelCore {unique_tag}"},
            ),
            "add_prospect",
        )
        person_id = _extract_id(added, "prospect", "person")

        task_res = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {"person_id": person_id, "board": "recruiting", "title": f"Temp Task {unique_tag}"},
            ),
            "add_card_task",
        )
        task_id = _extract_id(task_res, "task")

        note_res = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_note",
                {"person_id": person_id, "board": "recruiting", "body": f"Temp Note {unique_tag}"},
            ),
            "add_card_note",
        )
        note_id = _extract_id(note_res, "note")

        chk_res = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "log_check_in",
                {"person_id": person_id, "note": f"Temp Checkin {unique_tag}"},
            ),
            "log_check_in",
        )
        chk_id = _extract_id(chk_res, "check_in")

        lrn_res = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "log_learning",
                {"kind": "pages", "title": f"Temp Book {unique_tag}", "amount": 12, "unit": "pages"},
            ),
            "log_learning",
        )
        learning_id = _extract_id(lrn_res, "entry")

        # Delete each entity via MCP delete tools
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_card_task",
                _id_arg(schemas, "delete_card_task", task_id, ("task_id", "id")),
            ),
            "delete_card_task",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_card_note",
                _id_arg(schemas, "delete_card_note", note_id, ("note_id", "id")),
            ),
            "delete_card_note",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_check_in",
                _id_arg(schemas, "delete_check_in", chk_id, ("check_in_id", "id")),
            ),
            "delete_check_in",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_learning",
                _id_arg(schemas, "delete_learning", learning_id, ("entry_id", "learning_id", "id")),
            ),
            "delete_learning",
        )

        # Verify absence on re-read
        card = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "get_card",
                {"person_id": person_id, "board": "recruiting"},
            ),
            "get_card",
        )
        assert not any(t["id"] == task_id for t in card.get("tasks", []))
        assert not any(n["id"] == note_id for n in card.get("notes", []))

        chks = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_check_ins", {"person_id": person_id}),
            "list_check_ins",
        )
        assert not any(c["id"] == chk_id for c in chks.get("check_ins", []))

        lrns = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "list_learning"), "list_learning")
        assert not any(e["id"] == learning_id for e in lrns.get("entries", []))

        audits = ibo_sess.list_agent_audit(handle.connection_id, limit=30)
        audited_tools = {a.get("tool") for a in audits}
        assert {"delete_card_task", "delete_card_note", "delete_check_in", "delete_learning"} <= audited_tools
        assert_no_secret_leak(audits)
    finally:
        _cleanup_row(ibo_sess, "learning", learning_id)
        _cleanup_person(ibo_sess, person_id)


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t1_a2_a3_full_parity_sales_and_events_crud_and_delete(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A2/A3: Full-parity list/log/update/delete_sale and create/update/delete_event via MCP."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 SalesEvents {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cust_id: str | None = None
    sale_id: str | None = None
    event_id: str | None = None
    try:
        added_c = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_customer",
                {"full_name": f"SalesCust {unique_tag}"},
            ),
            "add_customer",
        )
        cust_id = _extract_id(added_c, "customer", "person")

        # Sales CRUD + delete
        log_sale_args: dict[str, Any] = {
            _pick_param(schemas, "log_sale", ("customer_id", "person_id")): cust_id,
            "product": f"Bundle {unique_tag}",
            "amount": 120,
            "pv": 40,
            "date": date.today().isoformat(),
        }
        sale_res = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "log_sale", log_sale_args),
            "log_sale",
        )
        sale_id = _extract_id(sale_res, "sale")
        assert_no_secret_leak(sale_res)

        sales_before = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_sales", {}),
            "list_sales(before)",
        )
        assert any(str(s.get("id")) == sale_id for s in _extract_list(sales_before, "sales"))

        upd_sale_args: dict[str, Any] = {
            _pick_param(schemas, "update_sale", ("sale_id", "id")): sale_id,
            "amount": 150,
            "pv": 50,
        }
        _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "update_sale", upd_sale_args),
            "update_sale",
        )
        sale_row = ibo_sess.select("sales", columns="id,amount,pv", filters={"id": f"eq.{sale_id}"}).data[0]
        assert float(sale_row["amount"]) == 150.0 and float(sale_row["pv"]) == 50.0

        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_sale",
                _id_arg(schemas, "delete_sale", sale_id, ("sale_id", "id")),
            ),
            "delete_sale",
        )
        sales_after = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_sales", {}),
            "list_sales(after)",
        )
        assert not any(str(s.get("id")) == sale_id for s in _extract_list(sales_after, "sales"))

        # Events CRUD + delete
        ev_schema_props = (schemas["create_event"].get("inputSchema") or {}).get("properties") or {}
        create_ev_args: dict[str, Any] = {
            "name": f"Workshop {unique_tag}",
            "date": (date.today() + timedelta(days=10)).isoformat(),
            "location": "Austin, TX",
        }
        if "category_id" in ev_schema_props:
            create_ev_args["category_id"] = "w1-monthly_meeting"
        elif "category" in ev_schema_props:
            create_ev_args["category"] = "monthly_meeting"
        elif "type" in ev_schema_props:
            create_ev_args["type"] = "monthly_meeting"
        if "format" in ev_schema_props:
            create_ev_args["format"] = "both"

        ev_res = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "create_event", create_ev_args),
            "create_event",
        )
        event_id = _extract_id(ev_res, "event")
        assert_no_secret_leak(ev_res)

        upcoming_before = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_upcoming_events"),
            "list_upcoming_events(before)",
        )
        assert any(ev.get("id") == event_id for ev in upcoming_before.get("events", []))

        upd_ev_args: dict[str, Any] = {
            _pick_param(schemas, "update_event", ("event_id", "id")): event_id,
            "location": "Dallas, TX",
        }
        _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "update_event", upd_ev_args),
            "update_event",
        )
        ev_row = ibo_sess.select("events", columns="id,location", filters={"id": f"eq.{event_id}"}).data[0]
        assert ev_row["location"] == "Dallas, TX"

        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_event",
                _id_arg(schemas, "delete_event", event_id, ("event_id", "id")),
            ),
            "delete_event",
        )
        upcoming_after = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_upcoming_events"),
            "list_upcoming_events(after)",
        )
        assert not any(ev.get("id") == event_id for ev in upcoming_after.get("events", []))
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=30))
    finally:
        _cleanup_row(ibo_sess, "sales", sale_id)
        _cleanup_row(ibo_sess, "events", event_id)
        _cleanup_person(ibo_sess, cust_id)


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t1_a2_customer_columns_moves_undo_and_unified_contact_fields(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A2: list_customer_columns, move_customer_card, undo_customer_move, undo_pipeline_move & unified fields."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 MovesUndo {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    person_id: str | None = None
    try:
        add_props = (schemas.get("add_prospect", {}).get("inputSchema") or {}).get("properties") or {}
        upd_props = (schemas.get("update_prospect", {}).get("inputSchema") or {}).get("properties") or {}
        assert {"list_tier", "rating", "how_known"} <= set(add_props), (
            f"F18 requires add_prospect to expose list_tier/rating/how_known; got {sorted(add_props)}"
        )
        assert {"list_tier", "rating", "how_known"} <= set(upd_props), (
            f"F18 requires update_prospect to expose list_tier/rating/how_known; got {sorted(upd_props)}"
        )

        # Create with distinct initial unified fields (B / warm / Gym) and assert DB persistence
        created = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_prospect",
                {
                    "name": f"Unified {unique_tag}",
                    "list_tier": "B",
                    "rating": "warm",
                    "how_known": f"Gym {unique_tag}",
                },
            ),
            "add_prospect(unified)",
        )
        person_id = _extract_id(created, "prospect", "person")
        p_before = ibo_sess.select(
            "people",
            columns="id,list_tier,rating,how_known",
            filters={"id": f"eq.{person_id}"},
        ).data[0]
        assert p_before["list_tier"] == "B"
        assert p_before["rating"] == "warm"
        assert p_before["how_known"] == f"Gym {unique_tag}"

        # Update to NEW unified fields (A / hot / Cafe) and assert DB transitioned
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_prospect",
                {
                    "id": person_id,
                    "list_tier": "A",
                    "rating": "hot",
                    "how_known": f"Cafe {unique_tag}",
                },
            ),
            "update_prospect(unified)",
        )
        p_after = ibo_sess.select(
            "people",
            columns="id,list_tier,rating,how_known",
            filters={"id": f"eq.{person_id}"},
        ).data[0]
        assert p_after["list_tier"] == "A"
        assert p_after["rating"] == "hot"
        assert p_after["how_known"] == f"Cafe {unique_tag}"

        # Customer columns & customer card moves + revisit + undo_customer_move
        cust_cols = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_customer_columns", {}),
            "list_customer_columns",
        )
        assert cust_cols.get("columns")
        assert_no_secret_leak(cust_cols)

        cust_id_param = _pick_param(schemas, "move_customer_card", ("person_id", "entry_id", "id"))
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "move_customer_card",
                {cust_id_param: person_id, "to_column": "first_meeting"},
            ),
            "move_customer_card(first_meeting)",
        )
        revisit_date = (date.today() + timedelta(days=30)).isoformat()
        cm2 = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "move_customer_card",
                {
                    cust_id_param: person_id,
                    "to_column": "not_now",
                    "revisit_at": revisit_date,
                    "revisit_note": f"Follow up {unique_tag}",
                },
            ),
            "move_customer_card(not_now)",
        )
        cc_before = ibo_sess.select(
            "customer_cards",
            columns="entry_id,column_id,revisit_at,revisit_note",
            filters={"entry_id": f"eq.{person_id}"},
        ).data[0]
        assert cc_before["column_id"] == "not_now"
        assert cc_before["revisit_at"] == revisit_date
        assert cc_before["revisit_note"] == f"Follow up {unique_tag}"

        latest_cm_id = _extract_move_id(cm2, ibo_sess, "customer_moves", "entry_id", person_id)
        undo_cm_param = _pick_param(schemas, "undo_customer_move", ("move_id", "id", "person_id", "entry_id"))
        undo_cm_val = person_id if undo_cm_param in ("person_id", "entry_id") else latest_cm_id
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "undo_customer_move",
                {undo_cm_param: undo_cm_val},
            ),
            "undo_customer_move",
        )
        cc_after = ibo_sess.select(
            "customer_cards",
            columns="entry_id,column_id,revisit_at,revisit_note",
            filters={"entry_id": f"eq.{person_id}"},
        ).data[0]
        assert cc_after["column_id"] == "first_meeting"
        assert cc_after["revisit_at"] is None
        assert cc_after["revisit_note"] is None

        # Recruiting board moves + revisit + pre-undo persistence check + undo_pipeline_move
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": person_id, "to_column": "first_meeting"},
            ),
            "move_pipeline_card(first_meeting)",
        )
        pm2 = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "move_pipeline_card",
                {
                    "person_id": person_id,
                    "to_column": "not_now",
                    "revisit_at": revisit_date,
                    "revisit_note": f"Recruit revisit {unique_tag}",
                },
            ),
            "move_pipeline_card(not_now)",
        )
        pc_before = ibo_sess.select(
            "pipeline_cards",
            columns="person_id,column_id,revisit_at,revisit_note",
            filters={"person_id": f"eq.{person_id}"},
        ).data[0]
        assert pc_before["column_id"] == "not_now"
        assert pc_before["revisit_at"] == revisit_date
        assert pc_before["revisit_note"] == f"Recruit revisit {unique_tag}"

        latest_pm_id = _extract_move_id(pm2, ibo_sess, "pipeline_moves", "person_id", person_id)
        undo_pm_param = _pick_param(schemas, "undo_pipeline_move", ("move_id", "id", "person_id"))
        undo_pm_val = person_id if undo_pm_param == "person_id" else latest_pm_id
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "undo_pipeline_move",
                {undo_pm_param: undo_pm_val},
            ),
            "undo_pipeline_move",
        )
        pc_after = ibo_sess.select(
            "pipeline_cards",
            columns="person_id,column_id,revisit_at,revisit_note",
            filters={"person_id": f"eq.{person_id}"},
        ).data[0]
        assert pc_after["column_id"] == "first_meeting"
        assert pc_after["revisit_at"] is None
        assert pc_after["revisit_note"] is None
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=30))
    finally:
        _cleanup_person(ibo_sess, person_id)


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t1_a4_downline_grant_enables_downline_rework_where_privacy_edit(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A4: set_agent_connection_downline_grant(id, 60) enables downline edit/task-delete/archive/restore under edit privacy."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 DownGrant {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    # Confirm default downline_write_until is NULL
    conns = ibo_sess.list_agent_connections()
    mine = next(c for c in conns if c["id"] == handle.connection_id)
    assert mine.get("downline_write_until") is None

    contact_id = f"e2e-dg-{unique_tag}"
    task_id = f"e2e-dgt-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_via_rest(
            apprentice_sess,
            person_id=contact_id,
            name=f"Downline Rework {unique_tag}",
            biz_class="prospect",
        )
        apprentice_sess.move_pipeline_card(contact_id, "first_meeting")
        apprentice_sess.insert(
            "card_tasks",
            {
                "id": task_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": contact_id,
                "entry_id": None,
                "title": f"Downline Task {unique_tag}",
                "done": False,
                "assignee_id": "4",
                "position": 0,
                "created_by": "4",
            },
        )

        # Grant 60-minute downline permission (<= 240 min cap)
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 60)
        updated = next(c for c in ibo_sess.list_agent_connections() if c["id"] == handle.connection_id)
        until_raw = updated.get("downline_write_until")
        assert until_raw is not None
        until_dt = datetime.fromisoformat(str(until_raw))
        now_utc = datetime.now(UTC)
        assert now_utc < until_dt <= now_utc + timedelta(hours=4, minutes=1)

        # Under active grant + open upline_privacy, upline agent can rework, delete task, archive & restore
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_prospect",
                {"id": contact_id, "location": "Decatur, GA"},
            ),
            "update_prospect(downline)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_card_task",
                _id_arg(schemas, "delete_card_task", task_id, ("task_id", "id")),
            ),
            "delete_card_task(downline)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(downline)",
        )
        arch_list = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "list_archived_contacts", {}),
            "list_archived_contacts(downline)",
        )
        assert any(str(r.get("id")) == contact_id for r in _extract_list(arch_list))

        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "restore_contact(downline)",
        )
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=30))
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, contact_id, mover_sessions=(ibo_sess,))


@pytest.mark.tier1
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.visual
@pytest.mark.mobile
@pytest.mark.mode("supabase")
def test_f18_t1_mcp_destructive_hints_audit_old_values_and_settings_live_controls_ui(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """MCP destructiveHint on all tools, sanitized audit old_values, Settings 3-level & 4h UI on desktop/mobile."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    ibo = get_persona("ibo")
    label = f"E2E F18 Controls {unique_tag}"
    handle = agent_client.pair_for_persona(ibo_sess, access="delete", label=label)

    tools_res = agent_client.mcp_list_tools(handle.connection_key)
    assert tools_res.http_status == 200 and tools_res.error is None
    schemas = _tool_schemas(agent_client, handle.connection_key)

    destructive_tools = (
        "archive_contact",
        "delete_contact",
        "delete_card_task",
        "delete_card_note",
        "delete_check_in",
        "delete_learning",
        "delete_sale",
        "delete_event",
        "undo_pipeline_move",
        "undo_customer_move",
    )
    for name in destructive_tools:
        assert_destructive_hint(tools_res, name, expected=True)

    non_destructive_tools = (
        "whoami",
        "list_prospects",
        "list_archived_contacts",
        "restore_contact",
        "add_prospect",
        "add_customer",
        "list_sales",
        "log_sale",
    )
    for name in non_destructive_tools:
        assert_destructive_hint(tools_res, name, expected=False)

    # Execute an archive so audit old_values contains sanitized name
    contact_name = f"Audit OldVal {unique_tag}"
    contact_id: str | None = None
    try:
        added = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "add_prospect", {"name": contact_name}),
            "add_prospect",
        )
        contact_id = _extract_id(added, "prospect", "person")
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact",
        )

        audits = ibo_sess.list_agent_audit(handle.connection_id, limit=20)
        arch_rows = [a for a in audits if a.get("tool") == "archive_contact"]
        assert arch_rows, "Expected archive_contact row in agent_audit"
        old_vals = arch_rows[0].get("old_values")
        assert isinstance(old_vals, dict)
        assert contact_name in str(old_vals)
        assert "key_hash" not in old_vals and "refresh_hash" not in old_vals
        assert_no_secret_leak(audits)

        # Desktop Settings UI: live 3-level selector + genuine 4h downline grant enable/revoke
        desktop = app_session("ibo", viewport="desktop")
        desktop.open_settings()
        conn_list = desktop.page.locator("ul[aria-label='Connected agents']")
        conn_list.first.wait_for(state="visible", timeout=15_000)
        row_item = conn_list.locator("li").filter(has_text=label).first
        row_item.wait_for(state="visible", timeout=15_000)

        row_text = row_item.inner_text()
        assert re.search(r"read,\s*change.*delete|delete", row_text, re.IGNORECASE)

        # Exercise 4h downline grant enable & revoke genuinely through Settings UI (DB + UI verified)
        _enable_downline_grant_in_settings_ui(
            desktop,
            ibo_sess,
            label=label,
            connection_id=handle.connection_id,
        )
        _revoke_downline_grant_in_settings_ui(
            desktop,
            ibo_sess,
            label=label,
            connection_id=handle.connection_id,
        )

        # Live-switch access in UI from delete -> write without re-pairing
        _set_access_in_settings_ui(
            desktop,
            label=label,
            option_pattern=r"^Read\s*(&|and)\s*change$",
            select_value="write",
        )

        # Poll until whoami reflects live access downgrade to write
        deadline = time.monotonic() + 8.0
        current_access = ""
        while time.monotonic() < deadline:
            w = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami")
            current_access = str(w.get("access") or "")
            if current_access == "write":
                break
            desktop.page.wait_for_timeout(200)
        assert current_access == "write", f"Live UI access change did not take effect: {current_access!r}"

        desktop.assert_healthy(check_overflow=True)
        desktop.assert_sensitive(["name"], forbidden_raw_values=[ibo.name, *SEEDED_SECRET_IDS])
        assert_page_brand_neutral(desktop.page)

        # Mobile 375x812 Settings UI check: live controls + downline zone visible + theme/glass sweep
        mobile = app_session("ibo", viewport="mobile")
        mobile.open_settings()
        mobile_row = mobile.page.locator("ul[aria-label='Connected agents'] li").filter(has_text=label).first
        mobile_row.wait_for(state="visible", timeout=15_000)
        mob_access = (
            mobile_row.locator("button:not([aria-expanded])")
            .filter(has_text=_ACCESS_BTN_ANCHORED_RE)
            .or_(mobile_row.get_by_role("radio", name=_ACCESS_BTN_ANCHORED_RE))
            .or_(_access_select_locator(mobile_row))
        )
        mob_access.first.wait_for(state="visible", timeout=10_000)
        mob_downline = (
            mobile_row.get_by_role("switch", name=_DOWNLINE_CTRL_RE)
            .or_(mobile_row.get_by_role("radiogroup", name=_DOWNLINE_CTRL_RE))
            .or_(mobile_row.get_by_role("combobox", name=_DOWNLINE_CTRL_RE))
            .or_(mobile_row.get_by_role("button", name=_GRANT_ENABLE_BTN_RE))
            .or_(_locate_downline_zone(mobile, mobile_row))
        )
        mob_downline.first.wait_for(state="visible", timeout=10_000)
        for theme, glass in (("light", False), ("dark", False), ("dark", True)):
            mobile.set_theme(theme, glass=glass)
            mobile.assert_healthy(check_overflow=True)
        mobile.set_theme("light", glass=False)
        assert_page_brand_neutral(mobile.page)
    finally:
        _cleanup_person(ibo_sess, contact_id)


# ===========================================================================
# TIER 2 — Boundary, Negative, Safety Floor & RLS (9 tests, >= 8 required)
# ===========================================================================


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_a1_read_and_write_connections_refuse_all_delete_and_archive_tools(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A1: read and write connections refuse EVERY destructive/archive tool (403, audited, zero escalation)."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    read_h = agent_client.pair_for_persona(ibo_sess, access="read", label=f"E2E F18 ReadRef {unique_tag}")
    write_h = agent_client.pair_for_persona(ibo_sess, access="write", label=f"E2E F18 WriteRef {unique_tag}")
    schemas = _tool_schemas(agent_client, write_h.connection_key)

    contact_id = f"e2e-rw-{unique_tag}"
    task_id = f"e2e-rwt-{unique_tag}"
    note_id = f"e2e-rwn-{unique_tag}"
    chk_id = f"e2e-rwc-{unique_tag}"
    lrn_id = f"e2e-rwl-{unique_tag}"
    sale_id = f"e2e-rws-{unique_tag}"
    event_id = f"e2e-rwe-{unique_tag}"
    try:
        _create_contact_via_rest(ibo_sess, person_id=contact_id, name=f"GuardTarget {unique_tag}", biz_class="customer")
        ibo_sess.move_pipeline_card(contact_id, "first_meeting")
        ibo_sess.move_customer_card(contact_id, "first_meeting")
        pm_id = str(
            ibo_sess.select(
                "pipeline_moves", columns="id", filters={"person_id": f"eq.{contact_id}"}, order="moved_at.desc", limit=1
            ).data[0]["id"]
        )
        cm_id = str(
            ibo_sess.select(
                "customer_moves", columns="id", filters={"entry_id": f"eq.{contact_id}"}, order="moved_at.desc", limit=1
            ).data[0]["id"]
        )
        ibo_sess.insert(
            "card_tasks",
            {
                "id": task_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": contact_id,
                "title": f"Keep Task {unique_tag}",
                "done": False,
                "assignee_id": "2",
                "position": 0,
                "created_by": "2",
            },
        )
        ibo_sess.insert(
            "card_notes",
            {
                "id": note_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": contact_id,
                "author_id": "2",
                "body": f"Keep Note {unique_tag}",
            },
        )
        ibo_sess.insert(
            "contacts",
            {
                "id": chk_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": contact_id,
                "by_id": "2",
                "date": date.today().isoformat(),
                "note": f"Keep Checkin {unique_tag}",
                "source": "manual",
            },
        )
        ibo_sess.insert(
            "learning",
            {
                "id": lrn_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": "2",
                "kind": "pages",
                "title": f"Keep Book {unique_tag}",
                "amount": 10,
                "date": date.today().isoformat(),
            },
        )
        ibo_sess.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": contact_id,
                "product": f"Keep Prod {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 60,
                "pv": 20,
                "person_id": "2",
            },
        )
        ibo_sess.insert(
            "events",
            {
                "id": event_id,
                "workspace_id": WORKSPACE_ID,
                "name": f"Keep Event {unique_tag}",
                "category_id": "w1-monthly_meeting",
                "date": (date.today() + timedelta(days=8)).isoformat(),
                "format": "both",
                "created_by": "2",
            },
        )

        undo_pm_param = _pick_param(schemas, "undo_pipeline_move", ("move_id", "id", "person_id"))
        undo_cm_param = _pick_param(schemas, "undo_customer_move", ("move_id", "id", "person_id", "entry_id"))
        destructive_calls: list[tuple[str, dict[str, Any]]] = [
            ("archive_contact", _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id"))),
            ("delete_contact", _id_arg(schemas, "delete_contact", contact_id, ("id", "person_id", "contact_id"))),
            ("delete_card_task", _id_arg(schemas, "delete_card_task", task_id, ("task_id", "id"))),
            ("delete_card_note", _id_arg(schemas, "delete_card_note", note_id, ("note_id", "id"))),
            ("delete_check_in", _id_arg(schemas, "delete_check_in", chk_id, ("check_in_id", "id"))),
            ("delete_learning", _id_arg(schemas, "delete_learning", lrn_id, ("entry_id", "learning_id", "id"))),
            ("delete_sale", _id_arg(schemas, "delete_sale", sale_id, ("sale_id", "id"))),
            ("delete_event", _id_arg(schemas, "delete_event", event_id, ("event_id", "id"))),
            ("undo_pipeline_move", {undo_pm_param: contact_id if undo_pm_param == "person_id" else pm_id}),
            ("undo_customer_move", {undo_cm_param: contact_id if undo_cm_param in ("person_id", "entry_id") else cm_id}),
        ]

        for handle in (read_h, write_h):
            for tool_name, args in destructive_calls:
                resp = agent_client.call_tool_http(handle.connection_key, tool_name, args)
                _http_refused(resp, f"{tool_name}({handle.access})", statuses=(403,))
                assert_no_secret_leak(resp)
            # Also verify MCP refusal envelope
            mcp_res = agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            )
            _mcp_refused(mcp_res, f"archive_contact({handle.access})")
            audits = ibo_sess.list_agent_audit(handle.connection_id, limit=30)
            assert len(audits) >= len(destructive_calls)
            assert_no_secret_leak(audits)

        # Every record must still exist untouched
        assert ibo_sess.select("people", columns="id,archived_at", filters={"id": f"eq.{contact_id}"}).data[0]["archived_at"] is None
        assert len(ibo_sess.select("card_tasks", columns="id", filters={"id": f"eq.{task_id}"}).data) == 1
        assert len(ibo_sess.select("card_notes", columns="id", filters={"id": f"eq.{note_id}"}).data) == 1
        assert len(ibo_sess.select("contacts", columns="id", filters={"id": f"eq.{chk_id}"}).data) == 1
        assert len(ibo_sess.select("learning", columns="id", filters={"id": f"eq.{lrn_id}"}).data) == 1
        assert len(ibo_sess.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data) == 1
        assert len(ibo_sess.select("events", columns="id", filters={"id": f"eq.{event_id}"}).data) == 1
    finally:
        _cleanup_row(ibo_sess, "learning", lrn_id)
        _cleanup_row(ibo_sess, "events", event_id)
        _cleanup_person(ibo_sess, contact_id)


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_safety_floor_refuses_registered_team_members_and_db_check_constraint(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Safety Floor (Team): delete agent + active grant refuses archiving apprentice/ibo + DB 23514 constraint."""
    _require_agent_ready(agent_client)
    leader_sess = supabase_client.as_persona("leader")
    handle = agent_client.pair_for_persona(
        leader_sess,
        access="delete",
        label=f"E2E F18 TeamFloor {unique_tag}",
    )
    leader_sess.set_agent_connection_downline_grant(handle.connection_id, 60)
    schemas = _tool_schemas(agent_client, handle.connection_key)

    protected_team_ids = ("4", "700", "2", "6")
    for target_id in protected_team_ids:
        for tool_name in ("archive_contact", "delete_contact"):
            args = _id_arg(schemas, tool_name, target_id, ("id", "person_id", "contact_id"))
            resp = agent_client.call_tool_http(handle.connection_key, tool_name, args)
            _http_refused(resp, f"{tool_name}({target_id})", statuses=(403, 422))
            assert_no_secret_leak(resp)

        row = leader_sess.select(
            "people", columns="id,biz_class,archived_at", filters={"id": f"eq.{target_id}"}
        ).data[0]
        assert row["biz_class"] in ("apprentice", "ibo")
        assert row["archived_at"] is None

    # Direct DB check constraint people_archived_contact_only (23514) forbids archiving team members
    for target_id in ("4", "2"):
        db_resp = leader_sess.archive_contact(target_id, raise_for_status=False)
        assert not db_resp.ok
        assert db_resp.error_code == "23514" or db_resp.status in (400, 403, 409)

    audits = leader_sess.list_agent_audit(handle.connection_id, limit=30)
    assert len(audits) >= len(protected_team_ids) * 2
    assert_no_secret_leak(audits)


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_safety_floor_refuses_self_and_prospect_with_members_login(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Safety Floor (Self & Login): refuses self ('1'/'2') and candidate ('20' prospect WITH members login)."""
    _require_agent_ready(agent_client)
    leader_sess = supabase_client.as_persona("leader")
    ibo_sess = supabase_client.as_persona("ibo")

    leader_h = agent_client.pair_for_persona(
        leader_sess,
        access="delete",
        label=f"E2E F18 SelfFloorL {unique_tag}",
    )
    leader_sess.set_agent_connection_downline_grant(leader_h.connection_id, 60)
    ibo_h = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 SelfFloorI {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, leader_h.connection_key)

    # Leader agent cannot archive self ("1") or candidate ("20" Beau Foster, prospect with members login)
    for target_id in ("1", "20"):
        for tool_name in ("archive_contact", "delete_contact"):
            args = _id_arg(schemas, tool_name, target_id, ("id", "person_id", "contact_id"))
            resp = agent_client.call_tool_http(leader_h.connection_key, tool_name, args)
            _http_refused(resp, f"leader {tool_name}({target_id})", statuses=(403, 422))
            assert_no_secret_leak(resp)

        row = leader_sess.select(
            "people", columns="id,archived_at", filters={"id": f"eq.{target_id}"}
        ).data[0]
        assert row["archived_at"] is None

    # IBO agent cannot archive self ("2")
    for tool_name in ("archive_contact", "delete_contact"):
        args = _id_arg(schemas, tool_name, "2", ("id", "person_id", "contact_id"))
        resp = agent_client.call_tool_http(ibo_h.connection_key, tool_name, args)
        _http_refused(resp, f"ibo {tool_name}(self)", statuses=(403, 422))
        assert_no_secret_leak(resp)

    # Direct DB self-archive guard returns 42501
    self_db_l = leader_sess.archive_contact("1", raise_for_status=False)
    assert not self_db_l.ok
    assert self_db_l.error_code in ("42501", "23514") or self_db_l.status in (400, 403)
    self_db_i = ibo_sess.archive_contact("2", raise_for_status=False)
    assert not self_db_i.ok
    assert self_db_i.error_code in ("42501", "23514") or self_db_i.status in (400, 403)

    assert_no_secret_leak(leader_sess.list_agent_audit(leader_h.connection_id, limit=20))
    assert_no_secret_leak(ibo_sess.list_agent_audit(ibo_h.connection_id, limit=20))


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_a4_downline_grant_default_off_blocks_downline_mutations_allows_own(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A4 Default OFF: downline_write_until IS NULL blocks downline writes/deletes while own deletes work."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 DefaultOff {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cid_down = f"e2e-do-dn-{unique_tag}"
    tid_down = f"e2e-do-tk-{unique_tag}"
    sid_down = f"e2e-do-sl-{unique_tag}"
    chk_down = f"e2e-do-ck-{unique_tag}"
    cid_own = f"e2e-do-ow-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_via_rest(
            apprentice_sess, person_id=cid_down, name=f"Downline Safe {unique_tag}", biz_class="customer"
        )
        apprentice_sess.move_pipeline_card(cid_down, "contact")
        apprentice_sess.move_customer_card(cid_down, "contact")
        apprentice_sess.insert(
            "card_tasks",
            {
                "id": tid_down,
                "workspace_id": WORKSPACE_ID,
                "person_id": cid_down,
                "title": f"Protected Task {unique_tag}",
                "done": False,
                "assignee_id": "4",
                "position": 0,
                "created_by": "4",
            },
        )
        apprentice_sess.insert(
            "sales",
            {
                "id": sid_down,
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid_down,
                "product": f"Protected Sale {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 90,
                "pv": 30,
                "person_id": "4",
            },
        )
        apprentice_sess.insert(
            "contacts",
            {
                "id": chk_down,
                "workspace_id": WORKSPACE_ID,
                "person_id": cid_down,
                "by_id": "4",
                "date": date.today().isoformat(),
                "note": f"Protected Checkin {unique_tag}",
                "source": "manual",
            },
        )

        _create_contact_via_rest(ibo_sess, person_id=cid_own, name=f"Own Contact {unique_tag}")

        # Reading downline contact still works under open privacy
        got_dn = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "get_person", {"id": cid_down}),
            "get_person(downline)",
        )
        assert got_dn["id"] == cid_down

        # All downline mutations/archives/deletes MUST be refused when downline_write_until is NULL
        cust_id_param = _pick_param(schemas, "move_customer_card", ("person_id", "entry_id", "id"))
        downline_calls: list[tuple[str, dict[str, Any]]] = [
            ("archive_contact", _id_arg(schemas, "archive_contact", cid_down, ("id", "person_id", "contact_id"))),
            ("delete_contact", _id_arg(schemas, "delete_contact", cid_down, ("id", "person_id", "contact_id"))),
            ("update_prospect", {"id": cid_down, "location": "Blocked"}),
            ("update_customer", {"id": cid_down, "location": "Blocked"}),
            ("move_pipeline_card", {"person_id": cid_down, "to_column": "first_meeting"}),
            ("move_customer_card", {cust_id_param: cid_down, "to_column": "first_meeting"}),
            ("delete_card_task", _id_arg(schemas, "delete_card_task", tid_down, ("task_id", "id"))),
            ("delete_sale", _id_arg(schemas, "delete_sale", sid_down, ("sale_id", "id"))),
            ("delete_check_in", _id_arg(schemas, "delete_check_in", chk_down, ("check_in_id", "id"))),
        ]
        for tool_name, args in downline_calls:
            resp = agent_client.call_tool_http(handle.connection_key, tool_name, args)
            _http_refused(resp, f"default-off {tool_name}", statuses=(403, 422))
            assert_no_secret_leak(resp)

        # Verify all apprentice records stayed untouched
        assert apprentice_sess.select("people", columns="id,archived_at", filters={"id": f"eq.{cid_down}"}).data[0]["archived_at"] is None
        assert len(apprentice_sess.select("card_tasks", columns="id", filters={"id": f"eq.{tid_down}"}).data) == 1
        assert len(apprentice_sess.select("sales", columns="id", filters={"id": f"eq.{sid_down}"}).data) == 1
        assert len(apprentice_sess.select("contacts", columns="id", filters={"id": f"eq.{chk_down}"}).data) == 1

        # Meanwhile own-record archive & restore succeed without any downline grant
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid_own, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(own)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", cid_own, ("id", "person_id", "contact_id")),
            ),
            "restore_contact(own)",
        )
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=30))
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid_down, mover_sessions=(ibo_sess,))
        _cleanup_person(ibo_sess, cid_own)


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_a4_cap_boundary_invalid_access_non_owner_revoked_and_candidate_guards(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A4/A1 boundaries: 1 & 240 accepted, 241/1440/-1 -> 22023 preserving prior grant, owner/revoked/candidate guards."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")
    candidate_sess = supabase_client.as_persona("candidate")

    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 CapBound {unique_tag}",
    )

    # Lower & upper valid bounds: 1 and 240 minutes
    ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 1)
    ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 240)
    saved_until = next(
        c["downline_write_until"]
        for c in ibo_sess.list_agent_connections()
        if c["id"] == handle.connection_id
    )
    assert saved_until is not None

    # Invalid bounds: 241, 1440, -1 MUST fail with 22023 and preserve saved_until
    for bad_minutes in (241, 1440, -1):
        bad_resp = ibo_sess.set_agent_connection_downline_grant(
            handle.connection_id,
            bad_minutes,
            raise_for_status=False,
        )
        assert not bad_resp.ok
        assert bad_resp.error_code == "22023"

    after_bad_until = next(
        c["downline_write_until"]
        for c in ibo_sess.list_agent_connections()
        if c["id"] == handle.connection_id
    )
    assert after_bad_until == saved_until

    # Invalid access values rejected with 22023
    bad_acc = ibo_sess.set_agent_connection_access(handle.connection_id, "superadmin", raise_for_status=False)
    assert not bad_acc.ok and bad_acc.error_code == "22023"
    bad_pair = ibo_sess.create_agent_pairing("superadmin", raise_for_status=False)
    assert not bad_pair.ok and bad_pair.error_code == "22023"

    # Non-owner leader ("1") cannot modify ibo ("2")'s connection
    non_owner_acc = leader_sess.set_agent_connection_access(handle.connection_id, "read", raise_for_status=False)
    assert not non_owner_acc.ok
    assert non_owner_acc.status == 404 or non_owner_acc.error_code in ("PT404", "42501")

    non_owner_grant = leader_sess.set_agent_connection_downline_grant(
        handle.connection_id, 30, raise_for_status=False
    )
    assert not non_owner_grant.ok
    assert non_owner_grant.status == 404 or non_owner_grant.error_code in ("PT404", "42501")

    # Candidate refused on delete pairing (42501)
    cand_resp = candidate_sess.create_agent_pairing("delete", raise_for_status=False)
    assert not cand_resp.ok
    assert cand_resp.error_code == "42501" or cand_resp.status in (401, 403)

    # Revoked connection refuses both live-access and downline-grant RPCs
    ibo_sess.revoke_agent_connection(handle.connection_id)
    rev_acc = ibo_sess.set_agent_connection_access(handle.connection_id, "write", raise_for_status=False)
    assert not rev_acc.ok and (rev_acc.status == 404 or rev_acc.error_code == "PT404")
    rev_grant = ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 30, raise_for_status=False)
    assert not rev_grant.ok and (rev_grant.status == 404 or rev_grant.error_code == "PT404")


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_a4_immediate_revoke_cutoff_zero_and_none(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A4 Immediate Cutoff: set_agent_connection_downline_grant(id, 0) & None block on VERY NEXT MCP call."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 Cutoff {unique_tag}",
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    contact_id = f"e2e-cut-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_via_rest(
            apprentice_sess, person_id=contact_id, name=f"Cutoff Target {unique_tag}", biz_class="prospect"
        )

        # Grant 30m -> succeeds -> clear with 0 -> VERY NEXT MCP call refused
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 30)
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key, "update_prospect", {"id": contact_id, "location": "Grant Active 1"}
            ),
            "update_prospect(grant 30m)",
        )
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 0)
        row_zero = next(c for c in ibo_sess.list_agent_connections() if c["id"] == handle.connection_id)
        assert row_zero["downline_write_until"] is None
        _mcp_refused(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(after 0)",
        )
        _mcp_refused(
            agent_client.mcp_call_tool(
                handle.connection_key, "update_prospect", {"id": contact_id, "location": "Blocked After 0"}
            ),
            "update_prospect(after 0)",
        )

        # Grant 15m -> succeeds -> clear with None -> VERY NEXT MCP call refused
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 15)
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key, "update_prospect", {"id": contact_id, "location": "Grant Active 2"}
            ),
            "update_prospect(grant 15m)",
        )
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, None)
        row_none = next(c for c in ibo_sess.list_agent_connections() if c["id"] == handle.connection_id)
        assert row_none["downline_write_until"] is None
        _mcp_refused(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", contact_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(after None)",
        )
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, contact_id, mover_sessions=(ibo_sess,))


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_a4_active_downline_grant_never_overrides_upline_privacy(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A4 vs upline_privacy: active 240m grant NEVER overrides view/private/totals_only settings."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 PrivWall {unique_tag}",
    )
    ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 240)
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cid = f"e2e-pw-{unique_tag}"
    tid = f"e2e-pwt-{unique_tag}"
    sid = f"e2e-pws-{unique_tag}"
    try:
        _create_contact_via_rest(
            apprentice_sess, person_id=cid, name=f"Privacy Wall {unique_tag}", biz_class="customer"
        )
        apprentice_sess.move_pipeline_card(cid, "first_meeting")
        apprentice_sess.move_customer_card(cid, "first_meeting")
        apprentice_sess.insert(
            "card_tasks",
            {
                "id": tid,
                "workspace_id": WORKSPACE_ID,
                "person_id": cid,
                "title": f"Wall Task {unique_tag}",
                "done": False,
                "assignee_id": "4",
                "position": 0,
                "created_by": "4",
            },
        )
        apprentice_sess.insert(
            "sales",
            {
                "id": sid,
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Wall Sale {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 100,
                "pv": 35,
                "person_id": "4",
            },
        )

        # Case 1: view + totals_only
        apprentice_sess.set_upline_privacy(
            contacts_access="view",
            sales_access="totals_only",
            recruiting_access="view",
        )
        cust_id_param = _pick_param(schemas, "move_customer_card", ("person_id", "entry_id", "id"))
        sale_cust_param = _pick_param(schemas, "log_sale", ("customer_id", "person_id"))
        for tool_name, args in (
            ("archive_contact", _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id"))),
            ("update_customer", {"id": cid, "location": "Blocked"}),
            ("update_prospect", {"id": cid, "location": "Blocked"}),
            ("move_customer_card", {cust_id_param: cid, "to_column": "first_sale"}),
            ("move_pipeline_card", {"person_id": cid, "to_column": "first_plan"}),
            ("delete_card_task", _id_arg(schemas, "delete_card_task", tid, ("task_id", "id"))),
            ("log_sale", {sale_cust_param: cid, "product": "Blocked", "amount": 50, "pv": 10, "date": date.today().isoformat()}),
            ("delete_sale", _id_arg(schemas, "delete_sale", sid, ("sale_id", "id"))),
        ):
            resp = agent_client.call_tool_http(handle.connection_key, tool_name, args)
            _http_refused(resp, f"view+totals_only {tool_name}", statuses=(403, 422))

        sales_view = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "list_sales", {}), "list_sales")
        assert not any(str(s.get("id")) == sid for s in _extract_list(sales_view, "sales"))

        # Case 2: private + totals_only
        apprentice_sess.set_upline_privacy(
            contacts_access="private",
            sales_access="totals_only",
            recruiting_access="private",
        )
        _http_refused(
            agent_client.call_tool_http(handle.connection_key, "get_person", {"id": cid}),
            "get_person(private)",
            statuses=(403, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(private)",
            statuses=(403, 422),
        )
        assert apprentice_sess.select("people", columns="id,archived_at", filters={"id": f"eq.{cid}"}).data[0]["archived_at"] is None
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_a2_a3_author_only_notes_manual_checkins_own_learning_event_rls_and_undo_boundaries(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """A2/A3 RLS boundaries: author-only notes, manual-only check-ins, own learning, event RLS, undo guards."""
    _require_agent_ready(agent_client)
    leader_sess = supabase_client.as_persona("leader")
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")

    ibo_h = agent_client.pair_for_persona(ibo_sess, access="delete", label=f"E2E F18 RLS-I {unique_tag}")
    ibo_sess.set_agent_connection_downline_grant(ibo_h.connection_id, 60)
    appr_h = agent_client.pair_for_persona(apprentice_sess, access="delete", label=f"E2E F18 RLS-A {unique_tag}")
    schemas = _tool_schemas(agent_client, ibo_h.connection_key)

    cid_down = f"e2e-bd-dn-{unique_tag}"
    note_down = f"e2e-bd-nd-{unique_tag}"
    cid_own = f"e2e-bd-ow-{unique_tag}"
    cid_reg = f"e2e-bd-rg-{unique_tag}"
    chk_evt = f"e2e-bd-ce-{unique_tag}"
    chk_msg = f"e2e-bd-cm-{unique_tag}"
    chk_man = f"e2e-bd-cn-{unique_tag}"
    lrn_down = f"e2e-bd-ld-{unique_tag}"
    ev_leader = f"e2e-bd-ev-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        # 1) Author-only delete_card_note (upline refused on downline's authored note even with active grant)
        _create_contact_via_rest(apprentice_sess, person_id=cid_down, name=f"NoteDown {unique_tag}", biz_class="prospect")
        apprentice_sess.move_pipeline_card(cid_down, "first_meeting")
        m_down_id = str(
            apprentice_sess.select(
                "pipeline_moves", columns="id", filters={"person_id": f"eq.{cid_down}"}, order="moved_at.desc", limit=1
            ).data[0]["id"]
        )
        apprentice_sess.insert(
            "card_notes",
            {
                "id": note_down,
                "workspace_id": WORKSPACE_ID,
                "person_id": cid_down,
                "author_id": "4",
                "body": f"Jamal authored {unique_tag}",
            },
        )
        own_note_res = _mcp_ok(
            agent_client.mcp_call_tool(
                ibo_h.connection_key,
                "add_card_note",
                {"person_id": cid_down, "board": "recruiting", "body": f"Anita authored {unique_tag}"},
            ),
            "add_card_note(own)",
        )
        own_note_id = _extract_id(own_note_res, "note")

        _http_refused(
            agent_client.call_tool_http(
                ibo_h.connection_key,
                "delete_card_note",
                _id_arg(schemas, "delete_card_note", note_down, ("note_id", "id")),
            ),
            "delete_card_note(foreign author)",
            statuses=(403, 422),
        )
        assert len(apprentice_sess.select("card_notes", columns="id", filters={"id": f"eq.{note_down}"}).data) == 1
        _mcp_ok(
            agent_client.mcp_call_tool(
                ibo_h.connection_key,
                "delete_card_note",
                _id_arg(schemas, "delete_card_note", own_note_id, ("note_id", "id")),
            ),
            "delete_card_note(own author)",
        )

        # 2) Manual-only delete_check_in (refuses 'event' & 'message', allows 'manual')
        _create_contact_via_rest(ibo_sess, person_id=cid_own, name=f"BoundaryOwn {unique_tag}", biz_class="customer")
        ibo_sess.insert(
            "contacts",
            [
                {
                    "id": chk_evt,
                    "workspace_id": WORKSPACE_ID,
                    "person_id": cid_own,
                    "by_id": "2",
                    "date": date.today().isoformat(),
                    "note": "Event checkin",
                    "source": "event",
                },
                {
                    "id": chk_msg,
                    "workspace_id": WORKSPACE_ID,
                    "person_id": cid_own,
                    "by_id": "2",
                    "date": date.today().isoformat(),
                    "note": "Message checkin",
                    "source": "message",
                },
                {
                    "id": chk_man,
                    "workspace_id": WORKSPACE_ID,
                    "person_id": cid_own,
                    "by_id": "2",
                    "date": date.today().isoformat(),
                    "note": "Manual checkin",
                    "source": "manual",
                },
            ],
        )
        for non_manual in (chk_evt, chk_msg):
            _http_refused(
                agent_client.call_tool_http(
                    ibo_h.connection_key,
                    "delete_check_in",
                    _id_arg(schemas, "delete_check_in", non_manual, ("check_in_id", "id")),
                ),
                f"delete_check_in({non_manual})",
                statuses=(403, 422),
            )
            assert len(ibo_sess.select("contacts", columns="id", filters={"id": f"eq.{non_manual}"}).data) == 1
        _mcp_ok(
            agent_client.mcp_call_tool(
                ibo_h.connection_key,
                "delete_check_in",
                _id_arg(schemas, "delete_check_in", chk_man, ("check_in_id", "id")),
            ),
            "delete_check_in(manual)",
        )

        # 3) Own-only delete_learning
        apprentice_sess.insert(
            "learning",
            {
                "id": lrn_down,
                "workspace_id": WORKSPACE_ID,
                "person_id": "4",
                "kind": "pages",
                "title": f"Jamal Book {unique_tag}",
                "amount": 15,
                "date": date.today().isoformat(),
            },
        )
        _http_refused(
            agent_client.call_tool_http(
                ibo_h.connection_key,
                "delete_learning",
                _id_arg(schemas, "delete_learning", lrn_down, ("entry_id", "learning_id", "id")),
            ),
            "delete_learning(downline)",
            statuses=(403, 422),
        )
        assert len(apprentice_sess.select("learning", columns="id", filters={"id": f"eq.{lrn_down}"}).data) == 1

        # 4) Event RLS: regular member apprentice refused on leader's event
        leader_sess.insert(
            "events",
            {
                "id": ev_leader,
                "workspace_id": WORKSPACE_ID,
                "name": f"Leader Event {unique_tag}",
                "category_id": "w1-monthly_meeting",
                "date": (date.today() + timedelta(days=12)).isoformat(),
                "location": "Dallas, TX",
                "format": "both",
                "created_by": "1",
            },
        )
        _http_refused(
            agent_client.call_tool_http(
                appr_h.connection_key,
                "update_event",
                {_pick_param(schemas, "update_event", ("event_id", "id")): ev_leader, "location": "Hijack"},
            ),
            "update_event(non-moderator)",
            statuses=(403, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                appr_h.connection_key,
                "delete_event",
                _id_arg(schemas, "delete_event", ev_leader, ("event_id", "id")),
            ),
            "delete_event(non-moderator)",
            statuses=(403, 422),
        )
        assert len(leader_sess.select("events", columns="id", filters={"id": f"eq.{ev_leader}"}).data) == 1

        # 5) Undo boundaries: non-latest, foreign actor, >1h old move, AND no demoting registered member
        undo_pm_param = _pick_param(schemas, "undo_pipeline_move", ("move_id", "id", "person_id"))
        undo_cm_param = _pick_param(schemas, "undo_customer_move", ("move_id", "id", "person_id", "entry_id"))

        # 5a) Non-latest move (recruiting & customer) — unconditional assertions on BOTH schema branches
        ibo_sess.move_pipeline_card(cid_own, "first_meeting")
        m1_rows = ibo_sess.select(
            "pipeline_moves", columns="id", filters={"person_id": f"eq.{cid_own}"}, order="moved_at.desc", limit=1
        ).data
        assert m1_rows, f"Expected first pipeline_moves row for {cid_own}"
        m1_id = str(m1_rows[0]["id"])
        ibo_sess.move_pipeline_card(cid_own, "first_plan")
        if undo_pm_param != "person_id":
            _http_refused(
                agent_client.call_tool_http(ibo_h.connection_key, "undo_pipeline_move", {undo_pm_param: m1_id}),
                "undo_pipeline_move(non-latest)",
                statuses=(403, 422),
            )
            assert (
                ibo_sess.select("pipeline_cards", columns="column_id", filters={"person_id": f"eq.{cid_own}"}).data[0][
                    "column_id"
                ]
                == "first_plan"
            )
        else:
            # Tool targets latest move by person_id: assert RLS blocks non-latest m1_id delete
            # AND undo_pipeline_move only rolls back the latest move (first_plan -> first_meeting), preserving m1_id.
            ibo_sess.delete("pipeline_moves", filters={"id": f"eq.{m1_id}"}, raise_for_status=False)
            assert len(ibo_sess.select("pipeline_moves", columns="id", filters={"id": f"eq.{m1_id}"}).data) == 1
            _mcp_ok(
                agent_client.mcp_call_tool(ibo_h.connection_key, "undo_pipeline_move", {"person_id": cid_own}),
                "undo_pipeline_move(latest-only)",
            )
            assert (
                ibo_sess.select("pipeline_cards", columns="column_id", filters={"person_id": f"eq.{cid_own}"}).data[0][
                    "column_id"
                ]
                == "first_meeting"
            )
            assert len(ibo_sess.select("pipeline_moves", columns="id", filters={"id": f"eq.{m1_id}"}).data) == 1

        ibo_sess.move_customer_card(cid_own, "first_meeting")
        cm1_rows = ibo_sess.select(
            "customer_moves", columns="id", filters={"entry_id": f"eq.{cid_own}"}, order="moved_at.desc", limit=1
        ).data
        assert cm1_rows, f"Expected first customer_moves row for {cid_own}"
        cm1_id = str(cm1_rows[0]["id"])
        ibo_sess.move_customer_card(cid_own, "first_sale")
        if undo_cm_param not in ("person_id", "entry_id"):
            _http_refused(
                agent_client.call_tool_http(ibo_h.connection_key, "undo_customer_move", {undo_cm_param: cm1_id}),
                "undo_customer_move(non-latest)",
                statuses=(403, 422),
            )
            assert (
                ibo_sess.select("customer_cards", columns="column_id", filters={"entry_id": f"eq.{cid_own}"}).data[0][
                    "column_id"
                ]
                == "first_sale"
            )
        else:
            ibo_sess.delete("customer_moves", filters={"id": f"eq.{cm1_id}"}, raise_for_status=False)
            assert len(ibo_sess.select("customer_moves", columns="id", filters={"id": f"eq.{cm1_id}"}).data) == 1
            _mcp_ok(
                agent_client.mcp_call_tool(ibo_h.connection_key, "undo_customer_move", {undo_cm_param: cid_own}),
                "undo_customer_move(latest-only)",
            )
            assert (
                ibo_sess.select("customer_cards", columns="column_id", filters={"entry_id": f"eq.{cid_own}"}).data[0][
                    "column_id"
                ]
                == "first_meeting"
            )
            assert len(ibo_sess.select("customer_moves", columns="id", filters={"id": f"eq.{cm1_id}"}).data) == 1

        # 5b) Foreign actor move (moved_by='4', attempted by '2' even with grant)
        _http_refused(
            agent_client.call_tool_http(
                ibo_h.connection_key,
                "undo_pipeline_move",
                {undo_pm_param: cid_down if undo_pm_param == "person_id" else m_down_id},
            ),
            "undo_pipeline_move(foreign actor)",
            statuses=(403, 422),
        )

        # 5c) > 1 hour old move: seeded prospect '5' (pm8, moved_by='2', latest move, >9 days old)
        cutoff_iso = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        old_moves = ibo_sess.select(
            "pipeline_moves",
            columns="id,person_id,moved_by,moved_at",
            filters={"person_id": "eq.5", "moved_by": "eq.2", "moved_at": f"lt.{cutoff_iso}"},
            order="moved_at.desc",
            limit=1,
        ).data
        assert old_moves, "Expected seeded >2h old pipeline_moves row for prospect '5' moved_by='2' (pm8)."
        old_move_id = str(old_moves[0]["id"])
        old_val = "5" if undo_pm_param == "person_id" else old_move_id
        _http_refused(
            agent_client.call_tool_http(ibo_h.connection_key, "undo_pipeline_move", {undo_pm_param: old_val}),
            "undo_pipeline_move(>1h old)",
            statuses=(403, 422),
        )
        assert len(ibo_sess.select("pipeline_moves", columns="id", filters={"id": f"eq.{old_move_id}"}).data) == 1

        # 5d) Refuses demoting registered team member via agent undo
        _create_contact_via_rest(ibo_sess, person_id=cid_reg, name=f"RegNoUndo {unique_tag}", biz_class="prospect")
        ibo_sess.move_pipeline_card(cid_reg, "registered")
        reg_move_id = str(
            ibo_sess.select(
                "pipeline_moves", columns="id", filters={"person_id": f"eq.{cid_reg}"}, order="moved_at.desc", limit=1
            ).data[0]["id"]
        )
        _http_refused(
            agent_client.call_tool_http(
                ibo_h.connection_key,
                "undo_pipeline_move",
                {undo_pm_param: cid_reg if undo_pm_param == "person_id" else reg_move_id},
            ),
            "undo_pipeline_move(registered team member)",
            statuses=(403, 422),
        )
        reg_row = ibo_sess.select("people", columns="id,biz_class", filters={"id": f"eq.{cid_reg}"}).data[0]
        assert reg_row["biz_class"] == "apprentice"
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_row(apprentice_sess, "learning", lrn_down)
        _cleanup_row(leader_sess, "events", ev_leader)
        _cleanup_person(apprentice_sess, cid_down, mover_sessions=(ibo_sess, leader_sess))
        _cleanup_person(ibo_sess, cid_own, mover_sessions=(leader_sess,))
        _cleanup_person(ibo_sess, cid_reg, mover_sessions=(leader_sess,))


@pytest.mark.tier2
@pytest.mark.feature("F18")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t2_crossline_uniform_refusal_and_sanitized_audit_zero_secret_leak(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Crossline delete/archive uniformly refused; audit own-only with sanitized old_values & zero secrets."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")
    handle = agent_client.pair_for_persona(
        ibo_sess,
        access="delete",
        label=f"E2E F18 CrossAudit {unique_tag}",
    )
    ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 60)
    schemas = _tool_schemas(agent_client, handle.connection_key)

    # Crossline targets and nonexistent ID return uniform refusal with zero existence disclosure
    crossline_ids = ("c1", "c7", "le-6-1", "3", "nonexistent-e2e-999")
    arch_msgs: set[str] = set()
    for target_id in crossline_ids:
        resp = agent_client.call_tool_http(
            handle.connection_key,
            "archive_contact",
            _id_arg(schemas, "archive_contact", target_id, ("id", "person_id", "contact_id")),
        )
        msg = _http_refused(resp, f"archive_contact({target_id})", statuses=(403, 422))
        assert_no_secret_leak(resp)
        arch_msgs.add(msg)
    assert len(arch_msgs) == 1, f"Crossline/nonexistent archive_contact disclosed existence: {arch_msgs!r}"

    # Verify crossline c1 untouched by leader
    assert leader_sess.select("people", columns="id,archived_at", filters={"id": "eq.c1"}).data[0]["archived_at"] is None

    # Execute own destructive ops and audit sanitization checks
    cid = f"e2e-sa-{unique_tag}"
    contact_name = f"Sanitized Audit {unique_tag}"
    try:
        _create_contact_via_rest(ibo_sess, person_id=cid, name=contact_name, biz_class="customer")
        sale_res = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "log_sale",
                {
                    _pick_param(schemas, "log_sale", ("customer_id", "person_id")): cid,
                    "product": f"Audit Prod {unique_tag}",
                    "amount": 80,
                    "pv": 25,
                    "date": date.today().isoformat(),
                },
            ),
            "log_sale",
        )
        sale_id = _extract_id(sale_res, "sale")
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_sale",
                _id_arg(schemas, "delete_sale", sale_id, ("sale_id", "id")),
            ),
            "delete_sale",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "restore_contact",
        )

        # Own audit rows present, sanitized (no key_hash/refresh_hash/IBO#/LTD#), preserve name
        ibo_audits = ibo_sess.list_agent_audit(handle.connection_id, limit=50)
        assert ibo_audits
        assert_no_secret_leak(ibo_audits)
        for row in ibo_audits:
            text_blob = str(row)
            assert "key_hash" not in text_blob
            assert "refresh_hash" not in text_blob

        arch_audit = [r for r in ibo_audits if r.get("tool") == "archive_contact" and r.get("old_values")]
        assert arch_audit, "Expected sanitized old_values on archive_contact audit row"
        assert contact_name in str(arch_audit[0]["old_values"])

        # Leader cannot read ibo's audit rows
        assert leader_sess.list_agent_audit(handle.connection_id, limit=20) == []
    finally:
        _cleanup_person(ibo_sess, cid, mover_sessions=(leader_sess,))
