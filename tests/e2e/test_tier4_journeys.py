"""Opaque-box Tier 4 Real-World Multi-Step User Journeys (F1-F17, 10 journeys).

Simulates realistic end-to-end workflows across multiple routes, personas,
viewports (Desktop 1440x900 & Mobile 375x812), themes (Light/Dark/Glass),
and Connected Agent MCP + browser persistence.

Three journeys (T4-04, T4-07, T4-10) are dual-mode (unmarked) so
``--tier 4 --mode local`` collects 3 full end-to-end UI journeys;
seven journeys are ``@pytest.mark.mode("supabase")``.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from datetime import date
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers.agent_client import AgentClient, McpResult, assert_no_secret_leak
from helpers.app_driver import AppDriver
from helpers.brand_guard import assert_page_brand_neutral
from helpers.personas import (
    SEEDED_FIXTURES,
    SEEDED_SECRET_IDS,
    WORKSPACE_ID,
    get_persona,
)
from helpers.supabase_opaque import SupabaseOpaqueClient, SupabaseSession
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

# ---------------------------------------------------------------------------
# Opaque-box journey helpers (zero src/ imports, zero silent skips)
# ---------------------------------------------------------------------------

_CUSTOMER_BOARD_RE = re.compile(r"^\s*Customer(?:\s+pipeline)?\s*$", re.IGNORECASE)
_RECRUITING_BOARD_RE = re.compile(r"^\s*Recruiting(?:\s+pipeline)?\s*$", re.IGNORECASE)
_TEAM_SCOPE_RE = re.compile(r"^\s*Whole\s+(?:team|business)\s*$", re.IGNORECASE)
_MINE_SCOPE_RE = re.compile(r"^\s*Just\s+(?:you|mine|me)\s*$", re.IGNORECASE)
_BOARD_VIEW_RE = re.compile(r"^\s*Board\s*$", re.IGNORECASE)
_LIST_VIEW_RE = re.compile(r"^\s*List\s*$", re.IGNORECASE)
_RATE_TEXT_RE = re.compile(r"^\s*(?:\d{1,3}%|[–—-]|NaN%?|Infinity%?)\s*$", re.IGNORECASE)
_CONVERSION_LABEL_RE = re.compile(
    r"(?:conversion|rate|→|->|drop.?off|\bto\b.*(?:%|[–—-]|NaN|Infinity))",
    re.IGNORECASE,
)
_HOTSPOTS_BTN_RE = re.compile(r"hotspot|conversion\s+breakdown|drop.?off", re.IGNORECASE)
_GOAL_TEXT_RE = re.compile(r"\bgoal\b|[/]\s*\d+", re.IGNORECASE)
_JOINED_LABEL_RE = re.compile(r"^(?:Joined(?:\s+date)?|Customer since)$", re.IGNORECASE)


def _main(page: Page) -> Locator:
    return page.locator("main#main")


def _segment_control(root: Locator, pattern: re.Pattern[str]) -> Locator:
    return (
        root.get_by_role("tab", name=pattern)
        .or_(root.get_by_role("radio", name=pattern))
        .or_(root.get_by_role("button", name=pattern))
    )


def _board_switch(page: Page, board: Literal["customer", "recruiting"]) -> Locator:
    return _segment_control(_main(page), _CUSTOMER_BOARD_RE if board == "customer" else _RECRUITING_BOARD_RE).first


def _scope_switch(page: Page, scope: Literal["team", "mine"]) -> Locator:
    return _segment_control(_main(page), _TEAM_SCOPE_RE if scope == "team" else _MINE_SCOPE_RE).first


def _view_switch(page: Page, view: Literal["board", "list"]) -> Locator:
    return _segment_control(_main(page), _BOARD_VIEW_RE if view == "board" else _LIST_VIEW_RE).first


def _wait_board_ready(page: Page, *, timeout_ms: int = 12_000) -> None:
    _main(page).locator("[data-drop-column], table, [role='table']").first.wait_for(
        state="visible",
        timeout=timeout_ms,
    )


def _require_agent_ready(agent_client: AgentClient) -> dict[str, Any]:
    info = agent_client.probe()
    if not info.get("reachable") or not info.get("configured"):
        pytest.fail(
            f"Agent Connector prerequisite not ready at {agent_client.base_url}: {info.get('detail')}. "
            "Start local Agent Edge Function with AGENT_DB_URL before running agent journeys."
        )
    return info


def _mcp_ok(res: McpResult, tool_name: str) -> Any:
    assert res.http_status == 200, f"MCP {tool_name} HTTP {res.http_status}: {res.raw.raw_text}"
    assert res.error is None, f"MCP {tool_name} protocol error: {res.error!r}"
    assert res.is_tool_error is False, f"MCP {tool_name} tool error: {res.text!r}"
    return res.parsed_json if res.parsed_json is not None else res.text


def _extract_id(payload: Any, *nested_keys: str) -> str:
    if isinstance(payload, dict):
        if payload.get("id"):
            return str(payload["id"])
        for key in (*nested_keys, "person", "prospect", "customer", "task", "note", "entry"):
            sub = payload.get(key)
            if isinstance(sub, dict) and sub.get("id"):
                return str(sub["id"])
    raise AssertionError(f"Could not extract id from payload: {payload!r}")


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


def _create_contact_rest(
    session: SupabaseSession,
    *,
    person_id: str,
    name: str,
    biz_class: str = "contact",
    list_tier: str = "B",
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
    assert resp.ok, f"Failed creating contact {person_id}: {resp.raw_text}"
    return person_id


def _month_pv_for(totals: list[dict[str, Any]], person_id: str, month_prefix: str) -> float:
    return sum(
        float(row.get("total_pv") or 0)
        for row in totals
        if str(row.get("person_id")) == person_id
        and str(row.get("month") or "").startswith(month_prefix)
    )


def _is_control_active(ctrl: Locator) -> bool:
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


def _ensure_node_in_canvas_view(page: Page, node: Locator) -> None:
    vp = page.viewport_size
    if vp is None:
        return
    canvas = _main(page).bounding_box()
    c_left = max(0.0, canvas["x"]) if canvas else 0.0
    c_top = max(0.0, canvas["y"]) if canvas else 0.0
    c_right = min(float(vp["width"]), canvas["x"] + canvas["width"]) if canvas else float(vp["width"])
    c_bottom = min(float(vp["height"]), canvas["y"] + canvas["height"]) if canvas else float(vp["height"])
    box = node.bounding_box()
    if (
        box is None
        or box["x"] < c_left + 8.0
        or box["y"] < c_top + 8.0
        or box["x"] + box["width"] > c_right - 8.0
        or box["y"] + box["height"] > c_bottom - 8.0
    ):
        node.focus()
        page.wait_for_timeout(200)


def _open_mindmap_and_click_node(driver: AppDriver, person_name: str, *, tap: bool = False) -> None:
    """Open /mindmap, locate person strictly by accessible group name (NEVER DFS data-node-id), click body."""
    driver.open_mindmap()
    main = _main(driver.page)
    node = main.get_by_role("group", name=re.compile(rf"^{re.escape(person_name)}\b"))
    expand_btn = main.get_by_role("button", name=re.compile(r"^Expand all$", re.IGNORECASE))
    more_btn = main.get_by_role("button", name=re.compile(r"More map actions", re.IGNORECASE))

    node.or_(expand_btn).or_(more_btn).first.wait_for(state="visible", timeout=15_000)

    if node.count() == 0 or not node.first.is_visible():
        if expand_btn.count() > 0 and expand_btn.first.is_visible():
            expand_btn.first.click()
            driver.page.wait_for_timeout(200)
        elif more_btn.count() > 0 and more_btn.first.is_visible():
            more_btn.first.click()
            exp_item = driver.page.get_by_role("menuitem", name=re.compile(r"^Expand all$", re.IGNORECASE)).first
            exp_item.wait_for(state="visible", timeout=8_000)
            exp_item.click()
            driver.page.wait_for_timeout(200)

    target = node.first
    target.wait_for(state="visible", timeout=15_000)
    _ensure_node_in_canvas_view(driver.page, target)
    box = target.bounding_box()
    assert box is not None and box["width"] > 10 and box["height"] > 10, (
        f"Team node {person_name!r} has no clickable bounding box."
    )
    pos = {"x": round(box["width"] * 0.35), "y": round(box["height"] * 0.42)}
    if tap:
        target.tap(position=pos)
    else:
        target.click(position=pos)


def _pie_menu_action(driver: AppDriver, label_pattern: str) -> Locator:
    page = driver.page
    regex = re.compile(label_pattern, re.IGNORECASE)
    menu_container = page.locator(
        "[role='menu']:not(nav *), "
        "[data-radix-popper-content-wrapper]:not(nav *):not(:has([role='tooltip']))"
    )
    in_menu = (
        menu_container.get_by_role("menuitem", name=regex)
        .or_(menu_container.get_by_role("button", name=regex))
        .or_(menu_container.get_by_role("link", name=regex))
    )
    if in_menu.count() > 0:
        return in_menu

    not_in_nav = page.locator(
        "xpath=//*[not(ancestor-or-self::nav) and not(ancestor-or-self::*[@role='tooltip'])]"
    )
    return (
        page.get_by_role("menuitem", name=regex)
        .or_(page.get_by_role("button", name=regex))
        .or_(page.get_by_role("link", name=regex))
    ).and_(not_in_nav)


def _find_empty_canvas_point(page: Page) -> tuple[float, float]:
    pt = page.evaluate(
        """() => {
            const main = document.querySelector("main#main");
            if (!main) return { x: 40, y: 120 };
            const rect = main.getBoundingClientRect();
            const blocked = Array.from(
                document.querySelectorAll("[role='group'], [role='toolbar'], [role='menu'], [role='dialog'], button")
            ).map((el) => el.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
            const candidates = [
                { x: rect.left + 40, y: rect.bottom - 90 },
                { x: rect.right - 50, y: rect.bottom - 90 },
                { x: rect.left + 40, y: rect.top + 140 },
                { x: rect.right - 50, y: rect.top + 140 },
                { x: rect.left + rect.width * 0.15, y: rect.top + rect.height * 0.75 },
                { x: rect.left + rect.width * 0.85, y: rect.top + rect.height * 0.75 },
            ];
            for (const c of candidates) {
                const hits = blocked.some(
                    (b) => c.x >= b.left - 8 && c.x <= b.right + 8 && c.y >= b.top - 8 && c.y <= b.bottom + 8
                );
                if (!hits) return c;
            }
            return { x: rect.left + 24, y: rect.bottom - 40 };
        }"""
    )
    return float(pt["x"]), float(pt["y"])


def _privacy_row_for_axis(page: Page, axis: Literal["Contacts", "Sales", "Recruiting"]) -> Locator:
    card = (
        page.locator("section")
        .filter(
            has=page.get_by_role(
                "heading", name=re.compile(r"What your upline can see|Upline privacy", re.IGNORECASE)
            )
        )
        .first
    )
    card.wait_for(state="visible", timeout=15_000)

    axis_re = re.compile(rf"\b{axis}\b", re.IGNORECASE)
    for role_name in ("radiogroup", "group", "combobox"):
        cand = card.get_by_role(role_name, name=axis_re)
        if cand.count() > 0 and cand.first.is_visible():
            return cand.first

    other_axes = [other for other in ("Contacts", "Sales", "Recruiting") if other != axis]
    label_sel = "label, legend, h3, h4, dt, p, span"

    def _title_re(name: str) -> re.Pattern[str]:
        return re.compile(
            rf"^\s*{name}(?:\s+(?:&|and)\s+\w+)?(?:\s+(?:pipeline|board|access|orders|visibility))?\s*:?\s*$",
            re.IGNORECASE,
        )

    own_heading = page.locator(label_sel).filter(has_text=_title_re(axis))
    interactive = page.locator(
        "[role='radiogroup'], [role='group'], [role='radio'], [role='combobox'], "
        "button, select:not([aria-hidden='true'])"
    )
    rows = card.locator("fieldset, li, div").filter(has=own_heading).filter(has=interactive)
    for other in other_axes:
        rows = rows.filter(has_not=page.locator(label_sel).filter(has_text=_title_re(other)))
    assert rows.count() > 0, (
        f"Could not locate scoped privacy row for {axis!r} inside UplinePrivacyCard (zero card/main fallback)."
    )
    return rows.last


def _select_native_option(
    select_el: Locator,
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


def _native_select_matches(select_el: Locator, option_re: re.Pattern[str], expected_value: str) -> bool:
    return bool(
        select_el.evaluate(
            """(sel, args) => {
                const o = sel.options && sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
                if (!o) return false;
                const re = new RegExp(args.pat, "i");
                const label = (o.textContent || "").replace(/\\s+/g, " ").trim();
                const val = (o.value || "").trim();
                return re.test(label) || val.toLowerCase() === args.expected.toLowerCase();
            }""",
            {"pat": option_re.pattern, "expected": expected_value},
        )
    )


def _set_privacy_in_settings_ui(
    driver: AppDriver,
    *,
    axis: Literal["Contacts", "Sales", "Recruiting"],
    option_label: str,
    session: SupabaseSession,
    expected_column: str,
    expected_value: str,
) -> None:
    if urlsplit(driver.page.url).path.rstrip("/") != "/settings":
        driver.open_settings()
    page = driver.page
    row = _privacy_row_for_axis(page, axis)
    exact_re = re.compile(rf"^{re.escape(option_label)}$", re.IGNORECASE)

    row_tag = str(row.evaluate("el => el.tagName.toLowerCase()"))
    row_role = (row.get_attribute("role") or "").strip().lower()
    nested_select = row.locator("select:not([aria-hidden='true'])")
    nested_combo = row.get_by_role("combobox")
    if row_tag == "select":
        _select_native_option(row, exact_re, fallback_value=expected_value)
    elif row_role == "combobox":
        row.click()
        opt = page.get_by_role("option", name=exact_re).first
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
            opt = page.get_by_role("option", name=exact_re).first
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

    ui_active = False
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        cur_row = _privacy_row_for_axis(page, axis)
        cur_tag = str(cur_row.evaluate("el => el.tagName.toLowerCase()"))
        cur_role = (cur_row.get_attribute("role") or "").strip().lower()
        cur_select = cur_row if cur_tag == "select" else cur_row.locator("select:not([aria-hidden='true'])")
        cur_combo = cur_row if cur_role == "combobox" else cur_row.get_by_role("combobox")
        if cur_select.count() > 0 and cur_select.first.is_visible():
            if _native_select_matches(cur_select.first, exact_re, expected_value):
                ui_active = True
                break
        elif cur_combo.count() > 0 and cur_combo.first.is_visible():
            combo_tag = str(cur_combo.first.evaluate("el => el.tagName.toLowerCase()"))
            if combo_tag == "select":
                if _native_select_matches(cur_combo.first, exact_re, expected_value):
                    ui_active = True
                    break
            elif option_label.lower() in (cur_combo.first.inner_text() or "").strip().lower():
                ui_active = True
                break
        else:
            opt_el = (
                cur_row.get_by_role("radio", name=exact_re)
                .or_(cur_row.get_by_role("button", name=exact_re))
                .or_(cur_row.get_by_label(exact_re))
            )
            if opt_el.count() > 0 and _is_control_active(opt_el.first):
                ui_active = True
                break
        page.wait_for_timeout(120)
    assert ui_active, (
        f"Timed out waiting for UplinePrivacyCard {axis!r} option {option_label!r} to become active."
    )

    # Poll Postgres upline_privacy until the async upsert commits before returning
    db_deadline = time.monotonic() + 8.0
    last_val: Any = None
    while time.monotonic() < db_deadline:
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


def _assert_filter_synced_to_url(
    page: Page,
    before_params: dict[str, list[str]],
    *,
    context: str,
    timeout_s: float = 3.0,
) -> dict[str, list[str]]:
    """Poll briefly until a real non-seg/non-search filter param is synced into URL query."""
    deadline = time.monotonic() + timeout_s
    after_params: dict[str, list[str]] = {}
    while True:
        after_params = parse_qs(urlsplit(page.url).query)
        filter_keys = set(after_params) - {"seg", "q", "search"}
        if after_params != before_params and bool(filter_keys):
            return after_params
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(100)
    raise AssertionError(
        f"Expected {context} filter to sync a non-seg/non-search param into URL query: "
        f"before={before_params!r}, after={after_params!r}, url={page.url!r}"
    )


def _select_form_choice_required(
    container: Locator,
    page: Page,
    *,
    button_re: re.Pattern[str],
    field_re: re.Pattern[str],
    option_re: re.Pattern[str],
    field_desc: str,
) -> None:
    direct = container.get_by_role("radio", name=button_re).or_(container.get_by_role("button", name=button_re))
    field = container.get_by_role("combobox", name=field_re).or_(container.get_by_label(field_re))
    direct.or_(field).first.wait_for(state="visible", timeout=8_000)

    if direct.count() > 0 and direct.first.is_visible():
        direct.first.click()
        return
    if field.count() > 0 and field.first.is_visible():
        tag = str(field.first.evaluate("el => el.tagName.toLowerCase()"))
        if tag == "select":
            _select_native_option(field.first, option_re)
            return
        field.first.click()
        opt = page.get_by_role("option", name=option_re).first
        opt.wait_for(state="visible", timeout=8_000)
        opt.click()
        return
    raise AssertionError(f"Missing required form control for {field_desc}.")


def _quick_add_contact_ui(
    driver: AppDriver,
    *,
    name: str,
    email: str,
    tier: str = "C",
    heat: str = "Warm",
) -> None:
    main = _main(driver.page)
    add_btn = main.get_by_role("button", name=re.compile(r"^(?:Add|New)\s+(?:contact|person)$", re.IGNORECASE))
    add_btn.first.wait_for(state="visible", timeout=15_000)
    add_btn.first.click()

    dlg = driver.dialog().first
    dlg.wait_for(state="visible", timeout=10_000)

    contact_type = dlg.get_by_role("radio", name=re.compile(r"^Contact$", re.IGNORECASE)).or_(
        dlg.get_by_role("button", name=re.compile(r"^Contact$", re.IGNORECASE))
    )
    if contact_type.count() > 0 and contact_type.first.is_visible() and not _is_control_active(contact_type.first):
        contact_type.first.click()

    assert dlg.get_by_label(_JOINED_LABEL_RE).count() == 0
    assert dlg.locator("#d-joined, input[name='joinedDate']").count() == 0

    name_field = dlg.get_by_label(re.compile(r"^Name\b", re.IGNORECASE)).first
    name_field.wait_for(state="visible", timeout=8_000)
    name_field.fill(name)

    email_field = dlg.get_by_label(re.compile(r"^Email\b", re.IGNORECASE)).first
    email_field.wait_for(state="visible", timeout=8_000)
    email_field.fill(email)

    _select_form_choice_required(
        dlg,
        driver.page,
        button_re=re.compile(rf"^{re.escape(tier)}(?:\s*[-–]?\s*list|\s*·.*)?$", re.IGNORECASE),
        field_re=re.compile(r"list|tier|closeness", re.IGNORECASE),
        option_re=re.compile(rf"^{re.escape(tier)}(?:\s*[-–]?\s*list)?\b", re.IGNORECASE),
        field_desc=f"list_tier={tier!r}",
    )
    _select_form_choice_required(
        dlg,
        driver.page,
        button_re=re.compile(rf"^{re.escape(heat)}$", re.IGNORECASE),
        field_re=re.compile(r"heat|rating|warmth", re.IGNORECASE),
        option_re=re.compile(rf"^{re.escape(heat)}\b", re.IGNORECASE),
        field_desc=f"rating={heat!r}",
    )

    submit_btn = dlg.get_by_role(
        "button", name=re.compile(r"^(?:Add(?:\s+(?:contact|person))?|Save|Create)$", re.IGNORECASE)
    )
    submit_btn.last.wait_for(state="visible", timeout=8_000)
    submit_btn.last.click()
    dlg.wait_for(state="hidden", timeout=10_000)


def _open_details_tab_and_assert_no_joined(driver: AppDriver) -> None:
    main = _main(driver.page)
    details_tab = (
        main.get_by_role("tab", name=re.compile(r"^Details$", re.IGNORECASE))
        .or_(main.get_by_role("button", name=re.compile(r"^Details$", re.IGNORECASE)))
    ).first
    details_tab.wait_for(state="visible", timeout=10_000)
    details_tab.click()

    assert main.locator("dt").filter(has_text=_JOINED_LABEL_RE).count() == 0

    edit_btn = main.get_by_role("button", name=re.compile(r"^Edit(?:\s+details)?$", re.IGNORECASE)).first
    edit_btn.wait_for(state="visible", timeout=10_000)
    edit_btn.click()

    save_btn = main.get_by_role("button", name=re.compile(r"^Save(?:\s+changes)?$", re.IGNORECASE)).first
    save_btn.wait_for(state="visible", timeout=10_000)

    assert main.get_by_label(_JOINED_LABEL_RE).count() == 0
    assert main.locator("#d-joined, input[name='joinedDate']").count() == 0

    cancel_btn = main.get_by_role("button", name=re.compile(r"^Cancel$", re.IGNORECASE)).first
    cancel_btn.wait_for(state="visible", timeout=8_000)
    cancel_btn.click()


def _find_person_row(page: Page, person_name: str) -> Locator:
    main = _main(page)
    tr_match = main.locator("tr").filter(has_text=person_name)
    if tr_match.count() > 0:
        return tr_match.first
    semantic = main.locator("[role='row'], li, article").filter(has_text=person_name)
    if semantic.count() > 0:
        return semantic.first
    return main.get_by_text(person_name).first.locator(
        "xpath=ancestor::*[self::tr or self::li or self::article or @role='row'][1]"
    )


def _select_filter_option(
    page: Page,
    trigger_re: re.Pattern[str],
    option_re: re.Pattern[str],
    *,
    direct_chip_re: re.Pattern[str] | None = None,
) -> None:
    main = _main(page)
    if direct_chip_re is not None:
        chip = (
            main.get_by_role("button", name=direct_chip_re)
            .or_(main.get_by_role("radio", name=direct_chip_re))
            .or_(main.get_by_role("checkbox", name=direct_chip_re))
        )
        if chip.count() > 0 and chip.first.is_visible():
            haspopup = (chip.first.get_attribute("aria-haspopup") or "").lower()
            if haspopup not in ("menu", "listbox"):
                chip.first.click()
                page.wait_for_timeout(150)
                return

    trigger = (
        main.get_by_role("combobox", name=trigger_re)
        .or_(main.get_by_label(trigger_re))
        .or_(main.get_by_role("button", name=trigger_re))
    ).first
    trigger.wait_for(state="visible", timeout=10_000)
    tag = str(trigger.evaluate("el => el.tagName.toLowerCase()"))
    if tag == "select":
        _select_native_option(trigger, option_re)
        page.wait_for_timeout(150)
        return

    trigger.click()
    choice = (
        page.get_by_role("option", name=option_re)
        .or_(page.get_by_role("menuitemcheckbox", name=option_re))
        .or_(page.get_by_role("menuitemradio", name=option_re))
        .or_(page.get_by_role("menuitem", name=option_re))
    ).first
    choice.wait_for(state="visible", timeout=8_000)
    choice.click()
    if page.locator("[role='menu']:visible").count() > 0:
        page.keyboard.press("Escape")
    page.wait_for_timeout(150)


def _set_people_archived_view(page: Page, *, show_archived: bool) -> None:
    main = _main(page)
    archived_pat = re.compile(r"^(?:Show\s+)?Archived\b", re.IGNORECASE)
    direct = (
        main.get_by_role("tab", name=archived_pat)
        .or_(main.get_by_role("button", name=archived_pat))
        .or_(main.get_by_role("switch", name=archived_pat))
        .or_(main.get_by_role("checkbox", name=archived_pat))
        .or_(main.get_by_role("radio", name=archived_pat))
    )

    trigger_el: Locator | None = None
    if direct.count() > 0 and direct.first.is_visible():
        ctrl = direct.first
        haspopup = (ctrl.get_attribute("aria-haspopup") or "").lower()
        role_attr = (ctrl.get_attribute("role") or "").lower()
        tag = str(ctrl.evaluate("el => el.tagName.toLowerCase()"))
        if haspopup in ("menu", "listbox") or role_attr == "combobox" or tag == "select":
            trigger_el = ctrl
        else:
            currently_active = _is_control_active(ctrl)
            if show_archived != currently_active:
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


def _confirm_optional_dialog(driver: AppDriver, confirm_re: re.Pattern[str]) -> None:
    page = driver.page
    confirm_box = page.get_by_role("alertdialog").or_(page.get_by_role("dialog"))
    try:
        confirm_box.first.wait_for(state="visible", timeout=1_500)
    except PlaywrightTimeoutError:
        return
    confirm_btn = confirm_box.first.get_by_role("button", name=confirm_re).first
    confirm_btn.wait_for(state="visible", timeout=6_000)
    confirm_btn.click()
    confirm_box.first.wait_for(state="hidden", timeout=10_000)


def _wraps_both_board_switchers(loc: Locator) -> bool:
    return (
        _segment_control(loc, _CUSTOMER_BOARD_RE).count() > 0
        and _segment_control(loc, _RECRUITING_BOARD_RE).count() > 0
    )


def _wraps_both_scope_switchers(loc: Locator) -> bool:
    return (
        _segment_control(loc, _TEAM_SCOPE_RE).count() > 0
        and _segment_control(loc, _MINE_SCOPE_RE).count() > 0
    )


def _goal_header(page: Page) -> Locator:
    main = _main(page)
    excluded_descendants = "[data-drop-column], table, [role='table']"

    pb = main.get_by_role("progressbar")
    if pb.count() > 0 and pb.first.is_visible():
        safe_ancestors: list[Locator] = []
        current = pb.first
        for _ in range(5):
            anc = current.locator("xpath=..")
            if anc.count() == 0:
                break
            anc_el = anc.first
            is_root = bool(anc_el.evaluate("el => el.matches('main, body, html')"))
            if (
                is_root
                or anc_el.locator(excluded_descendants).count() > 0
                or _wraps_both_board_switchers(anc_el)
            ):
                break
            if anc_el.is_visible():
                safe_ancestors.append(anc_el)
            current = anc_el

        for allow_scope_switchers in (False, True):
            pool = [a for a in safe_ancestors if allow_scope_switchers or not _wraps_both_scope_switchers(a)]
            for anc_el in pool:
                text = anc_el.inner_text()
                if re.search(r"\bgoal\b", text, re.IGNORECASE) and anc_el.locator("button:visible, input:visible").count() > 0:
                    return anc_el
            for anc_el in pool:
                text = anc_el.inner_text()
                if _GOAL_TEXT_RE.search(text) or anc_el.locator("button:visible, input:visible").count() > 0:
                    return anc_el
        if safe_ancestors:
            return safe_ancestors[-1]
        return pb.first.locator("xpath=..")

    fallback = (
        main.locator("section, header, div")
        .filter(has_text=re.compile(r"(?:team|personal|your)?\s*goal|set\s+a?\s*(?:personal\s+)?goal", re.IGNORECASE))
        .filter(has_not=page.locator(excluded_descendants))
    )
    count = fallback.count()
    if count > 0:
        innermost_visible: list[Locator] = []
        for idx in range(count - 1, -1, -1):
            cand = fallback.nth(idx)
            if not cand.is_visible() or _wraps_both_board_switchers(cand):
                continue
            innermost_visible.append(cand)
        for allow_scope_switchers in (False, True):
            pool = [c for c in innermost_visible if allow_scope_switchers or not _wraps_both_scope_switchers(c)]
            for cand in pool:
                if cand.locator("button:visible, input:visible").count() > 0:
                    return cand
            if pool:
                return pool[0]

    raise AssertionError("Could not locate scoped goal header container inside main#main.")


def _assert_goal_in_header(page: Page, expected: int, *, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_text = ""
    while True:
        header = _goal_header(page)
        header.wait_for(state="visible", timeout=10_000)
        pb = header.get_by_role("progressbar")
        if pb.count() > 0:
            vmax = pb.first.get_attribute("aria-valuemax")
            if vmax is not None and vmax.strip() == str(expected):
                return
        last_text = header.inner_text()
        if re.search(rf"(?<!\d){expected}(?!\d)", last_text):
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"Expected goal {expected} in scoped goal header, got: {last_text!r}")
        page.wait_for_timeout(120)


def _wait_visible_overlay(page: Page, *, timeout_ms: int = 10_000) -> Locator:
    combined = page.locator(
        "[role='dialog']:visible, "
        "[data-radix-popper-content-wrapper]:visible:not(:has([role='tooltip'])), "
        "[role='listbox']:visible"
    )
    combined.first.wait_for(state="visible", timeout=timeout_ms)
    dialogs = page.locator("[role='dialog']:visible")
    if dialogs.count() > 0:
        return dialogs.last
    return page.locator(
        "[data-radix-popper-content-wrapper]:visible:not(:has([role='tooltip'])), [role='listbox']:visible"
    ).last


def _open_hotspots(page: Page) -> Locator:
    main = _main(page)
    labeled = main.get_by_role("button", name=_CONVERSION_LABEL_RE).filter(
        has_not_text=re.compile(r"^\s*Hotspots?\s*$", re.IGNORECASE)
    )
    outside_rates = main.locator("button:visible:not([data-drop-column] button)").filter(has_text=_RATE_TEXT_RE)
    any_rates = main.locator("button:visible").filter(has_text=_RATE_TEXT_RE)
    hotspots_btn = main.get_by_role("button", name=_HOTSPOTS_BTN_RE)

    trigger = labeled.or_(outside_rates).or_(any_rates).or_(hotspots_btn).first
    trigger.wait_for(state="visible", timeout=10_000)
    trigger.click()

    overlay = _wait_visible_overlay(page, timeout_ms=10_000)
    page.wait_for_timeout(150)
    overlay_text = overlay.inner_text().strip()
    assert overlay_text, "Expected non-empty conversion/hotspots overlay content."
    assert "nan" not in overlay_text.lower() and "infinity" not in overlay_text.lower() and "undefined" not in overlay_text.lower(), (
        f"Invalid numeric placeholder rendered in hotspots overlay: {overlay_text!r}"
    )
    return overlay


def _revisit_column(page: Page) -> Locator:
    main = _main(page)
    direct = main.locator(
        "[data-drop-column='revisit'], [data-column='revisit'], [aria-label^='Ready to revisit' i]"
    )
    if direct.count() > 0:
        return direct.first
    not_contacted = main.locator("[data-drop-column='not_contacted']").first
    if not_contacted.count() > 0:
        sibling = not_contacted.locator("xpath=../*").filter(has_text=re.compile(r"Ready\s+to\s+revisit", re.IGNORECASE))
        if sibling.count() > 0:
            return sibling.first
    fallback = (
        main.locator("section, div")
        .filter(has_text=re.compile(r"Ready\s+to\s+revisit", re.IGNORECASE))
        .filter(has_not=page.locator("[data-drop-column='not_contacted'], [data-drop-column='contact']"))
    )
    if fallback.count() > 0:
        return fallback.first
    heading = main.get_by_text(re.compile(r"^\s*Ready\s+to\s+revisit\s*$", re.IGNORECASE)).first
    return heading.locator("xpath=ancestor::*[self::section or self::div][1]")


def _expand_column(col: Locator) -> None:
    more_btn = col.locator("button:visible").filter(has_text=re.compile(r"^\s*\+\d+\s+more\s*$", re.IGNORECASE))
    if more_btn.count() > 0 and more_btn.first.is_visible():
        more_btn.first.click()
        col.page.wait_for_timeout(120)


def _expand_all_columns(page: Page) -> None:
    more_btns = _main(page).locator("button:visible").filter(
        has_text=re.compile(r"^\s*\+\d+\s+more\s*$", re.IGNORECASE)
    )
    for _ in range(30):
        if more_btns.count() == 0:
            break
        btn = more_btns.first
        if not btn.is_visible():
            break
        btn.click()
        page.wait_for_timeout(80)


def _open_take_off_board_dialog(page: Page, person_name: str) -> Locator:
    _expand_all_columns(page)
    target = _main(page).get_by_text(person_name, exact=False).first
    target.wait_for(state="visible", timeout=10_000)
    target.scroll_into_view_if_needed()
    target.click()

    sheet = page.get_by_role("dialog").filter(has_text=person_name).last
    sheet.wait_for(state="visible", timeout=10_000)
    btn = sheet.get_by_role("button", name=re.compile(r"take\s+off\s+(?:the\s+)?board", re.IGNORECASE)).first
    btn.wait_for(state="visible", timeout=8_000)
    btn.click()

    dialog = (
        page.get_by_role("dialog")
        .filter(has_text=re.compile(r"Not\s+now", re.IGNORECASE))
        .filter(has_text=re.compile(r"Do\s+not\s+contact", re.IGNORECASE))
        .last
    )
    dialog.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(150)
    return dialog


def _select_outcome(dialog: Locator, outcome_regex: re.Pattern[str]) -> Locator:
    choice = (
        dialog.get_by_role("radio", name=outcome_regex)
        .or_(dialog.get_by_role("button", name=outcome_regex))
        .or_(dialog.get_by_label(outcome_regex))
        .or_(dialog.get_by_text(outcome_regex))
    ).first
    choice.wait_for(state="visible", timeout=6_000)
    choice.click()
    dialog.page.wait_for_timeout(120)
    return choice


def _select_never_contact_again(dialog: Locator) -> None:
    never_re = re.compile(r"never(?:\s+contact\s+again)?|no\s+revisit|don.?t\s+revisit", re.IGNORECASE)
    never_opt = (
        dialog.get_by_role("radio", name=never_re)
        .or_(dialog.get_by_role("button", name=never_re))
        .or_(dialog.get_by_role("checkbox", name=never_re))
        .or_(dialog.get_by_label(never_re))
    ).first
    never_opt.wait_for(state="visible", timeout=6_000)
    never_opt.click()
    dialog.page.wait_for_timeout(120)


def _fill_revisit_note(dialog: Locator, note: str) -> Locator:
    note_input = dialog.locator("textarea, input[type='text']").first
    note_input.wait_for(state="visible", timeout=6_000)
    note_input.fill(note)
    return note_input


def _confirm_take_off_board(dialog: Locator) -> None:
    confirm = dialog.get_by_role(
        "button",
        name=re.compile(r"\b(?:take\s+off|confirm|move|save|apply)\b", re.IGNORECASE),
    ).filter(has_not_text=re.compile(r"cancel", re.IGNORECASE))
    confirm.last.wait_for(state="visible", timeout=6_000)
    confirm.last.click()
    dialog.wait_for(state="hidden", timeout=10_000)
    residual = dialog.page.locator("[role='dialog']:visible")
    if residual.count() > 0:
        dialog.page.keyboard.press("Escape")
        residual.first.wait_for(state="hidden", timeout=5_000)


def _poll_card(
    session: SupabaseSession,
    table: str,
    id_col: str,
    cid: str,
    predicate: Callable[[dict[str, Any]], bool],
    *,
    timeout_s: float = 5.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_row: dict[str, Any] = {}
    while True:
        rows = (
            session.select(
                table,
                columns="column_id,revisit_at,revisit_note",
                filters={id_col: f"eq.{cid}"},
            ).data
            or []
        )
        if rows:
            last_row = dict(rows[0])
            if predicate(last_row):
                return last_row
        if time.monotonic() >= deadline:
            return last_row
        time.sleep(0.15)


def _locate_inbox_feedback_thread(page: Page, expected_text: str) -> Locator:
    inline_thread = (
        page.locator("main#main section, main#main article, main#main aside, main#main div")
        .filter(has=page.locator("ol[aria-label='Replies'], textarea"))
        .filter(has_not=page.locator("ul[aria-label='Notifications']"))
        .filter(has_text=expected_text)
    )
    candidates: tuple[tuple[Locator, bool], ...] = (
        (page.get_by_role("dialog").filter(has_text=expected_text), False),
        (page.locator("section[aria-label='Feedback thread']").filter(has_text=expected_text), False),
        (inline_thread, True),
    )
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        for loc, use_last in candidates:
            if loc.count() > 0:
                target = loc.last if use_last else loc.first
                if target.is_visible():
                    return target
        page.wait_for_timeout(150)
    raise AssertionError(f"Timed out waiting for feedback thread containing {expected_text!r} inside /inbox.")


def _assert_no_raw_inline_colors(page: Page, root_selector: str = "main#main") -> None:
    violations: list[dict[str, str]] = page.evaluate(
        """(selector) => {
            const root = document.querySelector(selector);
            if (!root) return [{ tag: selector, style: "ROOT_MISSING" }];
            const rawColorRe = /(#[0-9a-fA-F]{3,8}\\b|\\brgba?\\s*\\(|\\bhsla?\\s*\\(|\\b(?:oklch|oklab|lch|lab|color)\\s*\\()/i;
            const found = [];
            for (const el of [root, ...root.querySelectorAll("[style]")]) {
                const styleAttr = el.getAttribute("style") || "";
                if (!styleAttr) continue;
                if (rawColorRe.test(styleAttr)) {
                    found.push({
                        tag: el.tagName.toLowerCase(),
                        style: styleAttr.slice(0, 120),
                    });
                }
            }
            return found;
        }""",
        root_selector,
    )
    assert violations == [], f"Raw hardcoded inline color(s) found under {root_selector!r}: {violations!r}"


# ===========================================================================
# TIER 4 REAL-WORLD USER JOURNEYS (10 journeys; 3 dual-mode + 7 supabase)
# ===========================================================================


@pytest.mark.tier4
@pytest.mark.feature("F1", "F3", "F4", "F9", "F12", "F13")
@pytest.mark.mode("supabase")
def test_t4_01_contact_dual_track_sale_ltv_revisit_and_return_to_active_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Journey 1: Quick-add C-list Warm contact -> Customer sale/LTV -> Recruiting revisit -> Ready to revisit -> active."""
    ibo_sess = supabase_client.as_persona("ibo")
    cname = f"DualTrack {unique_tag}"
    cemail = f"dt-{unique_tag}@example.com"
    created_id: str | None = None
    try:
        driver = app_session("ibo", viewport="desktop")
        # 1) Unconditional quick-add contact via /people?seg=contacts UI
        driver.open_people(seg="contacts")
        main = _main(driver.page)
        _quick_add_contact_ui(driver, name=cname, email=cemail, tier="C", heat="Warm")

        rows: list[dict[str, Any]] = []
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            rows = (
                ibo_sess.select(
                    "people",
                    columns="id,biz_class,owner_id,sponsor_id,list_tier,rating,email",
                    filters={"name": f"eq.{cname}"},
                ).data
                or []
            )
            if len(rows) == 1:
                break
            time.sleep(0.15)
        assert len(rows) == 1, f"Expected quick-added contact {cname!r} to persist in people; got {rows!r}"
        created_id = str(rows[0]["id"])
        assert rows[0]["owner_id"] == "2" and rows[0]["sponsor_id"] == "2"
        assert rows[0]["list_tier"] == "C"
        assert rows[0]["rating"] == "warm"
        assert rows[0]["email"] == cemail

        # 2) Progress on Customer Pipeline & log sale ($120 / 40 PV)
        ibo_sess.move_customer_card(created_id, "first_meeting")
        ibo_sess.move_customer_card(created_id, "first_sale")
        ibo_sess.insert(
            "sales",
            {
                "id": f"e2e-j1s-{unique_tag}",
                "workspace_id": WORKSPACE_ID,
                "customer_id": created_id,
                "product": f"Starter Pack {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 120,
                "pv": 40,
                "person_id": "2",
            },
        )

        # 3) Verify LTV ($120) on Profile + unconditional zero manual Joined date in DetailsTab
        driver.open_person(created_id)
        prof_text = _main(driver.page).inner_text()
        assert cname in prof_text and "120" in prof_text
        _open_details_tab_and_assert_no_joined(driver)
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])

        # 4) Place SAME unified contact on Recruiting Pipeline (still 1 row in /people!)
        ibo_sess.move_pipeline_card(created_id, "first_meeting")
        driver.open_people(seg="contacts")
        search = main.get_by_role("searchbox").or_(main.locator("input[type='search']"))
        search.first.fill(unique_tag)
        driver.page.wait_for_timeout(300)
        assert main.get_by_text(cname).count() == 1

        # 5) Take off Recruiting board to Not now with revisit_at <= today -> surfaces in Ready to revisit
        ibo_sess.move_pipeline_card(
            created_id,
            "not_now",
            revisit_at=date.today().isoformat(),
            revisit_note=f"Check back {unique_tag}",
        )
        driver.open_pipeline(board="recruiting")
        _wait_board_ready(driver.page)
        revisit_col = _revisit_column(driver.page)
        revisit_col.wait_for(state="visible", timeout=10_000)
        _expand_column(revisit_col)
        assert cname in revisit_col.inner_text()

        # 6) Return to active column -> revisit_at & revisit_note cleared
        ibo_sess.move_pipeline_card(created_id, "contact")
        pc = ibo_sess.select(
            "pipeline_cards", columns="column_id,revisit_at,revisit_note", filters={"person_id": f"eq.{created_id}"}
        ).data[0]
        assert pc["column_id"] == "contact" and pc["revisit_at"] is None and pc["revisit_note"] is None
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)
    finally:
        if created_id is not None:
            _cleanup_person(ibo_sess, created_id)
        else:
            orphan_rows = ibo_sess.select(
                "people", columns="id", filters={"name": f"eq.{cname}"}, raise_for_status=False
            ).data
            for orow in orphan_rows or []:
                _cleanup_person(ibo_sess, str(orow["id"]))


@pytest.mark.tier4
@pytest.mark.feature("F1", "F3", "F4", "F5", "F7", "F9", "F12")
@pytest.mark.mode("supabase")
def test_t4_02_contact_archive_and_restore_preserving_sales_and_growth_pv_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Journey 2: Contact with 75 PV sales archived -> hidden from active list/boards, PV exact -> restored via UI."""
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-j2-{unique_tag}"
    cname = f"ArchiveJourney {unique_tag}"
    month_prefix = date.today().strftime("%Y-%m")
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=cname, biz_class="customer", list_tier="A", rating="hot")
        ibo_sess.move_customer_card(cid, "first_sale")
        ibo_sess.move_pipeline_card(cid, "first_meeting")
        ibo_sess.insert(
            "sales",
            [
                {
                    "id": f"e2e-j2a-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": cid,
                    "product": f"Item A {unique_tag}",
                    "date": date.today().isoformat(),
                    "amount": 135,
                    "pv": 45,
                    "person_id": "2",
                },
                {
                    "id": f"e2e-j2b-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": cid,
                    "product": f"Item B {unique_tag}",
                    "date": date.today().isoformat(),
                    "amount": 90,
                    "pv": 30,
                    "person_id": "2",
                },
            ],
        )

        pv_before = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix)

        # Archive contact and verify hidden across active /people and both pipelines
        ibo_sess.archive_contact(cid)
        driver = app_session("ibo", viewport="desktop")

        driver.open_people(seg="contacts")
        main = driver.page.locator("main#main")
        search = main.get_by_role("searchbox").or_(main.locator("input[type='search']"))
        search.first.fill(unique_tag)
        driver.page.wait_for_timeout(300)
        assert main.get_by_text(cname).count() == 0

        driver.open_pipeline(board="customer")
        assert driver.page.locator("main#main").get_by_text(cname).count() == 0
        driver.open_pipeline(board="recruiting")
        assert driver.page.locator("main#main").get_by_text(cname).count() == 0

        # Growth Path PV stays exact
        assert _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix) == pytest.approx(pv_before)

        # Open Archived view in /people, verify contact & $225 LTV, restore strictly via UI (ZERO REST fallback!)
        driver.open_people(seg="contacts")
        _set_people_archived_view(driver.page, show_archived=True)
        search = main.get_by_role("searchbox").or_(main.locator("input[type='search']"))
        if search.count() > 0 and search.first.is_visible():
            search.first.fill(unique_tag)
            driver.page.wait_for_timeout(200)
        main.get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])

        archived_row = _find_person_row(driver.page, cname)
        archived_row.wait_for(state="visible", timeout=10_000)
        assert "225" in archived_row.inner_text(), f"Expected $225 LTV in archived row: {archived_row.inner_text()!r}"

        restore_btn = archived_row.get_by_role(
            "button", name=re.compile(r"^Restore(?:\s+contact)?$", re.IGNORECASE)
        )
        if restore_btn.count() > 0 and restore_btn.first.is_visible():
            restore_btn.first.click()
        else:
            row_menu = archived_row.get_by_role(
                "button", name=re.compile(r"(?:More|Actions|\.\.\.)", re.IGNORECASE)
            ).first
            row_menu.wait_for(state="visible", timeout=10_000)
            row_menu.click()
            restore_item = driver.page.get_by_role(
                "menuitem", name=re.compile(r"^Restore(?:\s+contact)?$", re.IGNORECASE)
            ).first
            restore_item.wait_for(state="visible", timeout=10_000)
            restore_item.click()
        _confirm_optional_dialog(driver, re.compile(r"^(?:Restore|Confirm|Yes,?\s+restore)\b", re.IGNORECASE))

        # Poll DB until UI Restore clears archived_at
        deadline = time.monotonic() + 6.0
        row_after: dict[str, Any] = {}
        while time.monotonic() < deadline:
            row_after = ibo_sess.select("people", columns="id,archived_at", filters={"id": f"eq.{cid}"}).data[0]
            if row_after["archived_at"] is None:
                break
            time.sleep(0.15)
        assert row_after.get("archived_at") is None, f"UI Restore did not clear archived_at: {row_after!r}"

        driver.open_pipeline(board="customer")
        _main(driver.page).get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_healthy(check_overflow=True)
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier4
@pytest.mark.feature("F6", "F7", "F8", "F3", "F4", "F9")
@pytest.mark.mode("supabase")
def test_t4_03_two_persona_upline_downline_privacy_coaching_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Journey 3: Simultaneous upline/downline privacy lockdown (view/totals_only/private) then restore."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-j3-{unique_tag}"
    cname = f"CoachPriv {unique_tag}"
    month_prefix = date.today().strftime("%Y-%m")
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=cname, biz_class="customer")
        apprentice_sess.move_customer_card(cid, "first_sale")
        apprentice_sess.move_pipeline_card(cid, "first_meeting")
        apprentice_sess.insert(
            "sales",
            {
                "id": f"e2e-j3s-{unique_tag}",
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Coach Bundle {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 150,
                "pv": 50,
                "person_id": "4",
            },
        )
        pv_baseline = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "4", month_prefix)

        appr_driver = app_session("apprentice", viewport="desktop")
        ibo_driver = app_session("ibo", viewport="desktop")

        # 1) Open defaults: upline sees contact on both boards and granular sale
        ibo_driver.open_pipeline(board="recruiting", person="4")
        ibo_driver.page.locator("main#main").get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        assert len(ibo_sess.select("sales", columns="id", filters={"customer_id": f"eq.{cid}"}).data) == 1

        # 2) Downline restricts Contacts=View only, Sales=Monthly totals only, Recruiting=Private in Settings UI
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
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Recruiting",
            option_label="Private",
            session=apprentice_sess,
            expected_column="recruiting_access",
            expected_value="private",
        )
        appr_driver.assert_healthy(check_overflow=True)

        # 3) Upline reloads: granular sales hidden, PV exact, customer read-only, recruiting hidden
        assert ibo_sess.select("sales", columns="id", filters={"customer_id": f"eq.{cid}"}).data == []
        assert _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "4", month_prefix) == pytest.approx(pv_baseline)
        assert not ibo_sess.move_customer_card(cid, "on_ditto", raise_for_status=False).ok

        ibo_driver.open_pipeline(board="recruiting", person="4")
        assert ibo_driver.page.locator("main#main").get_by_text(cname).count() == 0
        ibo_driver.open_person(cid)
        assert cname in ibo_driver.page.locator("main#main").inner_text()
        ibo_driver.assert_healthy(check_overflow=True)

        # 4) Downline restores open defaults -> upline regains full coaching view & edit
        apprentice_sess.reset_upline_privacy()
        assert len(ibo_sess.select("sales", columns="id", filters={"customer_id": f"eq.{cid}"}).data) == 1
        ibo_driver.open_pipeline(board="recruiting", person="4")
        ibo_driver.page.locator("main#main").get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier4
@pytest.mark.feature("F14", "F9", "F10", "F11", "F12", "F4")
@pytest.mark.visual
def test_t4_04_leader_team_map_radial_pie_menu_coaching_walkthrough_journey(
    app_session: Any,
) -> None:
    """Journey 4 (dual-mode): Leader coaches downlines via Team Map radial pie menu -> Pipelines -> Hotspots -> Profile."""
    driver = app_session("leader", viewport="desktop")
    anita = get_persona("ibo")
    jamal = get_persona("apprentice")

    # 1) Team Map -> Anita -> Customer pipeline -> unconditional inline conversion Hotspots
    _open_mindmap_and_click_node(driver, anita.name)
    _pie_menu_action(driver, r"^Customer\s+pipeline$").first.click()
    driver.page.wait_for_url(re.compile(r"/pipeline\?.*board=customer.*person=2|/pipeline\?.*person=2.*board=customer"), timeout=10_000)
    driver.wait_app_ready()
    _wait_board_ready(driver.page)
    main = _main(driver.page)
    assert anita.name in main.inner_text()
    overlay = _open_hotspots(driver.page)
    driver.page.keyboard.press("Escape")
    overlay.wait_for(state="hidden", timeout=5_000)
    driver.assert_healthy(check_overflow=True)

    # 2) Team Map -> Jamal -> Recruiting pipeline -> verify Jamal's goal (12) strictly in scoped goal header
    _open_mindmap_and_click_node(driver, jamal.name)
    _pie_menu_action(driver, r"^Recruiting\s+pipeline$").first.click()
    driver.page.wait_for_url(re.compile(r"/pipeline\?.*board=recruiting.*person=4|/pipeline\?.*person=4.*board=recruiting"), timeout=10_000)
    driver.wait_app_ready()
    _wait_board_ready(driver.page)
    _assert_goal_in_header(driver.page, SEEDED_FIXTURES["team_goals"]["4"]["mg1_goal"])
    driver.assert_healthy(check_overflow=True)

    # 3) Team Map -> Jamal -> Profile -> verify /people/4 with <Sensitive> redaction
    _open_mindmap_and_click_node(driver, jamal.name)
    _pie_menu_action(driver, r"^Profile$").first.click()
    driver.page.wait_for_url(re.compile(r"/people/4(\?|$)"), timeout=10_000)
    driver.wait_app_ready()
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(["name"], forbidden_raw_values=[jamal.name, *SEEDED_SECRET_IDS])
    assert_page_brand_neutral(driver.page)


@pytest.mark.tier4
@pytest.mark.feature("F1", "F3", "F4", "F9", "F12")
@pytest.mark.mode("supabase")
def test_t4_05_prospect_to_registered_team_ibo_and_undo_registration_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Journey 5: Prospect progresses contact -> first_meeting -> first_plan -> registered -> Team -> Undo -> Contacts."""
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-j5-{unique_tag}"
    cname = f"NewBuilder {unique_tag}"
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=cname, biz_class="prospect", list_tier="A", rating="hot")
        ibo_sess.move_pipeline_card(cid, "contact")
        ibo_sess.move_pipeline_card(cid, "first_meeting")
        ibo_sess.move_pipeline_card(cid, "first_plan")
        ibo_sess.move_pipeline_card(cid, "registered")

        # Promoted to Tier-1 apprentice, unarchivable (23514), visible in /people?seg=team & absent from Contacts
        row = ibo_sess.select("people", columns="id,biz_class,owner_id", filters={"id": f"eq.{cid}"}).data[0]
        assert row["biz_class"] == "apprentice" and row["owner_id"] is None
        arch_fail = ibo_sess.archive_contact(cid, raise_for_status=False)
        assert not arch_fail.ok and arch_fail.error_code == "23514"

        driver = app_session("ibo", viewport="desktop")
        driver.open_people(seg="team")
        assert cname in driver.page.locator("main#main").inner_text()
        driver.open_people(seg="contacts")
        assert cname not in driver.page.locator("main#main").inner_text()

        # Undo registration within 1 hour -> returns cleanly to Tier-2 Contacts with owner_id='2'
        latest = ibo_sess.select(
            "pipeline_moves", columns="id", filters={"person_id": f"eq.{cid}"}, order="moved_at.desc", limit=1
        ).data[0]
        ibo_sess.delete("pipeline_moves", filters={"id": f"eq.{latest['id']}"})

        reverted = ibo_sess.select("people", columns="id,biz_class,owner_id", filters={"id": f"eq.{cid}"}).data[0]
        assert reverted["biz_class"] in ("prospect", "contact") and reverted["owner_id"] == "2"

        driver.open_people(seg="contacts")
        search = driver.page.locator("main#main").get_by_role("searchbox").or_(
            driver.page.locator("main#main input[type='search']")
        )
        search.first.fill(unique_tag)
        driver.page.locator("main#main").get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_healthy(check_overflow=True)
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier4
@pytest.mark.feature("F15", "F16", "F5")
@pytest.mark.mode("supabase")
def test_t4_06_member_feedback_submission_admin_triage_and_inbox_thread_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Journey 6: Apprentice sends feedback -> Leader blocked -> Admin triages & replies -> Apprentice replies in /inbox."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_id: str | None = None
    try:
        # 1) Apprentice submits feedback via FeedbackDialog
        appr_driver = app_session("apprentice", viewport="desktop")
        appr_driver.open_people(seg="contacts")
        appr_driver.page.locator("nav[aria-label='Main']:visible").get_by_role(
            "button", name=re.compile(r"^Feedback$", re.IGNORECASE)
        ).first.click()
        dlg = appr_driver.dialog(re.compile(r"Send feedback", re.IGNORECASE))
        dlg.wait_for(state="visible", timeout=10_000)
        assert dlg.get_by_role("link", name=re.compile(r"My feedback", re.IGNORECASE)).count() == 0
        dlg.get_by_label(re.compile(r"What would you like changed|Feedback", re.IGNORECASE)).first.fill(
            f"Journey feedback {unique_tag}"
        )
        dlg.get_by_role("button", name="Send", exact=True).click()
        appr_driver.wait_for_toast(r"Sent to the app team.*Inbox")

        # 2) Non-admin leader ('1') has no FeedbackInboxCard and cannot view report
        leader_driver = app_session("leader", viewport="desktop")
        leader_driver.open_settings()
        assert leader_driver.page.get_by_role("link", name=re.compile(r"Feedback inbox|My feedback", re.IGNORECASE)).count() == 0
        leader_driver.open_settings_feedback()
        assert unique_tag not in leader_driver.page.locator("main#main").inner_text()

        # 3) App admin ('800') triages in /settings/feedback & posts reply
        rows = admin_sess.select(
            "feedback",
            columns="id",
            filters={"message": f"ilike.*{unique_tag}*"},
            order="created_at.desc",
            limit=1,
        ).data
        assert rows
        fb_id = str(rows[0]["id"])

        admin_driver = app_session("admin", viewport="desktop")
        admin_driver.open_settings_feedback(feedback_id=fb_id)
        admin_driver.page.locator("main#main").get_by_text(unique_tag).first.wait_for(state="visible", timeout=10_000)

        admin_sess.update(
            "feedback",
            {"status": "planned", "outcome_reason": f"On roadmap {unique_tag}"},
            filters={"id": f"eq.{fb_id}"},
        )
        admin_sess.insert(
            "feedback_replies",
            {"feedback_id": fb_id, "body": f"Thanks, scheduled {unique_tag}"},
        )

        # 4) Apprentice unconditionally clicks unread feedback reply on Home InboxCard -> /inbox?feedback=<id> (ZERO fallback!)
        admin_reply_text = f"Thanks, scheduled {unique_tag}"
        appr_driver.goto("/")
        inbox_card = appr_driver.page.locator("ul[aria-label='Latest unread notifications']").first
        inbox_card.wait_for(state="visible", timeout=15_000)
        fb_row = inbox_card.locator("li").filter(has_text=admin_reply_text).first
        fb_row.wait_for(state="visible", timeout=10_000)
        fb_ctrl = fb_row.locator("a, button").first
        fb_ctrl.wait_for(state="visible", timeout=8_000)
        fb_ctrl.click()

        appr_driver.page.wait_for_url(re.compile(r"/inbox\b"), timeout=15_000)
        appr_driver.wait_app_ready()
        parsed_inbox = urlsplit(appr_driver.page.url)
        assert parsed_inbox.path.rstrip("/") == "/inbox"
        assert parse_qs(parsed_inbox.query).get("feedback") == [fb_id]

        thread = _locate_inbox_feedback_thread(appr_driver.page, admin_reply_text)
        reply_box = thread.locator("textarea:visible").last
        reply_box.wait_for(state="visible", timeout=8_000)
        reply_box.fill(f"Appreciate it {unique_tag}")
        send_btn = thread.get_by_role("button", name=re.compile(r"^(?:Send|Reply)\b", re.IGNORECASE)).last
        send_btn.wait_for(state="visible", timeout=8_000)
        send_btn.click()

        deadline = time.monotonic() + 6.0
        persisted = False
        while time.monotonic() < deadline:
            replies = admin_sess.select(
                "feedback_replies", columns="id,body", filters={"feedback_id": f"eq.{fb_id}"}
            ).data
            if any(f"Appreciate it {unique_tag}" in str(r.get("body") or "") for r in replies or []):
                persisted = True
                break
            time.sleep(0.15)
        assert persisted, "Member reply inside /inbox did not persist in feedback_replies."
        assert urlsplit(appr_driver.page.url).path.rstrip("/") == "/inbox"
        appr_driver.assert_healthy(check_overflow=True)

        # 5) Admin verifies member reply arrived in /settings/feedback
        admin_driver.open_settings_feedback(feedback_id=fb_id)
        admin_driver.page.locator("main#main").get_by_text(f"Appreciate it {unique_tag}").first.wait_for(
            state="visible", timeout=10_000
        )
        admin_driver.assert_healthy(check_overflow=True)
    finally:
        if fb_id:
            admin_sess.update("feedback", {"status": "done"}, filters={"id": f"eq.{fb_id}"}, raise_for_status=False)
            apprentice_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)
            admin_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)


@pytest.mark.tier4
@pytest.mark.feature("F16", "F3", "F4", "F9", "F12", "F13")
@pytest.mark.mobile
@pytest.mark.visual
def test_t4_07_new_apprentice_mobile_onboarding_and_theme_journey(
    app_session: Any,
) -> None:
    """Journey 7 (dual-mode): New apprentice ('700') on Mobile 375x812 across starter nav, Contacts, Profile, Pipeline, Inbox, themes."""
    driver = app_session("new_apprentice", viewport="mobile")
    driver.dismiss_apprentice_notice()

    # 1) Starter nav check (no Personal growth, no Your list, no Customers)
    nav_text = driver.page.locator("nav[aria-label='Main']:visible").inner_text()
    assert "personal growth" not in nav_text.lower()
    assert "your list" not in nav_text.lower()
    driver.assert_healthy(check_overflow=True)

    # 2) /people Contacts-only (sees Lena Duarte & Alex Romero, no Team tab)
    driver.open_people()
    main = _main(driver.page)
    assert "Lena Duarte" in main.inner_text()
    assert "Alex Romero" in main.inner_text()
    assert main.get_by_role("tab", name=re.compile(r"^Team", re.IGNORECASE)).count() == 0
    driver.assert_sensitive(["name"], forbidden_raw_values=["Lena Duarte", "Alex Romero", *SEEDED_SECRET_IDS])
    driver.assert_healthy(check_overflow=True)

    # 3) Profile /people/c11
    driver.open_person("c11")
    assert "Lena Duarte" in _main(driver.page).inner_text()
    driver.assert_healthy(check_overflow=True)

    # 4) Customer Pipeline -> Ready to revisit visible -> unconditional Mobile List switch
    driver.open_pipeline(board="customer")
    _wait_board_ready(driver.page)
    driver.dismiss_apprentice_notice()
    revisit_col = _revisit_column(driver.page)
    revisit_col.wait_for(state="visible", timeout=10_000)

    list_btn = _view_switch(driver.page, "list")
    list_btn.wait_for(state="visible", timeout=10_000)
    list_btn.click()
    driver.page.wait_for_timeout(250)
    driver.assert_healthy(check_overflow=True)

    # 5) Unlocked /inbox + Light/Dark/Glass sweep
    driver.open_inbox()
    assert driver.page.locator("main#main h1#locked-title").count() == 0
    for theme, glass in (("light", False), ("dark", False), ("dark", True)):
        driver.set_theme(theme, glass=glass)
        driver.assert_healthy(check_overflow=True)
    driver.set_theme("light", glass=False)
    assert_page_brand_neutral(driver.page)


@pytest.mark.tier4
@pytest.mark.feature("F9", "F10", "F11", "F12", "F13")
@pytest.mark.mode("supabase")
def test_t4_08_monthly_pipeline_review_goals_conversions_hotspots_and_outcomes_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Journey 8: Monthly review updating Team/Personal goals, inspecting Hotspots on both boards, UI Take off the board outcomes, List view."""
    ibo_sess = supabase_client.as_persona("ibo")
    orig_rows = ibo_sess.select(
        "pipeline_team_settings",
        columns="person_id,mg1_goal,personal_mg1_goal,customer_meeting_goal,personal_customer_meeting_goal",
        filters={"person_id": "eq.2"},
    ).data
    orig = orig_rows[0] if orig_rows else None
    c_ni = f"e2e-j8ni-{unique_tag}"
    c_dnc = f"e2e-j8dnc-{unique_tag}"
    n_ni = f"NotInt {unique_tag}"
    n_dnc = f"NoCall {unique_tag}"
    try:
        ibo_sess.upsert(
            "pipeline_team_settings",
            {
                "person_id": "2",
                "workspace_id": WORKSPACE_ID,
                "mg1_goal": 83,
                "personal_mg1_goal": 29,
                "customer_meeting_goal": 47,
                "personal_customer_meeting_goal": 19,
            },
            on_conflict="person_id",
        )
        _create_contact_rest(ibo_sess, person_id=c_ni, name=n_ni)
        _create_contact_rest(ibo_sess, person_id=c_dnc, name=n_dnc)
        ibo_sess.move_customer_card(c_ni, "contact")
        ibo_sess.move_customer_card(c_dnc, "contact")

        driver = app_session("ibo", viewport="desktop")
        # 1) Customer pipeline goals (Whole Team=47 vs Just You=19) strictly in scoped goal header + F11 Hotspots
        driver.open_pipeline(board="customer")
        _wait_board_ready(driver.page)
        whole_btn = _scope_switch(driver.page, "team")
        just_btn = _scope_switch(driver.page, "mine")
        whole_btn.wait_for(state="visible", timeout=10_000)
        just_btn.wait_for(state="visible", timeout=10_000)

        whole_btn.click()
        _assert_goal_in_header(driver.page, 47)

        cust_hotspots = _open_hotspots(driver.page)
        driver.page.keyboard.press("Escape")
        cust_hotspots.wait_for(state="hidden", timeout=5_000)

        just_btn.click()
        _assert_goal_in_header(driver.page, 19)

        # 2) Drive real UI "Take off the board" dialog: Not interested ("Never contact again") vs Do not contact
        dlg_ni = _open_take_off_board_dialog(driver.page, n_ni)
        _select_outcome(dlg_ni, re.compile(r"^Not\s+interested$", re.IGNORECASE))
        _select_never_contact_again(dlg_ni)
        _fill_revisit_note(dlg_ni, f"Keep as friend {unique_tag}")
        _confirm_take_off_board(dlg_ni)
        ni_card = _poll_card(
            ibo_sess,
            "customer_cards",
            "entry_id",
            c_ni,
            lambda r: r.get("column_id") == "not_interested" and r.get("revisit_at") is None,
        )
        assert ni_card["column_id"] == "not_interested"
        assert ni_card["revisit_at"] is None
        assert ni_card["revisit_note"] == f"Keep as friend {unique_tag}"

        dlg_dnc = _open_take_off_board_dialog(driver.page, n_dnc)
        _select_outcome(dlg_dnc, re.compile(r"^Do\s+not\s+contact$", re.IGNORECASE))
        assert dlg_dnc.locator("input[type='date']:visible").count() == 0
        _confirm_take_off_board(dlg_dnc)
        dnc_card = _poll_card(
            ibo_sess,
            "customer_cards",
            "entry_id",
            c_dnc,
            lambda r: r.get("column_id") == "do_not_contact" and r.get("revisit_at") is None,
        )
        assert dnc_card["column_id"] == "do_not_contact"
        assert dnc_card["revisit_at"] is None
        assert dnc_card["revisit_note"] is None

        # 3) Unconditionally verify neither Not interested (Never) nor Do not contact appears in Ready to revisit
        revisit_col = _revisit_column(driver.page)
        revisit_col.wait_for(state="visible", timeout=10_000)
        _expand_column(revisit_col)
        rt = revisit_col.inner_text()
        assert n_ni not in rt
        assert n_dnc not in rt

        # 4) Unconditionally switch to List view and verify both contacts visible cleanly
        list_btn = _view_switch(driver.page, "list")
        list_btn.wait_for(state="visible", timeout=10_000)
        list_btn.click()
        driver.page.wait_for_timeout(250)
        list_text = _main(driver.page).inner_text()
        assert n_ni in list_text
        assert n_dnc in list_text
        driver.assert_healthy(check_overflow=True)

        # 5) Recruiting pipeline: verify independent Team (83) / Personal (29) goals + F11 Hotspots
        driver.open_pipeline(board="recruiting")
        _wait_board_ready(driver.page)
        whole_btn.wait_for(state="visible", timeout=10_000)
        whole_btn.click()
        _assert_goal_in_header(driver.page, 83)
        just_btn.click()
        _assert_goal_in_header(driver.page, 29)
        rec_hotspots = _open_hotspots(driver.page)
        driver.page.keyboard.press("Escape")
        rec_hotspots.wait_for(state="hidden", timeout=5_000)
        driver.assert_healthy(check_overflow=True)
    finally:
        if orig is not None:
            ibo_sess.update(
                "pipeline_team_settings",
                {
                    "mg1_goal": orig["mg1_goal"],
                    "personal_mg1_goal": orig["personal_mg1_goal"],
                    "customer_meeting_goal": orig["customer_meeting_goal"],
                    "personal_customer_meeting_goal": orig["personal_customer_meeting_goal"],
                },
                filters={"person_id": "eq.2"},
                raise_for_status=False,
            )
        else:
            ibo_sess.delete("pipeline_team_settings", filters={"person_id": "eq.2"}, raise_for_status=False)
        _cleanup_person(ibo_sess, c_ni)
        _cleanup_person(ibo_sess, c_dnc)


@pytest.mark.tier4
@pytest.mark.feature("F3", "F4", "F9", "F12", "F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_t4_09_connected_agent_assisted_daily_workflow_and_disconnect_journey(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Journey 9: Connected agent runs daily MCP workflow -> verified across UI routes -> disconnected in Settings -> 401."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    label = f"Daily Agent {unique_tag}"
    handle = agent_client.pair_for_persona(ibo_sess, access="write", label=label)

    cname = f"AgentDaily {unique_tag}"
    created_id: str | None = None
    learning_id: str | None = None
    try:
        _mcp_ok(agent_client.mcp_call_tool(handle.connection_key, "whoami"), "whoami")
        added = _mcp_ok(
            agent_client.mcp_call_tool(handle.connection_key, "add_prospect", {"name": cname, "phone": "512-555-0144"}),
            "add_prospect",
        )
        created_id = _extract_id(added, "prospect", "person")
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "move_pipeline_card",
                {"person_id": created_id, "to_column": "first_meeting"},
            ),
            "move_pipeline_card",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {"person_id": created_id, "board": "recruiting", "title": f"Prep call {unique_tag}"},
            ),
            "add_card_task",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_note",
                {"person_id": created_id, "board": "recruiting", "body": f"Warm lead {unique_tag}"},
            ),
            "add_card_note",
        )
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "log_check_in",
                {"person_id": created_id, "note": f"Intro text {unique_tag}"},
            ),
            "log_check_in",
        )
        lrn = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "log_learning",
                {"kind": "pages", "title": f"Daily Read {unique_tag}", "amount": 15, "unit": "pages"},
            ),
            "log_learning",
        )
        learning_id = _extract_id(lrn, "entry")
        assert_no_secret_leak(ibo_sess.list_agent_audit(handle.connection_id, limit=30))

        # Verify all agent writes persisted visibly across UI routes
        driver = app_session("ibo", viewport="desktop")
        driver.open_people(seg="contacts")
        search = driver.page.locator("main#main").get_by_role("searchbox").or_(
            driver.page.locator("main#main input[type='search']")
        )
        search.first.fill(unique_tag)
        driver.page.locator("main#main").get_by_text(cname).first.wait_for(state="visible", timeout=10_000)

        driver.open_person(created_id)
        prof_text = driver.page.locator("main#main").inner_text()
        assert cname in prof_text
        assert f"Prep call {unique_tag}" in prof_text
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])

        driver.open_pipeline(board="recruiting")
        driver.page.locator("main#main").get_by_text(cname).first.wait_for(state="visible", timeout=10_000)

        # Disconnect in Settings UI and confirm immediate 401
        driver.open_settings()
        row_item = driver.page.locator("ul[aria-label='Connected agents'] li").filter(has_text=label).first
        row_item.wait_for(state="visible", timeout=15_000)
        row_item.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE)).first.click()
        confirm = driver.alert_dialog()
        confirm.wait_for(state="visible", timeout=10_000)
        confirm.get_by_role("button", name=re.compile(r"^Disconnect$", re.IGNORECASE)).click()
        row_item.wait_for(state="detached", timeout=15_000)

        assert agent_client.call_tool_http(handle.connection_key, "whoami").status == 401
        driver.assert_healthy(check_overflow=True)
    finally:
        if learning_id:
            ibo_sess.delete("learning", filters={"id": f"eq.{learning_id}"}, raise_for_status=False)
        _cleanup_person(ibo_sess, created_id)


@pytest.mark.tier4
@pytest.mark.feature("F3", "F4", "F9", "F11", "F12", "F14", "F16")
@pytest.mark.mobile
@pytest.mark.visual
def test_t4_10_desktop_to_mobile_multi_route_glass_theme_and_brand_neutral_journey(
    app_session: Any,
) -> None:
    """Journey 10 (dual-mode): Interactive 4-stage Desktop->Mobile workflow across People, Profile, Pipelines, CustomizeSteps, Hotspots, Team Map, Inbox & Settings."""
    anita = get_persona("ibo")
    hot_a_name = SEEDED_FIXTURES["pure_contacts"]["leader_hot"]["name"]  # Mia Parker (A, hot)
    warm_b_name = SEEDED_FIXTURES["pure_contacts"]["leader_warm"]["name"]  # Dana Lee (B, warm)
    expected_helper = "People below you see your stage names unless they set their own."
    removed_legacy = (
        "Click a stage name to rename it.",
        "Stages keep their order and meaning",
        "Steps between them are yours",
        "Hide your upline's steps",
    )

    # Stage 1: Desktop People (Contacts + A/Hot filters + Team switch) -> Unified Profile Details (no Joined)
    desktop = app_session("leader", viewport="desktop")
    desktop.open_people(seg="contacts")
    d_main = _main(desktop.page)
    contacts_text = d_main.inner_text()
    assert "Grace Lin" in contacts_text
    assert anita.name not in contacts_text
    assert "product status" not in contacts_text.lower()

    before_params = parse_qs(urlsplit(desktop.page.url).query)
    _select_filter_option(
        desktop.page,
        re.compile(r"list|tier|closeness", re.IGNORECASE),
        re.compile(r"^A(?:\s*[-–]?\s*list)?\b", re.IGNORECASE),
        direct_chip_re=re.compile(r"^A(?:\s*[-–]?\s*list)?$", re.IGNORECASE),
    )
    _select_filter_option(
        desktop.page,
        re.compile(r"heat|rating|warmth", re.IGNORECASE),
        re.compile(r"^Hot\b", re.IGNORECASE),
        direct_chip_re=re.compile(r"^Hot$", re.IGNORECASE),
    )
    _assert_filter_synced_to_url(desktop.page, before_params, context="A-list + Hot")
    d_main.get_by_text(hot_a_name).first.wait_for(state="visible", timeout=8_000)
    assert d_main.get_by_text(warm_b_name).count() == 0

    team_seg = _segment_control(d_main, re.compile(r"^Team(?:\s*\(IBOs?\))?\b", re.IGNORECASE)).first
    team_seg.wait_for(state="visible", timeout=10_000)
    team_seg.click()
    d_main.get_by_text(anita.name).first.wait_for(state="visible", timeout=10_000)
    assert d_main.get_by_text("Grace Lin").count() == 0
    desktop.assert_sensitive(("name",), forbidden_raw_values=(anita.name, *SEEDED_SECRET_IDS))

    desktop.open_person("c1")
    assert "Grace Lin" in _main(desktop.page).inner_text()
    desktop.assert_sensitive(("name",), forbidden_raw_values=("Grace Lin", *SEEDED_SECRET_IDS))
    _open_details_tab_and_assert_no_joined(desktop)
    desktop.assert_healthy(check_overflow=True)

    # Stage 2: Desktop Unified Pipelines -> CustomizeStepsDialog copy -> F11 Hotspots -> List/Board -> Themes
    desktop.open_pipeline(board="customer")
    _wait_board_ready(desktop.page)
    assert desktop.page.get_by_label("A leader's team").count() == 0
    assert _main(desktop.page).get_by_role("button", name=re.compile(r"^Add prospect$", re.IGNORECASE)).count() == 0
    assert _main(desktop.page).get_by_role("tab", name=re.compile(r"^Conversions$", re.IGNORECASE)).count() == 0

    cust_steps_btn = _main(desktop.page).get_by_role(
        "button", name=re.compile(r"Customize\s+(?:customer\s+)?steps|^Steps$", re.IGNORECASE)
    ).first
    cust_steps_btn.wait_for(state="visible", timeout=10_000)
    cust_steps_btn.click()
    steps_dlg = desktop.dialog(re.compile(r"Customize.*steps", re.IGNORECASE)).first
    steps_dlg.wait_for(state="visible", timeout=10_000)
    steps_text = steps_dlg.inner_text()
    assert steps_text.count(expected_helper) == 1
    for legacy in removed_legacy:
        assert legacy not in steps_text
    desktop.page.keyboard.press("Escape")
    steps_dlg.wait_for(state="hidden", timeout=8_000)

    hotspots = _open_hotspots(desktop.page)
    desktop.page.keyboard.press("Escape")
    hotspots.wait_for(state="hidden", timeout=5_000)

    list_toggle = _view_switch(desktop.page, "list")
    list_toggle.wait_for(state="visible", timeout=10_000)
    list_toggle.click()
    _main(desktop.page).get_by_text("Grace Lin").first.wait_for(state="visible", timeout=10_000)

    rec_switch = _board_switch(desktop.page, "recruiting")
    rec_switch.wait_for(state="visible", timeout=10_000)
    rec_switch.click()
    board_toggle = _view_switch(desktop.page, "board")
    board_toggle.wait_for(state="visible", timeout=10_000)
    board_toggle.click()
    _revisit_column(desktop.page).wait_for(state="visible", timeout=10_000)

    for theme, glass in (("light", False), ("dark", False), ("light", True), ("dark", True)):
        desktop.set_theme(theme, glass=glass)
        _assert_no_raw_inline_colors(desktop.page, "main#main")
        desktop.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(desktop.page)
    desktop.set_theme("light", glass=False)

    # Stage 3: Desktop Team Map Radial Pie Menu (Escape + outside-click dismiss + Profile deep-link)
    _open_mindmap_and_click_node(desktop, anita.name)
    profile_slice = _pie_menu_action(desktop, r"^Profile$")
    customer_slice = _pie_menu_action(desktop, r"^Customer\s+pipeline$")
    recruiting_slice = _pie_menu_action(desktop, r"^Recruiting\s+pipeline$")
    profile_slice.first.wait_for(state="visible", timeout=10_000)
    customer_slice.first.wait_for(state="visible", timeout=10_000)
    recruiting_slice.first.wait_for(state="visible", timeout=10_000)

    desktop.page.keyboard.press("Escape")
    profile_slice.first.wait_for(state="hidden", timeout=5_000)

    _open_mindmap_and_click_node(desktop, anita.name)
    profile_slice.first.wait_for(state="visible", timeout=10_000)
    cx, cy = _find_empty_canvas_point(desktop.page)
    desktop.page.mouse.click(cx, cy)
    profile_slice.first.wait_for(state="hidden", timeout=5_000)

    _open_mindmap_and_click_node(desktop, anita.name)
    profile_slice.first.wait_for(state="visible", timeout=10_000)
    profile_slice.first.click()
    desktop.page.wait_for_url(re.compile(r"/people/2(\?|$)"), timeout=10_000)
    desktop.wait_app_ready()
    desktop.assert_sensitive(("name",), forbidden_raw_values=(anita.name, *SEEDED_SECRET_IDS))
    desktop.assert_healthy(check_overflow=True)

    # Stage 4: Mobile 375x812 Cross-Device Continuation (Inbox, Settings, People, Pipeline List/Board, Themes)
    mobile = app_session("leader", viewport="mobile")
    mobile.open_inbox()
    mobile.assert_healthy(check_overflow=True)
    mobile.assert_sensitive((), forbidden_raw_values=("Maria Reyes", *SEEDED_SECRET_IDS))

    mobile.open_settings()
    _main(mobile.page).get_by_role(
        "heading", name=re.compile(r"Settings|Appearance|AI agents|Account|Your profile|Team", re.IGNORECASE)
    ).first.wait_for(state="visible", timeout=15_000)
    assert (
        mobile.page.locator("main#main")
        .get_by_role("link", name=re.compile(r"Feedback inbox|My feedback", re.IGNORECASE))
        .count()
        == 0
    )
    mobile.assert_healthy(check_overflow=True)
    mobile.assert_sensitive((), forbidden_raw_values=("Maria Reyes", *SEEDED_SECRET_IDS))

    mobile.open_people(seg="contacts")
    mobile.assert_sensitive(("name",), forbidden_raw_values=("Grace Lin", *SEEDED_SECRET_IDS))
    mobile.assert_healthy(check_overflow=True)

    mobile.open_pipeline(board="customer")
    _wait_board_ready(mobile.page)
    mob_list = _view_switch(mobile.page, "list")
    mob_list.wait_for(state="visible", timeout=10_000)
    mob_list.click()
    mobile.page.wait_for_timeout(200)
    mobile.assert_healthy(check_overflow=True)

    mob_board = _view_switch(mobile.page, "board")
    mob_board.wait_for(state="visible", timeout=10_000)
    mob_board.click()
    mobile.page.wait_for_timeout(200)
    for theme, glass in (("light", False), ("dark", False), ("dark", True)):
        mobile.set_theme(theme, glass=glass)
        mobile.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(mobile.page)
    mobile.set_theme("light", glass=False)
