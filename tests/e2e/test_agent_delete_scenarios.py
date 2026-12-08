"""Opaque-box Tier 3 & Tier 4 Scenarios for Feature F18 (Confirmed A1-A5 & Archive).

6 Tier 3 pairwise cross-feature scenarios + 3 Tier 4 end-to-end user journeys = 9 tests:
- Agent reversible Contact Archive (A5) x Unified People/Pipelines UI x Growth Path PV
- Settings UI 3-level live access upgrade/downgrade (A1) x MCP immediate enforcement
- Time-boxed 4h downline grant (A4) x Settings UplinePrivacyCard live toggles & totals_only PV
- Agent delete_card_task (A2) x task_assigned inbox notification cleanup
- OAuth 2.1 crm:delete live downgrade + token refresh retaining downgraded access
- Full multi-step solo cleanup, upline coaching 4h window + safety floor, and mobile OAuth journeys.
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
from typing import Any, Literal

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
    info = agent_client.probe()
    if not info.get("reachable") or not info.get("configured"):
        pytest.fail(
            f"Agent Connector prerequisite not ready at {agent_client.base_url}: {info.get('detail')}. "
            "Start local Agent Edge Function with AGENT_DB_URL before running F18 scenario tests."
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
    assert res.is_tool_error is False, f"MCP {tool_name} tool error: {res.text!r}"
    return res.parsed_json if res.parsed_json is not None else res.text


def _http_refused(
    resp: AgentResponse,
    tool_name: str,
    *,
    statuses: tuple[int, ...] = (400, 403, 422),
) -> str:
    assert resp.status in statuses, (
        f"HTTP {tool_name} expected {statuses}, got {resp.status}: {resp.raw_text}"
    )
    if isinstance(resp.body, dict):
        return str(resp.body.get("error") or resp.body.get("message") or resp.raw_text)
    return resp.raw_text


def _tool_schemas(agent_client: AgentClient, key: str) -> dict[str, dict[str, Any]]:
    tools_res = agent_client.mcp_list_tools(key)
    assert tools_res.http_status == 200 and tools_res.error is None
    tools = (tools_res.result or {}).get("tools") or []
    return {str(t["name"]): dict(t) for t in tools if isinstance(t, dict) and t.get("name")}


def _pick_param(
    schemas: dict[str, dict[str, Any]],
    tool_name: str,
    candidates: tuple[str, ...],
) -> str:
    tool = schemas.get(tool_name)
    if not tool:
        pytest.fail(f"Required F18 tool {tool_name!r} missing from MCP tools/list.")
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
    raise AssertionError(f"Unable to extract entity id from payload: {payload!r}")


def _extract_list(payload: Any, *list_keys: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in (*list_keys, "contacts", "archived", "items", "sales", "events"):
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
    if row_id:
        session.delete(table, filters={"id": f"eq.{row_id}"}, raise_for_status=False)


def _create_contact_rest(
    session: SupabaseSession,
    *,
    person_id: str,
    name: str,
    biz_class: str = "customer",
    list_tier: str = "A",
    rating: str = "hot",
) -> str:
    owner_id = session.persona.person_id
    resp = session.insert(
        "people",
        {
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
        },
    )
    assert resp.ok, f"Failed creating contact {person_id}: {resp.raw_text}"
    return person_id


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


def _select_native_option(
    select_el: Any,
    option_re: re.Pattern[str],
    *,
    fallback_value: str | None = None,
) -> None:
    opt_val = select_el.evaluate(
        """(sel, args) => {
            const re = new RegExp(args.pat, "i");
            const fb = args.fallback ? args.fallback.toLowerCase() : null;
            for (const o of sel.options) {
                const label = (o.textContent || "").replace(/\\s+/g, " ").trim();
                const val = (o.value || "").trim();
                if (re.test(label) || re.test(val) || (fb !== null && val.toLowerCase() === fb)) {
                    return o.value;
                }
            }
            return null;
        }""",
        {"pat": option_re.pattern, "fallback": fallback_value},
    )
    assert opt_val is not None, f"Could not find <select> option matching {option_re.pattern!r}"
    select_el.select_option(opt_val)


def _is_control_active(ctrl: Any) -> bool:
    return bool(
        ctrl.evaluate(
            """el => el.getAttribute("aria-pressed") === "true"
                || el.getAttribute("aria-selected") === "true"
                || el.getAttribute("aria-checked") === "true"
                || el.getAttribute("data-state") === "active"
                || el.getAttribute("data-state") === "checked"
                || el.getAttribute("data-state") === "on"
                || Boolean(el.checked)"""
        )
    )


def _set_people_archived_view(page: Any, *, show_archived: bool) -> None:
    """Switch /people Contacts between active view and Archived view across all semantic controls."""
    main = page.locator("main#main")
    archived_pat = re.compile(r"^(?:Show\s+)?Archived\b", re.IGNORECASE)
    direct = (
        main.get_by_role("tab", name=archived_pat)
        .or_(main.get_by_role("button", name=archived_pat))
        .or_(main.get_by_role("switch", name=archived_pat))
        .or_(main.get_by_role("checkbox", name=archived_pat))
        .or_(main.get_by_role("radio", name=archived_pat))
    )

    trigger_el: Any = None
    if direct.count() > 0 and direct.first.is_visible():
        ctrl = direct.first
        haspopup = (ctrl.get_attribute("aria-haspopup") or "").lower()
        role_attr = (ctrl.get_attribute("role") or "").lower()
        tag = str(ctrl.evaluate("el => el.tagName.toLowerCase()"))
        if haspopup in ("menu", "listbox") or role_attr == "combobox" or tag == "select":
            trigger_el = ctrl
        else:
            currently_active = _is_control_active(ctrl)
            if show_archived and not currently_active:
                ctrl.click()
                page.wait_for_timeout(200)
            elif not show_archived:
                active_sibling = (
                    main.get_by_role("tab", name=re.compile(r"^Active\b", re.IGNORECASE))
                    .or_(main.get_by_role("button", name=re.compile(r"^Active\b", re.IGNORECASE)))
                    .or_(main.get_by_role("radio", name=re.compile(r"^Active\b", re.IGNORECASE)))
                )
                if (
                    active_sibling.count() > 0
                    and active_sibling.first.is_visible()
                    and not _is_control_active(active_sibling.first)
                ):
                    active_sibling.first.click()
                    page.wait_for_timeout(200)
                elif currently_active:
                    ctrl.click()
                    page.wait_for_timeout(200)
            return

    if trigger_el is None:
        for trigger_re in (
            re.compile(r"(?:archived|show\s+archived)", re.IGNORECASE),
            re.compile(r"(?:visibility|^view\b|contact\s+view|^show(?:\s*:)?$)", re.IGNORECASE),
        ):
            cand = (
                main.get_by_role("combobox", name=trigger_re)
                .or_(main.get_by_label(trigger_re))
                .or_(main.get_by_role("button", name=trigger_re))
            )
            if cand.count() > 0 and cand.first.is_visible():
                trigger_el = cand.first
                break

    assert trigger_el is not None, "Could not locate an Archived view/filter control on /people."
    option_re = (
        re.compile(r"^(?:Show\s+)?Archived(?:\s+(?:only|contacts))?\b|^Include\s+archived\b", re.IGNORECASE)
        if show_archived
        else re.compile(r"^(?:Active(?:\s+(?:only|contacts))?|All\s+active|Hide\s+archived|Hidden)\b", re.IGNORECASE)
    )
    tag = str(trigger_el.evaluate("el => el.tagName.toLowerCase()"))
    if tag == "select":
        _select_native_option(trigger_el, option_re)
        page.wait_for_timeout(200)
        return
    trigger_el.click()
    choice = (
        page.get_by_role("option", name=option_re)
        .or_(page.get_by_role("menuitemradio", name=option_re))
        .or_(page.get_by_role("menuitemcheckbox", name=option_re))
        .or_(page.get_by_role("menuitem", name=option_re))
    ).first
    choice.wait_for(state="visible", timeout=8_000)
    choice.click()
    if page.locator("[role='menu']:visible").count() > 0:
        page.keyboard.press("Escape")
    page.wait_for_timeout(200)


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
    driver.open_settings()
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
    driver.open_settings()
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
    driver.open_settings()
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


def _wait_for_whoami_access(
    agent_client: AgentClient,
    key: str,
    expected_access: str,
    *,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = _mcp_ok(agent_client.mcp_call_tool(key, "whoami"), "whoami")
        if last.get("access") == expected_access:
            return last
        time.sleep(0.2)
    raise AssertionError(f"Expected whoami.access={expected_access!r}, got {last.get('access')!r}")


def _set_privacy_in_settings_ui(
    driver: AppDriver,
    *,
    axis: Literal["Contacts", "Sales", "Recruiting"],
    option_label: str,
    session: SupabaseSession,
    expected_column: str,
    expected_value: str,
) -> None:
    """Select an option strictly inside one axis of UplinePrivacyCard and poll DB persistence."""
    if urllib.parse.urlsplit(driver.page.url).path.rstrip("/") != "/settings":
        driver.open_settings()
    card = (
        driver.page.locator("section")
        .filter(
            has=driver.page.get_by_role(
                "heading", name=re.compile(r"What your upline can see|Upline privacy", re.IGNORECASE)
            )
        )
        .first
    )
    card.wait_for(state="visible", timeout=15_000)

    axis_re = re.compile(rf"\b{axis}\b", re.IGNORECASE)
    row: Any = None
    for role_name in ("radiogroup", "group", "combobox"):
        cand = card.get_by_role(role_name, name=axis_re)
        if cand.count() > 0 and cand.first.is_visible():
            row = cand.first
            break

    if row is None:
        other_axes = [other for other in ("Contacts", "Sales", "Recruiting") if other != axis]
        label_sel = "label, legend, h3, h4, dt, p, span"

        def _title_re(name: str) -> re.Pattern[str]:
            return re.compile(
                rf"^\s*{name}(?:\s+(?:&|and)\s+\w+)?(?:\s+(?:pipeline|board|access|orders|visibility))?\s*:?\s*$",
                re.IGNORECASE,
            )

        own_heading = driver.page.locator(label_sel).filter(has_text=_title_re(axis))
        interactive = driver.page.locator(
            "[role='radiogroup'], [role='group'], [role='radio'], [role='combobox'], "
            "button, select:not([aria-hidden='true'])"
        )
        rows = card.locator("fieldset, li, div").filter(has=own_heading).filter(has=interactive)
        for other in other_axes:
            rows = rows.filter(has_not=driver.page.locator(label_sel).filter(has_text=_title_re(other)))
        assert rows.count() > 0, (
            f"Could not locate axis-scoped row for {axis!r} inside UplinePrivacyCard (zero card/main fallback)."
        )
        row = rows.last

    exact_re = re.compile(rf"^{re.escape(option_label)}$", re.IGNORECASE)
    row_tag = str(row.evaluate("el => el.tagName.toLowerCase()"))
    row_role = (row.get_attribute("role") or "").strip().lower()
    nested_select = row.locator("select:not([aria-hidden='true'])")
    nested_combo = row.get_by_role("combobox")
    if row_tag == "select":
        _select_native_option(row, exact_re, fallback_value=expected_value)
    elif row_role == "combobox":
        row.click()
        opt = driver.page.get_by_role("option", name=exact_re).first
        opt.wait_for(state="visible", timeout=8_000)
        opt.click()
    elif nested_select.count() > 0 and nested_select.first.is_visible():
        _select_native_option(nested_select.first, exact_re, fallback_value=expected_value)
    elif nested_combo.count() > 0 and nested_combo.first.is_visible():
        combo_el = nested_combo.first
        combo_tag = str(combo_el.evaluate("el => el.tagName.toLowerCase()"))
        if combo_tag == "select":
            _select_native_option(combo_el, exact_re, fallback_value=expected_value)
        else:
            combo_el.click()
            opt = driver.page.get_by_role("option", name=exact_re).first
            opt.wait_for(state="visible", timeout=8_000)
            opt.click()
    else:
        ctrl = (
            row.get_by_role("radio", name=exact_re)
            .or_(row.get_by_role("button", name=exact_re))
            .or_(row.get_by_label(exact_re))
        ).first
        ctrl.wait_for(state="visible", timeout=10_000)
        ctrl.click()

    # Poll DB upline_privacy until expected_column == expected_value (no blind sleep)
    deadline = time.monotonic() + 8.0
    last_val: Any = None
    while time.monotonic() < deadline:
        rows_db = session.select(
            "upline_privacy",
            columns=f"person_id,{expected_column}",
            filters={"person_id": f"eq.{session.persona.person_id}"},
        ).data
        if rows_db:
            last_val = rows_db[0].get(expected_column)
            if last_val == expected_value:
                return
        time.sleep(0.15)
    raise AssertionError(
        f"Timed out waiting for upline_privacy.{expected_column}=={expected_value!r} "
        f"(last={last_val!r}, axis={axis!r}, option={option_label!r})"
    )


class _OAuthCallbackServer:
    """Ephemeral 127.0.0.1 loopback server capturing OAuth 2.1 callback query params."""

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
                body = b"<!doctype html><html><body>OK</body></html>"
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


def _complete_oauth_consent(
    *,
    e2e_config: E2EConfig,
    driver: AppDriver,
    agent_client: AgentClient,
    ibo_sess: SupabaseSession,
    client_name: str,
    unique_tag: str,
    scope: str = "crm:delete",
) -> tuple[AgentConnectionHandle, str, str]:
    """Run DCR + browser /oauth/authorize consent + PKCE token exchange and track the handle."""
    cb_server = _OAuthCallbackServer()
    try:
        reg = agent_client.oauth_register([cb_server.callback_url], client_name=client_name)
        assert reg.status == 201 and isinstance(reg.body, dict)
        client_id = str(reg.body["client_id"])
        pkce = generate_pkce()
        state = f"st-{unique_tag}"
        resource = f"{e2e_config.agent_url.rstrip('/')}/mcp"
        auth_url = agent_client.build_authorize_url(
            e2e_config.base_url,
            client_id=client_id,
            redirect_uri=cb_server.callback_url,
            code_challenge=pkce.challenge,
            state=state,
            scope=scope,
            resource=resource,
        )

        driver.page.goto(auth_url, wait_until="domcontentloaded")
        driver.wait_app_ready()

        # Wait unconditionally past <AuthLoading> before inspecting body or selecting access
        allow_btn = driver.page.get_by_role(
            "button", name=re.compile(r"^(Allow|Approve|Connect|Authorize)\b", re.IGNORECASE)
        )
        allow_btn.first.wait_for(state="visible", timeout=15_000)

        body_text = driver.page.locator("body").inner_text()
        assert "nothing can ever be deleted" not in body_text.lower()
        assert "nothing can be deleted" not in body_text.lower()

        if scope == "crm:delete":
            del_opt = (
                driver.page.get_by_role("radio", name=re.compile(r"read,\s*change.*delete", re.IGNORECASE))
                .or_(driver.page.get_by_role("button", name=re.compile(r"read,\s*change.*delete", re.IGNORECASE)))
                .or_(driver.page.get_by_label(re.compile(r"read,\s*change.*delete", re.IGNORECASE)))
            )
            del_opt.first.wait_for(state="visible", timeout=10_000)
            del_opt.first.click()
        allow_btn.first.click()

        cb = cb_server.wait_for_callback()
        assert cb.get("error") is None and cb.get("state") == state and cb.get("code")

        tok = agent_client.oauth_exchange_code(
            code=cb["code"],
            code_verifier=pkce.verifier,
            redirect_uri=cb_server.callback_url,
            client_id=client_id,
            resource=resource,
        )
        assert tok.status == 200 and isinstance(tok.body, dict)
        access_token = str(tok.body.get("access_token") or "")
        refresh_token = str(tok.body.get("refresh_token") or "")

        # Track IMMEDIATELY on HTTP 200 BEFORE DB lookup or assertions
        handle = agent_client.track_connection(
            AgentConnectionHandle(
                connection_id="",
                connection_key=access_token,
                access="delete" if "delete" in scope else "write",
                label=client_name,
                owner_persona=ibo_sess.persona.key,
                refresh_token=refresh_token or None,
                _session=ibo_sess,
            )
        )

        conns = ibo_sess.list_agent_connections()
        matching = [c for c in conns if not c.get("revoked_at") and unique_tag in str(c.get("label") or "")]
        assert matching, f"Expected persisted OAuth connection for {unique_tag!r} in list_agent_connections()"
        handle.connection_id = str(matching[0]["id"])
        assert handle.connection_id

        assert access_token.startswith("crmak_")
        assert refresh_token.startswith("crmrt_")
        if scope == "crm:delete":
            assert "crm:delete" in str(tok.body.get("scope") or "")
            assert matching[0].get("access") == "delete"
        return handle, client_id, resource
    finally:
        cb_server.close()


# ===========================================================================
# TIER 3 PAIRWISE SCENARIOS — F18 A1-A5 & Archive (6 tests, >= 5 required)
# ===========================================================================


@pytest.mark.tier3
@pytest.mark.feature("F18", "F1", "F7", "F9", "F12")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t3_archive_contact_via_agent_hides_from_pipelines_and_preserves_growth_pv(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Agent archive_contact hides contact from UI pipelines & active /people while preserving Growth Path PV, then restores."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    handle = agent_client.pair_for_persona(ibo_sess, access="delete", label=f"E2E F18T3 Arch {unique_tag}")
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cid = f"e2e-f18t3a-{unique_tag}"
    cname = f"AgentArchPV {unique_tag}"
    month_prefix = date.today().strftime("%Y-%m")
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=cname, biz_class="customer")
        ibo_sess.move_customer_card(cid, "first_sale")
        ibo_sess.move_pipeline_card(cid, "first_meeting")
        ibo_sess.insert(
            "sales",
            {
                "id": f"e2e-f18t3s-{unique_tag}",
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Growth Bundle {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 180,
                "pv": 60,
                "person_id": "2",
            },
        )
        pv_before = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix)

        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact",
        )

        # Hidden in active UI & both pipelines, visible in Archived view & list_archived_contacts, PV exact
        driver = app_session("ibo", viewport="desktop")
        driver.open_people(seg="contacts")
        main = driver.page.locator("main#main")
        main.get_by_role("searchbox").or_(main.locator("input[type='search']")).first.fill(unique_tag)
        driver.page.wait_for_timeout(300)
        assert main.get_by_text(cname).count() == 0

        driver.open_pipeline(board="customer")
        assert driver.page.locator("main#main").get_by_text(cname).count() == 0
        driver.open_pipeline(board="recruiting")
        assert driver.page.locator("main#main").get_by_text(cname).count() == 0

        driver.open_people(seg="contacts")
        _set_people_archived_view(driver.page, show_archived=True)
        main.get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])

        assert _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix) == pytest.approx(pv_before)

        # Agent restore returns contact cleanly to active pipelines
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "restore_contact",
        )
        driver.open_pipeline(board="customer")
        driver.page.locator("main#main").get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_healthy(check_overflow=True)
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=20))
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier3
@pytest.mark.feature("F18", "F17", "F16")
@pytest.mark.agent
@pytest.mark.visual
@pytest.mark.mode("supabase")
def test_f18_t3_live_access_upgrade_downgrade_in_settings_immediate_mcp_effect(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Settings UI live Read->Write->Delete->Read toggles take immediate MCP effect on same key."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    label = f"E2E LiveUI {unique_tag}"
    handle = agent_client.pair_for_persona(ibo_sess, access="read", label=label)
    same_key = handle.connection_key
    schemas = _tool_schemas(agent_client, same_key)

    driver = app_session("ibo", viewport="desktop")
    created_id: str | None = None
    try:
        # 1) Read only: add_prospect refused
        _http_refused(
            agent_client.call_tool_http(same_key, "add_prospect", {"name": f"Denied {unique_tag}"}),
            "add_prospect(read)",
            statuses=(403,),
        )

        # 2) Settings UI -> Read & change: add_prospect works, archive_contact 403
        _set_access_in_settings_ui(
            driver,
            label=label,
            option_pattern=r"^Read\s*(&|and)\s*change$",
            select_value="write",
        )
        _wait_for_whoami_access(agent_client, same_key, "write")
        added = _mcp_ok(
            agent_client.mcp_call_tool(same_key, "add_prospect", {"name": f"LiveEscalated {unique_tag}"}),
            "add_prospect(write)",
        )
        created_id = _extract_id(added, "prospect", "person")
        _http_refused(
            agent_client.call_tool_http(
                same_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", created_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(write)",
            statuses=(403,),
        )

        # 3) Settings UI -> Read, change & delete: archive_contact works immediately
        _set_access_in_settings_ui(
            driver,
            label=label,
            option_pattern=r"^Read,\s*change\s*(&|and)\s*delete$",
            select_value="delete",
        )
        _wait_for_whoami_access(agent_client, same_key, "delete")
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", created_id, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(delete)",
        )

        # 4) Settings UI -> Read only: restore_contact & add_prospect blocked immediately
        _set_access_in_settings_ui(
            driver,
            label=label,
            option_pattern=r"^Read only$",
            select_value="read",
        )
        _wait_for_whoami_access(agent_client, same_key, "read")
        _http_refused(
            agent_client.call_tool_http(
                same_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", created_id, ("id", "person_id", "contact_id")),
            ),
            "restore_contact(read)",
            statuses=(403,),
        )
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)
    finally:
        _cleanup_person(ibo_sess, created_id)


@pytest.mark.tier3
@pytest.mark.feature("F18", "F6", "F8")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t3_downline_grant_vs_upline_privacy_live_interaction(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Active 30m downline grant yields immediately to Settings UplinePrivacyCard view/totals_only toggles & revoke."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(ibo_sess, access="delete", label=f"E2E F18T3 PrivGrant {unique_tag}")
    ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 30)
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cid = f"e2e-f18t3p-{unique_tag}"
    tid = f"e2e-f18t3t-{unique_tag}"
    sid = f"e2e-f18t3sl-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=f"LiveGrantPriv {unique_tag}", biz_class="customer")
        apprentice_sess.move_customer_card(cid, "first_meeting")
        apprentice_sess.insert(
            "card_tasks",
            {
                "id": tid,
                "workspace_id": WORKSPACE_ID,
                "person_id": None,
                "entry_id": cid,
                "title": f"Grant Task {unique_tag}",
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
                "product": f"Grant Sale {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 90,
                "pv": 30,
                "person_id": "4",
            },
        )

        # Open privacy + active 30m grant: archive & restore succeed
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(open)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "restore_contact(open)",
        )

        # Downline switches Contacts=View only & Sales=Monthly totals only via Settings UI
        appr_driver = app_session("apprentice", viewport="desktop")
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Contacts",
            option_label="View only",
            session=apprentice_sess,
            expected_column="contacts_access",
            expected_value="view",
        )
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Sales",
            option_label="Monthly totals only",
            session=apprentice_sess,
            expected_column="sales_access",
            expected_value="totals_only",
        )

        # Despite active 30m grant, upline agent is blocked on archive, task delete, sale list & sale delete
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(view)",
            statuses=(403, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "delete_card_task",
                _id_arg(schemas, "delete_card_task", tid, ("task_id", "id")),
            ),
            "delete_card_task(view)",
            statuses=(403, 422),
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "delete_sale",
                _id_arg(schemas, "delete_sale", sid, ("sale_id", "id")),
            ),
            "delete_sale(totals_only)",
            statuses=(403, 422),
        )
        sales_res = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "list_sales", {}), "list_sales")
        assert not any(str(s.get("id")) == sid for s in _extract_list(sales_res, "sales"))

        # Reset privacy, then revoke downline grant (0) -> immediately blocked again
        apprentice_sess.reset_upline_privacy()
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 0)
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(grant cleared)",
            statuses=(403, 422),
        )
        appr_driver.assert_healthy(check_overflow=True)
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier3
@pytest.mark.feature("F18", "F1", "F6", "F7")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t3_agent_archive_with_totals_only_privacy_preserves_upline_pv(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Apprentice's own delete agent archives contact under totals_only privacy while uplines keep exact +85 PV."""
    _require_agent_ready(agent_client)
    apprentice_sess = supabase_client.as_persona("apprentice")
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")
    handle = agent_client.pair_for_persona(
        apprentice_sess, access="delete", label=f"E2E F18T3 TotalsPV {unique_tag}"
    )
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cid = f"e2e-f18t3pv-{unique_tag}"
    month_prefix = date.today().strftime("%Y-%m")
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        ibo_base = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "4", month_prefix)
        leader_base = _month_pv_for(leader_sess.downline_monthly_sales_totals(), "4", month_prefix)

        apprentice_sess.set_upline_privacy(
            contacts_access="edit",
            sales_access="totals_only",
            recruiting_access="edit",
        )
        _create_contact_rest(apprentice_sess, person_id=cid, name=f"TotalsAgentArch {unique_tag}", biz_class="customer")
        apprentice_sess.insert(
            "sales",
            {
                "id": f"e2e-f18s85-{unique_tag}",
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Wellness Pack {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 255,
                "pv": 85,
                "person_id": "4",
            },
        )

        # Apprentice's own delete agent archives cid
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(own)",
        )

        # Both uplines see 0 granular sales rows for '4' yet retain the exact +85 PV aggregate!
        assert ibo_sess.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
        assert leader_sess.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
        assert _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "4", month_prefix) == pytest.approx(
            ibo_base + 85.0
        )
        assert _month_pv_for(leader_sess.downline_monthly_sales_totals(), "4", month_prefix) == pytest.approx(
            leader_base + 85.0
        )
        assert_no_secret_leak(apprentice_sess.list_agent_audit(handle.connection_id, limit=20))
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess, leader_sess))


@pytest.mark.tier3
@pytest.mark.feature("F18", "F12", "F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t3_agent_delete_card_task_cleans_up_inbox_task_assigned_notification(
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Agent delete_card_task removes task and cleans up its task_assigned inbox notification."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(ibo_sess, access="delete", label=f"E2E F18T3 Notif {unique_tag}")
    ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 30)
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cid = f"e2e-f18t3n-{unique_tag}"
    task_id: str | None = None
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=f"NotifClean {unique_tag}", biz_class="prospect")
        apprentice_sess.move_pipeline_card(cid, "first_meeting")

        added = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {
                    "person_id": cid,
                    "board": "recruiting",
                    "title": f"Notify Clean {unique_tag}",
                    "assignee_id": "4",
                },
            ),
            "add_card_task",
        )
        task_id = _extract_id(added, "task")

        before_notifs = apprentice_sess.select(
            "notifications",
            columns="id",
            filters={"recipient_id": "eq.4", "type": "eq.task_assigned", "ref_id": f"eq.{task_id}"},
        ).data
        assert len(before_notifs) == 1

        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_card_task",
                _id_arg(schemas, "delete_card_task", task_id, ("task_id", "id")),
            ),
            "delete_card_task",
        )
        assert apprentice_sess.select("card_tasks", columns="id", filters={"id": f"eq.{task_id}"}).data == []
        after_notifs = apprentice_sess.select(
            "notifications",
            columns="id",
            filters={"recipient_id": "eq.4", "type": "eq.task_assigned", "ref_id": f"eq.{task_id}"},
        ).data
        assert after_notifs == []
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=20))
    finally:
        if task_id:
            apprentice_sess.delete("notifications", filters={"ref_id": f"eq.{task_id}"}, raise_for_status=False)
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier3
@pytest.mark.feature("F18", "F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t3_oauth_crm_delete_live_downgrade_and_refresh_retains_downgraded_access(
    e2e_config: E2EConfig,
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """OAuth crm:delete live-downgraded to write retains write across oauth_refresh (cannot re-escalate), then revokes."""
    _require_agent_ready(agent_client, require_oauth=True)
    ibo_sess = supabase_client.as_persona("ibo")
    driver = app_session("ibo", viewport="desktop")

    handle, client_id, resource = _complete_oauth_consent(
        e2e_config=e2e_config,
        driver=driver,
        agent_client=agent_client,
        ibo_sess=ibo_sess,
        client_name=f"E2E OAuth Downgrade {unique_tag}",
        unique_tag=unique_tag,
        scope="crm:delete",
    )
    assert handle.connection_id, "OAuth connection row not found in list_agent_connections."
    schemas = _tool_schemas(agent_client, handle.connection_key)

    w1 = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami(initial)")
    assert w1["access"] == "delete"

    # Live-downgrade to write via RPC without re-authorizing
    ibo_sess.set_agent_connection_access(handle.connection_id, "write")
    w2 = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami(downgraded)")
    assert w2["access"] == "write"
    _http_refused(
        agent_client.call_tool_http(
            handle.connection_key,
            "archive_contact",
            _id_arg(schemas, "archive_contact", "c5", ("id", "person_id", "contact_id")),
        ),
        "archive_contact(after live downgrade)",
        statuses=(403,),
    )

    # Refresh token MUST retain downgraded 'write' access (never silently re-escalate to 'delete'!)
    assert handle.refresh_token
    ref = agent_client.oauth_refresh(
        refresh_token=handle.refresh_token,
        client_id=client_id,
        resource=resource,
    )
    assert ref.status == 200 and isinstance(ref.body, dict)
    new_access = str(ref.body["access_token"])
    new_refresh = str(ref.body["refresh_token"])
    handle.connection_key = new_access
    handle.refresh_token = new_refresh

    w3 = _mcp_ok(agent_client.mcp_call_tool(new_access, "whoami"), "whoami(refreshed)")
    assert w3["access"] == "write"
    _http_refused(
        agent_client.call_tool_http(
            new_access,
            "archive_contact",
            _id_arg(schemas, "archive_contact", "c5", ("id", "person_id", "contact_id")),
        ),
        "archive_contact(after refresh)",
        statuses=(403,),
    )

    # Revoke via /oauth/revoke kills both access and refresh tokens immediately
    rev = agent_client.oauth_revoke(new_refresh, client_id=client_id)
    assert rev.status == 200
    assert agent_client.call_tool_http(new_access, "whoami").status == 401
    assert agent_client.oauth_refresh(refresh_token=new_refresh, client_id=client_id).status == 400


# ===========================================================================
# TIER 4 END-TO-END USER JOURNEYS — F18 (3 journeys, >= 2 required)
# ===========================================================================


@pytest.mark.tier4
@pytest.mark.feature("F18", "F1", "F3", "F4", "F7", "F9", "F12", "F17")
@pytest.mark.agent
@pytest.mark.visual
@pytest.mark.mode("supabase")
def test_f18_t4_live_access_escalation_full_cleanup_archive_restore_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Journey 1 (F18): Pair read -> UI upgrade write -> populate CRM -> UI upgrade delete -> cleanup/archive -> PV exact -> restore -> UI lock down -> disconnect."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    ibo = get_persona("ibo")
    label = f"SpringClean Agent {unique_tag}"
    handle = agent_client.pair_for_persona(ibo_sess, access="read", label=label)
    same_key = handle.connection_key
    schemas = _tool_schemas(agent_client, same_key)

    driver = app_session("ibo", viewport="desktop")
    month_prefix = date.today().strftime("%Y-%m")
    cname = f"SpringClean Contact {unique_tag}"
    cid: str | None = None
    lrn_id: str | None = None
    try:
        # 1) Read-only blocks writes
        _http_refused(
            agent_client.call_tool_http(same_key, "add_prospect", {"name": cname}),
            "add_prospect(read)",
            statuses=(403,),
        )

        # 2) Live-upgrade in Settings UI to Read & change (same key, zero re-pairing!)
        _set_access_in_settings_ui(
            driver,
            label=label,
            option_pattern=r"^Read\s*(&|and)\s*change$",
            select_value="write",
        )
        _wait_for_whoami_access(agent_client, same_key, "write")

        # Populate unified contact, dual-board moves, task, note, check-in, learning, sale (100 PV)
        added = _mcp_ok(
            agent_client.mcp_call_tool(same_key, "add_customer", {"full_name": cname}),
            "add_customer",
        )
        cid = _extract_id(added, "customer", "person")
        cust_id_param = _pick_param(schemas, "move_customer_card", ("person_id", "entry_id", "id"))
        _mcp_ok(
            agent_client.mcp_call_tool(same_key, "move_customer_card", {cust_id_param: cid, "to_column": "first_meeting"}),
            "move_customer_card(1)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(same_key, "move_customer_card", {cust_id_param: cid, "to_column": "first_sale"}),
            "move_customer_card(2)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(same_key, "move_pipeline_card", {"person_id": cid, "to_column": "first_meeting"}),
            "move_pipeline_card",
        )
        task_id = _extract_id(
            _mcp_ok(
                agent_client.mcp_call_tool(
                    same_key, "add_card_task", {"person_id": cid, "board": "recruiting", "title": f"Stale task {unique_tag}"}
                ),
                "add_card_task",
            ),
            "task",
        )
        note_id = _extract_id(
            _mcp_ok(
                agent_client.mcp_call_tool(
                    same_key, "add_card_note", {"person_id": cid, "board": "recruiting", "body": f"Stale note {unique_tag}"}
                ),
                "add_card_note",
            ),
            "note",
        )
        chk_id = _extract_id(
            _mcp_ok(
                agent_client.mcp_call_tool(same_key, "log_check_in", {"person_id": cid, "note": f"Stale chk {unique_tag}"}),
                "log_check_in",
            ),
            "check_in",
        )
        lrn_id = _extract_id(
            _mcp_ok(
                agent_client.mcp_call_tool(
                    same_key,
                    "log_learning",
                    {"kind": "pages", "title": f"Dup Book {unique_tag}", "amount": 10, "unit": "pages"},
                ),
                "log_learning",
            ),
            "entry",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key,
                "log_sale",
                {
                    _pick_param(schemas, "log_sale", ("customer_id", "person_id")): cid,
                    "product": f"Big Bundle {unique_tag}",
                    "amount": 300,
                    "pv": 100,
                    "date": date.today().isoformat(),
                },
            ),
            "log_sale",
        )
        pv_before = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix)

        # 3) Live-upgrade in Settings UI to Read, change & delete -> full cleanup & reversible archive
        _set_access_in_settings_ui(
            driver,
            label=label,
            option_pattern=r"^Read,\s*change\s*(&|and)\s*delete$",
            select_value="delete",
        )
        _wait_for_whoami_access(agent_client, same_key, "delete")

        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key, "delete_card_task", _id_arg(schemas, "delete_card_task", task_id, ("task_id", "id"))
            ),
            "delete_card_task",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key, "delete_card_note", _id_arg(schemas, "delete_card_note", note_id, ("note_id", "id"))
            ),
            "delete_card_note",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key, "delete_check_in", _id_arg(schemas, "delete_check_in", chk_id, ("check_in_id", "id"))
            ),
            "delete_check_in",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key, "delete_learning", _id_arg(schemas, "delete_learning", lrn_id, ("entry_id", "learning_id", "id"))
            ),
            "delete_learning",
        )
        lrn_id = None

        cm_rows = ibo_sess.select(
            "customer_moves", columns="id", filters={"entry_id": f"eq.{cid}"}, order="moved_at.desc", limit=1
        ).data
        assert cm_rows, f"Expected customer_moves row for {cid}"
        latest_cm = str(cm_rows[0]["id"])
        undo_cm_param = _pick_param(schemas, "undo_customer_move", ("move_id", "id", "person_id", "entry_id"))
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key,
                "undo_customer_move",
                {undo_cm_param: cid if undo_cm_param in ("person_id", "entry_id") else latest_cm},
            ),
            "undo_customer_move",
        )
        assert (
            ibo_sess.select("customer_cards", columns="column_id", filters={"entry_id": f"eq.{cid}"}).data[0][
                "column_id"
            ]
            == "first_meeting"
        )

        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key, "archive_contact", _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id"))
            ),
            "archive_contact",
        )

        # 4) Verify hidden from active UI/boards, visible in Archived view, PV exact
        driver.open_pipeline(board="customer")
        assert driver.page.locator("main#main").get_by_text(cname).count() == 0
        assert _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix) == pytest.approx(pv_before)

        # 5) Restore via agent -> reappears with $300 sale intact
        arch_list = _mcp_ok(agent_client.mcp_call_tool(same_key, "list_archived_contacts", {}), "list_archived_contacts")
        assert any(str(r.get("id")) == cid for r in _extract_list(arch_list))
        _mcp_ok(
            agent_client.mcp_call_tool(
                same_key, "restore_contact", _id_arg(schemas, "restore_contact", cid, ("id", "person_id", "contact_id"))
            ),
            "restore_contact",
        )
        driver.open_person(cid)
        assert cname in driver.page.locator("main#main").inner_text()
        assert "300" in driver.page.locator("main#main").inner_text()

        # 6) Live-downgrade to Read only, inspect redacted Settings Activity log & disconnect
        _set_access_in_settings_ui(
            driver,
            label=label,
            option_pattern=r"^Read only$",
            select_value="read",
        )
        _wait_for_whoami_access(agent_client, same_key, "read")
        _http_refused(
            agent_client.call_tool_http(
                same_key, "archive_contact", _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id"))
            ),
            "archive_contact(locked down)",
            statuses=(403,),
        )

        row_item = driver.page.locator("ul[aria-label='Connected agents'] li").filter(has_text=label).first
        exp_btn = row_item.locator("button[aria-expanded]").first
        exp_btn.wait_for(state="visible", timeout=15_000)
        if exp_btn.get_attribute("aria-expanded") != "true":
            exp_btn.click()
        row_item.locator("ul[aria-label='Activity']").first.wait_for(state="visible", timeout=10_000)
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, ibo.name, *SEEDED_SECRET_IDS])
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=50))

        row_item.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE)).first.click()
        confirm = driver.alert_dialog()
        confirm.wait_for(state="visible", timeout=10_000)
        confirm.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE)).click()
        row_item.wait_for(state="detached", timeout=15_000)
        assert agent_client.call_tool_http(same_key, "whoami").status == 401
    finally:
        _cleanup_row(ibo_sess, "learning", lrn_id)
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier4
@pytest.mark.feature("F18", "F6", "F8", "F1", "F3", "F9")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_f18_t4_time_boxed_downline_cleanup_privacy_and_safety_floor_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Journey 2 (F18): Default-off downline guard -> 4h cap -> active 30m cleanup + hard safety floor -> live privacy cutoff -> revoke -> audit privacy."""
    _require_agent_ready(agent_client)
    leader_sess = supabase_client.as_persona("leader")
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    label = f"Coach Agent {unique_tag}"
    handle = agent_client.pair_for_persona(ibo_sess, access="delete", label=label)
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cid = f"e2e-f18j2-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=f"DownlineClean {unique_tag}", biz_class="customer")

        # 1) Default OFF blocks archiving downline's contact
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(default off)",
            statuses=(403, 422),
        )

        # 2) 300-min grant rejected (22023 cap); enable time-boxed downline grant genuinely via Settings UI
        over_cap = ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 300, raise_for_status=False)
        assert not over_cap.ok and over_cap.error_code == "22023"

        ibo_driver = app_session("ibo", viewport="desktop")
        _enable_downline_grant_in_settings_ui(
            ibo_driver,
            ibo_sess,
            label=label,
            connection_id=handle.connection_id,
        )

        # 3) Active grant allows downline archive & restore, while hard safety floor refuses '4', '700', '2' (via ibo)
        #    AND visible prospect-with-login '20' (via leader '1' with active downline grant)
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(active grant)",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "restore_contact",
                _id_arg(schemas, "restore_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "restore_contact(active grant)",
        )
        for protected in ("4", "700", "2"):
            _http_refused(
                agent_client.call_tool_http(
                    handle.connection_key,
                    "archive_contact",
                    _id_arg(schemas, "archive_contact", protected, ("id", "person_id", "contact_id")),
                ),
                f"safety_floor({protected})",
                statuses=(403, 422),
            )

        leader_h = agent_client.pair_for_persona(
            leader_sess, access="delete", label=f"Leader SafetyFloor {unique_tag}"
        )
        leader_sess.set_agent_connection_downline_grant(leader_h.connection_id, 30)
        got_20 = _mcp_ok(
            agent_client.mcp_call_tool(leader_h.connection_key, "get_person", {"id": "20"}),
            "get_person(20 via leader)",
        )
        assert got_20["id"] == "20"
        _http_refused(
            agent_client.call_tool_http(
                leader_h.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", "20", ("id", "person_id", "contact_id")),
            ),
            "safety_floor(20 via leader)",
            statuses=(403, 422),
        )
        assert leader_sess.select("people", columns="id,archived_at", filters={"id": "eq.20"}).data[0]["archived_at"] is None

        # 4) Apprentice enables Contacts=View only in Settings UI -> immediately blocks upline agent
        appr_driver = app_session("apprentice", viewport="desktop")
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Contacts",
            option_label="View only",
            session=apprentice_sess,
            expected_column="contacts_access",
            expected_value="view",
        )
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(privacy view)",
            statuses=(403, 422),
        )

        # 5) Upline revokes grant via Settings UI -> cutoff persists even after apprentice resets privacy!
        _revoke_downline_grant_in_settings_ui(
            ibo_driver,
            ibo_sess,
            label=label,
            connection_id=handle.connection_id,
        )
        apprentice_sess.reset_upline_privacy()
        _http_refused(
            agent_client.call_tool_http(
                handle.connection_key,
                "archive_contact",
                _id_arg(schemas, "archive_contact", cid, ("id", "person_id", "contact_id")),
            ),
            "archive_contact(grant revoked)",
            statuses=(403, 422),
        )

        # 6) Audit log sanitized (zero secret leak) and invisible to leader ('1')
        ibo_audits = ibo_sess.list_agent_audit(handle.connection_id, limit=50)
        assert ibo_audits
        assert_no_secret_leak(ibo_audits)
        assert leader_sess.list_agent_audit(handle.connection_id, limit=20) == []
        ibo_driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(ibo_driver.page)
        appr_driver.assert_healthy(check_overflow=True)
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess, leader_sess))


@pytest.mark.tier4
@pytest.mark.feature("F18", "F17", "F3", "F4", "F16")
@pytest.mark.agent
@pytest.mark.mobile
@pytest.mark.visual
@pytest.mark.mode("supabase")
def test_f18_t4_hosted_oauth_agent_full_parity_and_mobile_settings_audit_journey(
    e2e_config: E2EConfig,
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Journey 3 (F18): Full hosted OAuth 2.1 crm:delete -> event & sale CRUD/delete -> archive/restore -> refresh -> Mobile 375x812 Settings audit & disconnect."""
    _require_agent_ready(agent_client, require_oauth=True)
    ibo_sess = supabase_client.as_persona("ibo")
    ibo = get_persona("ibo")
    client_name = f"Hosted AI {unique_tag}"

    # 1) Discovery metadata advertises all 3 scopes
    as_meta = agent_client.discover_auth_server()
    assert as_meta.status == 200 and {"crm:read", "crm:write", "crm:delete"} <= set(
        as_meta.body.get("scopes_supported") or []
    )

    # 2) Mobile 375x812 consent flow for crm:delete
    mobile = app_session("ibo", viewport="mobile")
    handle, client_id, resource = _complete_oauth_consent(
        e2e_config=e2e_config,
        driver=mobile,
        agent_client=agent_client,
        ibo_sess=ibo_sess,
        client_name=client_name,
        unique_tag=unique_tag,
        scope="crm:delete",
    )

    # Verify opaque crmak_ token rejected by PostgREST
    req = urllib.request.Request(
        f"{e2e_config.supabase_url.rstrip('/')}/rest/v1/people?select=id&limit=1",
        headers={"apikey": e2e_config.anon_key, "Authorization": f"Bearer {handle.connection_key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            rest_status = resp.status
    except urllib.error.HTTPError as exc:
        rest_status = exc.code
    assert rest_status == 401

    # 3) Inspect destructiveHint: true & execute full-parity events + customer/sales + archive/restore
    tools_res = agent_client.mcp_list_tools(handle.connection_key)
    for dtool in ("archive_contact", "delete_sale", "delete_event"):
        assert_destructive_hint(tools_res, dtool, expected=True)
    schemas = _tool_schemas(agent_client, handle.connection_key)

    cust_name = f"OAuth Mobile Cust {unique_tag}"
    cid: str | None = None
    event_id: str | None = None
    try:
        # Event create -> update -> delete
        ev_props = (schemas["create_event"].get("inputSchema") or {}).get("properties") or {}
        ev_args: dict[str, Any] = {
            "name": f"OAuth Event {unique_tag}",
            "date": (date.today() + timedelta(days=14)).isoformat(),
            "location": "Austin, TX",
        }
        if "category_id" in ev_props:
            ev_args["category_id"] = "w1-monthly_meeting"
        elif "category" in ev_props:
            ev_args["category"] = "monthly_meeting"
        elif "type" in ev_props:
            ev_args["type"] = "monthly_meeting"
        if "format" in ev_props:
            ev_args["format"] = "both"

        event_id = _extract_id(
            _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "create_event", ev_args), "create_event"),
            "event",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_event",
                {_pick_param(schemas, "update_event", ("event_id", "id")): event_id, "location": "Plano, TX"},
            ),
            "update_event",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_event",
                _id_arg(schemas, "delete_event", event_id, ("event_id", "id")),
            ),
            "delete_event",
        )
        event_id = None

        # Customer -> log_sale -> update_sale -> archive -> restore -> delete_sale
        cid = _extract_id(
            _mcp_ok(
                agent_client.mcp_call_tool(handle.connection_key, "add_customer", {"full_name": cust_name}),
                "add_customer",
            ),
            "customer",
            "person",
        )
        sale_id = _extract_id(
            _mcp_ok(
                agent_client.mcp_call_tool(
                    handle.connection_key,
                    "log_sale",
                    {
                        _pick_param(schemas, "log_sale", ("customer_id", "person_id")): cid,
                        "product": f"OAuth Kit {unique_tag}",
                        "amount": 110,
                        "pv": 35,
                        "date": date.today().isoformat(),
                    },
                ),
                "log_sale",
            ),
            "sale",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "update_sale",
                {_pick_param(schemas, "update_sale", ("sale_id", "id")): sale_id, "amount": 140, "pv": 45},
            ),
            "update_sale",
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
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "delete_sale",
                _id_arg(schemas, "delete_sale", sale_id, ("sale_id", "id")),
            ),
            "delete_sale",
        )

        # 4) Rotate token via oauth_refresh (old access -> 401, new access -> 200)
        assert handle.refresh_token
        old_key = handle.connection_key
        ref = agent_client.oauth_refresh(
            refresh_token=handle.refresh_token,
            client_id=client_id,
            resource=resource,
        )
        assert ref.status == 200 and isinstance(ref.body, dict)
        handle.connection_key = str(ref.body["access_token"])
        handle.refresh_token = str(ref.body["refresh_token"])
        assert agent_client.call_tool_http(old_key, "whoami").status == 401
        w_new = _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami(rotated)")
        assert w_new["access"] == "delete"
        assert_no_secret_leak(w_new)

        # 5) Mobile 375x812 Settings inspection: 3-level control, downline grant, redacted Activity, themes & disconnect
        mobile.open_settings()
        row_item = mobile.page.locator("ul[aria-label='Connected agents'] li").filter(has_text=client_name).first
        row_item.wait_for(state="visible", timeout=15_000)

        mob_access = (
            row_item.locator("button:not([aria-expanded])")
            .filter(has_text=_ACCESS_BTN_ANCHORED_RE)
            .or_(row_item.get_by_role("radio", name=_ACCESS_BTN_ANCHORED_RE))
            .or_(_access_select_locator(row_item))
        )
        mob_access.first.wait_for(state="visible", timeout=10_000)
        mob_downline = (
            row_item.get_by_role("switch", name=_DOWNLINE_CTRL_RE)
            .or_(row_item.get_by_role("radiogroup", name=_DOWNLINE_CTRL_RE))
            .or_(row_item.get_by_role("combobox", name=_DOWNLINE_CTRL_RE))
            .or_(row_item.get_by_role("button", name=_GRANT_ENABLE_BTN_RE))
            .or_(_locate_downline_zone(mobile, row_item))
        )
        mob_downline.first.wait_for(state="visible", timeout=10_000)

        exp_btn = row_item.locator("button[aria-expanded]").first
        exp_btn.wait_for(state="visible", timeout=15_000)
        if exp_btn.get_attribute("aria-expanded") != "true":
            exp_btn.click()
        row_item.locator("ul[aria-label='Activity']").first.wait_for(state="visible", timeout=10_000)

        mobile.assert_sensitive(["name"], forbidden_raw_values=[cust_name, ibo.name, *SEEDED_SECRET_IDS])
        for theme, glass in (("light", False), ("dark", False), ("dark", True)):
            mobile.set_theme(theme, glass=glass)
            mobile.assert_healthy(check_overflow=True)
        mobile.set_theme("light", glass=False)
        assert_page_brand_neutral(mobile.page)

        row_item.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE)).first.click()
        confirm = mobile.alert_dialog()
        confirm.wait_for(state="visible", timeout=10_000)
        confirm.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE)).click()
        row_item.wait_for(state="detached", timeout=15_000)
        assert agent_client.call_tool_http(handle.connection_key, "whoami").status == 401
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=50))
    finally:
        _cleanup_row(ibo_sess, "events", event_id)
        _cleanup_person(ibo_sess, cid)
