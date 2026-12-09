"""Opaque-box Tier 3 Pairwise Cross-Feature E2E tests (F1-F17, 26 tests).

Covers all major pairwise interactions across unified contacts, contact archive,
upline privacy & totals-only Growth Path PV, unified dual pipelines, adaptive
team/personal goals, inline milestone conversions & hotspots, revisit timers &
Do Not Contact, CustomizeStepsDialog stage rename & downline inheritance, heat
glow token styling & Hot->Warm->Cold sort order, Team Map 3-option animated
radial pie menu, admin-only feedback with inline regular Inbox reply threads
(Desktop & Mobile), progressive unlocks, crossline isolation, connected agent
privacy/tasks, mobile 375x812 overflow, themes/glass, and <Sensitive>.

Six tests are dual-mode (unmarked, zero eager supabase_client fixture) so
``--tier 3 --mode local`` collects 6 UI tests; twenty tests are
``@pytest.mark.mode("supabase")`` for server RLS / RPC / agent parity.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers.agent_client import AgentClient, McpResult, assert_no_secret_leak
from helpers.app_driver import AppDriver
from helpers.brand_guard import assert_page_brand_neutral
from helpers.config import E2EConfig
from helpers.personas import (
    SEEDED_FIXTURES,
    SEEDED_SECRET_IDS,
    WORKSPACE_ID,
    get_persona,
)
from helpers.supabase_opaque import SupabaseOpaqueClient, SupabaseSession

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

# ---------------------------------------------------------------------------
# Opaque-box UI & API helpers (zero src/ imports, zero silent skips)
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

_COLUMN_LABEL_MAP: dict[str, tuple[str, str]] = {
    "not_contacted": ("Not contacted yet", r"Not\s+contacted\s+yet"),
    "not_now": ("Not now", r"Not\s+now"),
    "referral_source": ("Referral source", r"Referral\s+source"),
    "not_interested": ("Not interested", r"Not\s+interested"),
    "do_not_contact": ("Do not contact", r"Do\s+not\s+contact"),
}


def _main(page: Page) -> Locator:
    return page.locator("main#main")


def _segment_control(root: Locator, pattern: re.Pattern[str]) -> Locator:
    return (
        root.get_by_role("tab", name=pattern)
        .or_(root.get_by_role("radio", name=pattern))
        .or_(root.get_by_role("button", name=pattern))
    )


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
            "Start local Agent Edge Function with AGENT_DB_URL before running @pytest.mark.agent tests."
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
        for key in (*nested_keys, "person", "task", "prospect", "customer"):
            sub = payload.get(key)
            if isinstance(sub, dict) and sub.get("id"):
                return str(sub["id"])
    raise AssertionError(f"Unable to extract id from {payload!r}")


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
    list_tier: str = "A",
    rating: str = "warm",
    email: str | None = None,
    location: str = "Austin, TX",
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
        "location": location,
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


# ---------------------------------------------------------------------------
# Team Map (/mindmap) helpers — locate strictly by accessible group name
# ---------------------------------------------------------------------------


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
    """Open /mindmap, locate person strictly by accessible group name, and click card body."""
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
    """Locate a pie menu slice strictly outside <nav> and [role='tooltip']."""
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
    """Compute a point inside /mindmap canvas avoiding nodes, toolbars, menus, and buttons."""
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


# ---------------------------------------------------------------------------
# Settings UplinePrivacyCard helper (strict axis scoping, zero fallback)
# ---------------------------------------------------------------------------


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


def _set_privacy_in_settings_ui(
    driver: AppDriver,
    *,
    axis: Literal["Contacts", "Sales", "Recruiting"],
    option_label: str,
    session: SupabaseSession,
    expected_column: str,
    expected_value: str,
) -> None:
    """Toggle a single axis of Settings UplinePrivacyCard and poll UI active state + Postgres commit."""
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


# ---------------------------------------------------------------------------
# People List, Quick Add, Profile Details & Filter helpers (zero silent skips)
# ---------------------------------------------------------------------------


def _select_form_choice_required(
    container: Locator,
    page: Page,
    *,
    button_re: re.Pattern[str],
    field_re: re.Pattern[str],
    option_re: re.Pattern[str],
    field_desc: str,
) -> None:
    """Select a required form choice via button/radio, native <select>, or Radix combobox (zero silent skip)."""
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
    tier: str = "A",
    heat: str = "Hot",
    how_known: str | None = None,
) -> None:
    """Create a contact via /people Add dialog with unconditional Email, Tier, and Heat selection."""
    main = _main(driver.page)
    add_btn = main.get_by_role("button", name=re.compile(r"^(?:Add|New)\s+(?:contact|person)$", re.IGNORECASE))
    add_btn.first.wait_for(state="visible", timeout=15_000)
    add_btn.first.click()

    dlg = driver.dialog().first
    dlg.wait_for(state="visible", timeout=10_000)

    # Ensure Contact type is selected if the dialog offers a Contact vs Team toggle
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

    if how_known is not None:
        hk_field = dlg.get_by_label(re.compile(r"how\s+(?:known|you\s+know)", re.IGNORECASE)).first
        hk_field.wait_for(state="visible", timeout=8_000)
        hk_field.fill(how_known)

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

    submit_btn = dlg.get_by_role("button", name=re.compile(r"^(?:Add(?:\s+(?:contact|person))?|Save|Create)$", re.IGNORECASE))
    submit_btn.last.wait_for(state="visible", timeout=8_000)
    submit_btn.last.click()
    dlg.wait_for(state="hidden", timeout=10_000)


def _open_details_tab_and_assert_no_joined(driver: AppDriver) -> None:
    """Unconditionally open Profile Details -> Edit and verify manual Joined date is absent."""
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
    """Locate the semantic row container for person_name (NEVER outer wrapper <div>)."""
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
    """Select a filter option via direct toggle chip, native <select>, Radix Select, or DropdownMenu."""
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
    """Switch /people Contacts between active view and Archived view (zero silent skip)."""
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


# ---------------------------------------------------------------------------
# Pipeline Goal Header, Hotspots, Columns, '+' Picker & Take-Off-Board helpers
# ---------------------------------------------------------------------------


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
    """Locate the scoped adaptive top goal header container inside main#main (NEVER returns main#main)."""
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
    """Poll the scoped adaptive goal header until expected target is rendered."""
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
    """Unconditionally click an inline conversion % chip or Hotspots trigger and verify open overlay."""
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


def _column_by_key(page: Page, col_key: str) -> Locator:
    main = _main(page)
    if col_key == "revisit":
        return _revisit_column(page)
    by_attr = main.locator(f"[data-drop-column='{col_key}'], [data-column='{col_key}']")
    if by_attr.count() > 0:
        return by_attr.first
    if col_key in _COLUMN_LABEL_MAP:
        human_label, label_re = _COLUMN_LABEL_MAP[col_key]
        aria_match = main.locator(f"[aria-label^='{human_label}' i]")
        if aria_match.count() > 0:
            return aria_match.first
        other_cols = page.locator(f"[data-drop-column]:not([data-drop-column='{col_key}'])")
        candidates = (
            main.locator("section, div")
            .filter(has_text=re.compile(label_re, re.IGNORECASE))
            .filter(has_not=other_cols)
        )
        for idx in range(candidates.count() - 1, -1, -1):
            cand = candidates.nth(idx)
            if not cand.is_visible():
                continue
            box = cand.bounding_box()
            if (box and box["height"] >= 100) or cand.locator("button, li, article").count() > 0:
                return cand
    return by_attr.first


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


def _column_plus_button(col: Locator) -> Locator:
    return col.get_by_role(
        "button",
        name=re.compile(r"^\s*\+\s*$|\b(?:add|place)\b", re.IGNORECASE),
    ).filter(has_not_text=re.compile(r"^\s*\+\d+\s+more\s*$", re.IGNORECASE))


def _card_in_column(col: Locator, person_name: str) -> Locator:
    _expand_column(col)
    return col.locator("button, a, li, article, [role='button'], div").filter(has_text=person_name).last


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


def _fill_revisit_date(dialog: Locator, iso_date: str) -> None:
    date_input = dialog.locator("input[type='date']")
    if date_input.count() == 0 or not date_input.first.is_visible():
        custom_btn = dialog.get_by_role(
            "button", name=re.compile(r"custom|pick\s+a?\s*date|specific\s+date", re.IGNORECASE)
        ).or_(dialog.get_by_role("radio", name=re.compile(r"custom|pick\s+a?\s*date", re.IGNORECASE)))
        if custom_btn.count() > 0 and custom_btn.first.is_visible():
            custom_btn.first.click()
            dialog.page.wait_for_timeout(120)
    date_input.first.wait_for(state="visible", timeout=6_000)
    date_input.first.fill(iso_date)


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


def _card_heat_signature(card: Locator) -> dict[str, Any]:
    return card.evaluate(
        """(el) => {
            const col = el.closest("[data-drop-column]");
            let root = el.closest("[data-card-id], [data-heat], [data-rating], article, li");
            if (root && col && (!col.contains(root) || root === col)) {
                root = null;
            }
            if (!root) {
                const dragEl = el.closest("[draggable='true']");
                if (
                    dragEl
                    && dragEl !== el
                    && dragEl.tagName !== "BUTTON"
                    && (!col || (col.contains(dragEl) && dragEl !== col))
                ) {
                    root = dragEl;
                }
            }
            if (!root) {
                let cur = el;
                if (col && col.contains(cur)) {
                    while (
                        cur.parentElement
                        && cur.parentElement !== col
                        && cur.parentElement.querySelectorAll('[data-sensitive="name"]').length <= 1
                    ) {
                        cur = cur.parentElement;
                    }
                    root = cur;
                } else {
                    root = el;
                }
            }
            const s = window.getComputedStyle(root);
            const childVisuals = Array.from(root.querySelectorAll("span, div, svg"))
                .filter((n) => !n.hasAttribute("data-sensitive"))
                .map((n) => {
                    const cs = window.getComputedStyle(n);
                    return `${cs.backgroundColor}|${cs.borderColor}|${cs.boxShadow}|${cs.color}`;
                })
                .slice(0, 40);
            const badgeTexts = Array.from(root.querySelectorAll("span, div"))
                .filter((n) => !n.hasAttribute("data-sensitive") && n.children.length === 0)
                .map((n) => (n.textContent || "").trim())
                .filter((t) => /^(?:hot|warm|cold)$/i.test(t));
            return {
                boxShadow: s.boxShadow,
                borderColor: s.borderColor,
                borderLeftColor: s.borderLeftColor,
                backgroundColor: s.backgroundColor,
                backgroundImage: s.backgroundImage,
                outlineColor: s.outlineColor,
                dataHeat: root.getAttribute("data-heat") || root.getAttribute("data-rating") || "",
                childVisuals,
                badgeTexts,
            };
        }"""
    )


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


# ===========================================================================
# TIER 3 PAIRWISE TESTS (26 tests; 6 dual-mode unmarked + 20 supabase-only)
# ===========================================================================


@pytest.mark.tier3
@pytest.mark.feature("F1", "F3", "F4")
@pytest.mark.visual
def test_t3_01_unified_contact_dual_track_people_list_and_profile_sync(
    e2e_config: E2EConfig,
    app_session: Any,
    request: pytest.FixtureRequest,
    unique_tag: str,
) -> None:
    """Dual-mode: unified contact created in /people renders single row, A/Hot filters, and unified /people/$id."""
    contact_name = f"Unified Sync {unique_tag}"
    contact_email = f"sync-{unique_tag}@example.com"
    driver = app_session("ibo", viewport="desktop")
    sb: SupabaseOpaqueClient | None = (
        request.getfixturevalue("supabase_client") if e2e_config.mode == "supabase" else None
    )

    def _cleanup_created() -> None:
        if sb is not None:
            ibo_sess = sb.as_persona("ibo")
            rows = ibo_sess.select(
                "people",
                columns="id",
                filters={"name": f"eq.{contact_name}"},
                raise_for_status=False,
            ).data
            for row in rows or []:
                _cleanup_person(ibo_sess, str(row["id"]))

    driver.add_cleanup(_cleanup_created)

    driver.open_people(seg="contacts")
    main = _main(driver.page)
    assert "product status" not in main.inner_text().lower()

    _quick_add_contact_ui(driver, name=contact_name, email=contact_email, tier="A", heat="Hot")

    if sb is not None:
        ibo_sess = sb.as_persona("ibo")
        db_rows: list[dict[str, Any]] = []
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            db_rows = (
                ibo_sess.select(
                    "people",
                    columns="id,list_tier,rating,email",
                    filters={"name": f"eq.{contact_name}"},
                ).data
                or []
            )
            if len(db_rows) == 1:
                break
            time.sleep(0.15)
        assert len(db_rows) == 1, f"Expected quick-added contact {contact_name!r} to persist in people; got {db_rows!r}"
        assert db_rows[0]["list_tier"] == "A"
        assert db_rows[0]["rating"] == "hot"
        assert db_rows[0]["email"] == contact_email

    search = main.get_by_role("searchbox").or_(main.locator("input[type='search']"))
    search.first.wait_for(state="visible", timeout=10_000)
    search.first.fill(unique_tag)
    driver.page.wait_for_timeout(300)

    matches = main.get_by_text(contact_name)
    matches.first.wait_for(state="visible", timeout=10_000)
    assert matches.count() == 1, "Unified contact must appear as exactly 1 row (zero duplicates)."

    row_text = _find_person_row(driver.page, contact_name).inner_text()
    assert re.search(r"\bHot\b", row_text, re.IGNORECASE)
    assert re.search(r"\bA(?:\s*[-–]?\s*list)?\b", row_text, re.IGNORECASE)

    # Apply /people?seg=contacts A-list and Hot filters and confirm non-vacuous URL sync
    before_params = parse_qs(urlsplit(driver.page.url).query)
    _select_filter_option(
        driver.page,
        re.compile(r"list|tier|closeness", re.IGNORECASE),
        re.compile(r"^A(?:\s*[-–]?\s*list)?\b", re.IGNORECASE),
        direct_chip_re=re.compile(r"^A(?:\s*[-–]?\s*list)?$", re.IGNORECASE),
    )
    _select_filter_option(
        driver.page,
        re.compile(r"heat|rating|warmth", re.IGNORECASE),
        re.compile(r"^Hot\b", re.IGNORECASE),
        direct_chip_re=re.compile(r"^Hot$", re.IGNORECASE),
    )
    _assert_filter_synced_to_url(driver.page, before_params, context="A-list + Hot")
    main.get_by_text(contact_name).first.wait_for(state="visible", timeout=8_000)

    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(["name"], forbidden_raw_values=[contact_name, *SEEDED_SECRET_IDS])
    assert_page_brand_neutral(driver.page)

    # Open profile and unconditionally verify DetailsTab omits manual Joined date
    main.get_by_text(contact_name).first.click()
    driver.page.wait_for_url(re.compile(r"/people/"), timeout=10_000)
    driver.wait_app_ready()
    assert contact_name in _main(driver.page).inner_text()

    _open_details_tab_and_assert_no_joined(driver)

    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(["name"], forbidden_raw_values=[contact_name, contact_email, *SEEDED_SECRET_IDS])


@pytest.mark.tier3
@pytest.mark.feature("F1", "F5", "F9", "F12")
@pytest.mark.mode("supabase")
def test_t3_02_archive_contact_removes_from_both_pipelines_and_plus_picker_then_restore(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Archiving a dual-board contact hides it from active /people, both pipelines, Ready to revisit, and + picker."""
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-t302-{unique_tag}"
    cname = f"ArchDual {unique_tag}"
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=cname, biz_class="contact", list_tier="A", rating="hot")
        ibo_sess.move_customer_card(cid, "first_meeting")
        ibo_sess.move_pipeline_card(
            cid,
            "not_now",
            revisit_at=date.today().isoformat(),
            revisit_note=f"Due today {unique_tag}",
        )

        # Archive contact
        ibo_sess.archive_contact(cid)

        driver = app_session("ibo", viewport="desktop")
        # Excluded from active /people?seg=contacts
        driver.open_people(seg="contacts")
        main = driver.page.locator("main#main")
        search = main.get_by_role("searchbox").or_(main.locator("input[type='search']"))
        search.first.fill(unique_tag)
        driver.page.wait_for_timeout(300)
        assert main.get_by_text(cname).count() == 0

        # Excluded from Customer Pipeline & Recruiting Pipeline (including Ready to revisit & per-column + picker)
        for board in ("customer", "recruiting"):
            driver.open_pipeline(board=board)
            _wait_board_ready(driver.page)
            assert _main(driver.page).get_by_text(cname).count() == 0
            contact_col = _column_by_key(driver.page, "contact")
            contact_col.wait_for(state="visible", timeout=10_000)
            plus_btn = _column_plus_button(contact_col).first
            plus_btn.wait_for(state="visible", timeout=10_000)
            plus_btn.click()
            picker = _wait_visible_overlay(driver.page, timeout_ms=10_000)
            picker_search = picker.locator("input[type='search'], input[type='text'], input[placeholder*='search' i]")
            if picker_search.count() > 0 and picker_search.first.is_visible():
                picker_search.first.fill(unique_tag)
                driver.page.wait_for_timeout(150)
            assert cname not in picker.inner_text()
            assert picker.get_by_text(cname).count() == 0
            driver.page.keyboard.press("Escape")
            picker.wait_for(state="hidden", timeout=5_000)

        # Visible in /people Archived view and restorable
        driver.open_people(seg="contacts")
        _set_people_archived_view(driver.page, show_archived=True)
        main.get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])

        # Restore and confirm reappearance on active pipelines
        ibo_sess.restore_contact(cid)
        driver.open_pipeline(board="customer")
        _main(driver.page).get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_healthy(check_overflow=True)
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier3
@pytest.mark.feature("F1", "F4", "F7")
@pytest.mark.mode("supabase")
def test_t3_03_archive_contact_preserves_sales_ltv_and_growth_path_pv(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Archiving a customer preserves sales rows, profile LTV ($225), and exact Growth Path PV for self & upline."""
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")
    cid = f"e2e-t303-{unique_tag}"
    cname = f"PVPreserve {unique_tag}"
    month_prefix = date.today().strftime("%Y-%m")
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=cname, biz_class="customer")
        ibo_sess.insert(
            "sales",
            [
                {
                    "id": f"e2e-s1-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": cid,
                    "product": f"Pack A {unique_tag}",
                    "date": date.today().isoformat(),
                    "amount": 135,
                    "pv": 45,
                    "person_id": "2",
                },
                {
                    "id": f"e2e-s2-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": cid,
                    "product": f"Pack B {unique_tag}",
                    "date": date.today().isoformat(),
                    "amount": 90,
                    "pv": 30,
                    "person_id": "2",
                },
            ],
        )

        ibo_pv_before = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix)
        leader_pv_before = _month_pv_for(leader_sess.downline_monthly_sales_totals(), "2", month_prefix)

        ibo_sess.archive_contact(cid)

        # Sales rows remain untouched and exact PV persists for BOTH ibo ("2") and leader ("1")
        sales = ibo_sess.select("sales", columns="id,pv,amount", filters={"customer_id": f"eq.{cid}"}).data
        assert len(sales) == 2
        assert sum(float(s["pv"]) for s in sales) == pytest.approx(75.0)
        assert _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "2", month_prefix) == pytest.approx(
            ibo_pv_before
        )
        assert _month_pv_for(leader_sess.downline_monthly_sales_totals(), "2", month_prefix) == pytest.approx(
            leader_pv_before
        )

        # Profile still displays $225 LTV cleanly
        driver = app_session("ibo", viewport="desktop")
        driver.open_person(cid)
        text = driver.page.locator("main#main").inner_text()
        assert cname in text
        assert "225" in text
        driver.assert_healthy(check_overflow=True)
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier3
@pytest.mark.feature("F6", "F7", "F8")
@pytest.mark.mode("supabase")
def test_t3_04_upline_privacy_totals_only_with_archived_contact_sales_pv_exact(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """sales_access='totals_only' + archived contact hides granular sales rows while keeping exact upline PV."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")
    cid = f"e2e-t304-{unique_tag}"
    month_prefix = date.today().strftime("%Y-%m")
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        ibo_base = _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "4", month_prefix)
        leader_base = _month_pv_for(leader_sess.downline_monthly_sales_totals(), "4", month_prefix)

        _create_contact_rest(apprentice_sess, person_id=cid, name=f"TotalsArch {unique_tag}", biz_class="customer")
        apprentice_sess.insert(
            "sales",
            {
                "id": f"e2e-s304-{unique_tag}",
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Monthly Kit {unique_tag}",
                "date": date.today().isoformat(),
                "amount": 165,
                "pv": 55,
                "person_id": "4",
            },
        )
        apprentice_sess.archive_contact(cid)
        apprentice_sess.set_upline_privacy(
            contacts_access="edit",
            sales_access="totals_only",
            recruiting_access="edit",
        )

        # Granular sales hidden from both uplines
        assert ibo_sess.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
        assert leader_sess.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []

        # Aggregate PV still reflects the exact +55 PV for BOTH uplines
        assert _month_pv_for(ibo_sess.downline_monthly_sales_totals(), "4", month_prefix) == pytest.approx(
            ibo_base + 55.0
        )
        assert _month_pv_for(leader_sess.downline_monthly_sales_totals(), "4", month_prefix) == pytest.approx(
            leader_base + 55.0
        )
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess, leader_sess))


@pytest.mark.tier3
@pytest.mark.feature("F6", "F3", "F4", "F8")
@pytest.mark.mode("supabase")
def test_t3_05_upline_privacy_contacts_view_and_private_enforced_on_people_and_profile(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Settings UplinePrivacyCard contacts_access=view blocks upline edits; private hides contact completely."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-t305-{unique_tag}"
    cname = f"PrivContact {unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=cname, biz_class="contact")

        appr_driver = app_session("apprentice", viewport="desktop")
        ibo_driver = app_session("ibo", viewport="desktop")

        # Switch Contacts to View only in Settings UplinePrivacyCard
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Contacts",
            option_label="View only",
            session=apprentice_sess,
            expected_column="contacts_access",
            expected_value="view",
        )
        appr_driver.assert_healthy(check_overflow=True)

        # Upline can still view profile, but REST update & archive fail RLS
        ibo_driver.open_person(cid)
        assert cname in ibo_driver.page.locator("main#main").inner_text()
        upd_resp = ibo_sess.update(
            "people",
            {"location": "Blocked Edit"},
            filters={"id": f"eq.{cid}"},
            raise_for_status=False,
        )
        assert (not upd_resp.ok) or upd_resp.data == []
        arch_resp = ibo_sess.archive_contact(cid, raise_for_status=False)
        assert (not arch_resp.ok) or arch_resp.data == []
        assert apprentice_sess.select("people", columns="id,archived_at", filters={"id": f"eq.{cid}"}).data[0]["archived_at"] is None

        # Switch Contacts to Private in Settings UplinePrivacyCard
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Contacts",
            option_label="Private",
            session=apprentice_sess,
            expected_column="contacts_access",
            expected_value="private",
        )
        assert ibo_sess.select("people", columns="id", filters={"id": f"eq.{cid}"}).data == []

        ibo_driver.open_people(seg="contacts")
        assert ibo_driver.page.locator("main#main").get_by_text(cname).count() == 0
        ibo_driver.assert_healthy(check_overflow=True)
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier3
@pytest.mark.feature("F6", "F9", "F12", "F13")
@pytest.mark.mode("supabase")
def test_t3_06_dual_board_privacy_isolation_contacts_vs_recruiting_independent(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """contacts_access and recruiting_access enforce independent dual-board isolation for one unified contact."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-t306-{unique_tag}"
    cname = f"DualIso {unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=cname, biz_class="customer")
        apprentice_sess.move_customer_card(cid, "first_meeting")
        apprentice_sess.move_pipeline_card(cid, "first_meeting")

        # Case A: contacts=private, recruiting=edit
        apprentice_sess.set_upline_privacy(
            contacts_access="private",
            sales_access="detailed",
            recruiting_access="edit",
        )
        assert ibo_sess.select("customer_cards", columns="entry_id", filters={"entry_id": f"eq.{cid}"}).data == []
        blocked_cust = ibo_sess.move_customer_card(cid, "first_sale", raise_for_status=False)
        assert not blocked_cust.ok

        # Recruiting move succeeds
        ok_rec = ibo_sess.move_pipeline_card(cid, "first_plan", raise_for_status=False)
        assert ok_rec.ok

        ibo_driver = app_session("ibo", viewport="desktop")
        ibo_driver.open_pipeline(board="customer", person="4")
        assert ibo_driver.page.locator("main#main").get_by_text(cname).count() == 0

        # Case B: contacts=edit, recruiting=private
        apprentice_sess.set_upline_privacy(
            contacts_access="edit",
            sales_access="detailed",
            recruiting_access="private",
        )
        assert ibo_sess.select("pipeline_cards", columns="person_id", filters={"person_id": f"eq.{cid}"}).data == []
        blocked_rec = ibo_sess.move_pipeline_card(cid, "first_meeting", raise_for_status=False)
        assert not blocked_rec.ok

        ok_cust = ibo_sess.move_customer_card(cid, "first_sale", raise_for_status=False)
        assert ok_cust.ok

        ibo_driver.open_pipeline(board="recruiting", person="4")
        assert ibo_driver.page.locator("main#main").get_by_text(cname).count() == 0
        ibo_driver.assert_healthy(check_overflow=True)
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier3
@pytest.mark.feature("F1", "F3", "F9", "F12")
@pytest.mark.mode("supabase")
def test_t3_07_team_registration_promotion_and_undo_registration_returns_to_contacts(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Promoting a contact to Registered moves them to Team (unarchivable 23514); Undo returns them to Contacts."""
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-t307-{unique_tag}"
    cname = f"PromoUndo {unique_tag}"
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=cname, biz_class="prospect")
        ibo_sess.move_pipeline_card(cid, "registered")

        promoted = ibo_sess.select(
            "people",
            columns="id,biz_class,owner_id,sponsor_id,business_start_date",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert promoted["biz_class"] == "apprentice"
        assert promoted["owner_id"] is None
        assert promoted["sponsor_id"] == "2"

        # Archiving a registered team member is forbidden by DB check constraint (23514)
        arch_team = ibo_sess.archive_contact(cid, raise_for_status=False)
        assert not arch_team.ok and arch_team.error_code == "23514"

        driver = app_session("ibo", viewport="desktop")
        driver.open_people(seg="team")
        assert cname in driver.page.locator("main#main").inner_text()

        # Undo registration within 1 hour by deleting latest pipeline_moves row
        latest_move = ibo_sess.select(
            "pipeline_moves",
            columns="id",
            filters={"person_id": f"eq.{cid}"},
            order="moved_at.desc",
            limit=1,
        ).data[0]
        ibo_sess.delete("pipeline_moves", filters={"id": f"eq.{latest_move['id']}"})

        returned = ibo_sess.select(
            "people",
            columns="id,biz_class,owner_id,business_start_date",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert returned["biz_class"] in ("prospect", "contact")
        assert returned["owner_id"] == "2"
        assert returned["business_start_date"] is None

        driver.open_people(seg="contacts")
        search = driver.page.locator("main#main").get_by_role("searchbox").or_(
            driver.page.locator("main#main input[type='search']")
        )
        search.first.fill(unique_tag)
        driver.page.locator("main#main").get_by_text(cname).first.wait_for(state="visible", timeout=10_000)
        driver.assert_healthy(check_overflow=True)
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier3
@pytest.mark.feature("F9", "F10", "F14")
@pytest.mark.visual
def test_t3_08_team_map_pie_menu_deep_links_downline_pipelines_and_adaptive_goals(
    app_session: Any,
) -> None:
    """Dual-mode: Team Map 3-slice pie menu deep-links to Jamal's Customer & Recruiting pipelines with downline goals."""
    driver = app_session("leader", viewport="desktop")
    jamal = get_persona("apprentice")

    # 1) Pie menu -> Customer pipeline for Jamal ("4", goal=6)
    _open_mindmap_and_click_node(driver, jamal.name)
    cust_slice = _pie_menu_action(driver, r"^Customer\s+pipeline$")
    cust_slice.first.wait_for(state="visible", timeout=10_000)
    cust_slice.first.click()

    driver.page.wait_for_url(re.compile(r"/pipeline\?.*board=customer.*person=4|/pipeline\?.*person=4.*board=customer"), timeout=10_000)
    driver.wait_app_ready()
    _wait_board_ready(driver.page)
    main = _main(driver.page)
    assert jamal.name in main.inner_text()
    _assert_goal_in_header(driver.page, SEEDED_FIXTURES["team_goals"]["4"]["customer_meeting_goal"])
    # Clutter removal: no Teams dropdown, no Add prospect button, no Conversions tab
    assert driver.page.get_by_label("A leader's team").count() == 0
    assert main.get_by_role("button", name=re.compile(r"^Add prospect$", re.IGNORECASE)).count() == 0
    assert main.get_by_role("tab", name=re.compile(r"^Conversions$", re.IGNORECASE)).count() == 0
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(["name"], forbidden_raw_values=[jamal.name, *SEEDED_SECRET_IDS])

    # 2) Pie menu -> Recruiting pipeline for Jamal ("4", goal=12)
    _open_mindmap_and_click_node(driver, jamal.name)
    rec_slice = _pie_menu_action(driver, r"^Recruiting\s+pipeline$")
    rec_slice.first.wait_for(state="visible", timeout=10_000)
    rec_slice.first.click()

    driver.page.wait_for_url(re.compile(r"/pipeline\?.*board=recruiting.*person=4|/pipeline\?.*person=4.*board=recruiting"), timeout=10_000)
    driver.wait_app_ready()
    _wait_board_ready(driver.page)
    _assert_goal_in_header(driver.page, SEEDED_FIXTURES["team_goals"]["4"]["mg1_goal"])
    driver.assert_healthy(check_overflow=True)
    assert_page_brand_neutral(driver.page)


@pytest.mark.tier3
@pytest.mark.feature("F9", "F11", "F12")
@pytest.mark.mode("supabase")
def test_t3_09_inline_milestone_conversions_hotspots_and_legacy_conversions_redirect(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Inline milestone conversion RPC counts increment cleanly, hotspots popover opens, legacy ?tab=conversions recovers."""
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-t309-{unique_tag}"
    date_from = (date.today() - timedelta(days=30)).isoformat()
    date_to = (date.today() + timedelta(days=1)).isoformat()
    try:
        cust_before = ibo_sess.customer_person_counts(["2"], date_from, date_to)
        rec_before = ibo_sess.pipeline_person_counts(["2"], date_from, date_to)
        c_fm_before = sum(int(r.get("first_meeting") or 0) for r in cust_before)
        c_fs_before = sum(int(r.get("first_sale") or 0) for r in cust_before)
        r_fm_before = sum(int(r.get("first_meeting") or 0) for r in rec_before)

        _create_contact_rest(ibo_sess, person_id=cid, name=f"Funnel {unique_tag}")
        ibo_sess.move_customer_card(cid, "contact")
        ibo_sess.move_customer_card(cid, "first_meeting")
        ibo_sess.move_customer_card(cid, "first_sale")
        ibo_sess.move_pipeline_card(cid, "contact")
        ibo_sess.move_pipeline_card(cid, "first_meeting")

        cust_after = ibo_sess.customer_person_counts(["2"], date_from, date_to)
        rec_after = ibo_sess.pipeline_person_counts(["2"], date_from, date_to)
        assert sum(int(r.get("first_meeting") or 0) for r in cust_after) == c_fm_before + 1
        assert sum(int(r.get("first_sale") or 0) for r in cust_after) == c_fs_before + 1
        assert sum(int(r.get("first_meeting") or 0) for r in rec_after) == r_fm_before + 1

        driver = app_session("ibo", viewport="desktop")
        for board in ("customer", "recruiting"):
            driver.open_pipeline(board=board)
            _wait_board_ready(driver.page)
            main = _main(driver.page)
            assert main.get_by_role("tab", name=re.compile(r"^Conversions$", re.IGNORECASE)).count() == 0
            overlay = _open_hotspots(driver.page)
            driver.page.keyboard.press("Escape")
            overlay.wait_for(state="hidden", timeout=5_000)
            driver.assert_healthy(check_overflow=True)

        # Legacy /pipeline?tab=conversions opens cleanly without crash or separate Conversions tab
        driver.goto("/pipeline", query={"tab": "conversions"})
        assert _main(driver.page).get_by_role("tab", name=re.compile(r"^Conversions$", re.IGNORECASE)).count() == 0
        driver.assert_healthy(check_overflow=True)
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier3
@pytest.mark.feature("F12", "F13", "F4")
@pytest.mark.mode("supabase")
def test_t3_10_take_off_board_not_interested_never_vs_not_now_revisit_vs_do_not_contact(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """UI Take off the board: Not now due surfaces in Ready to revisit; Not interested (Never) stays out; Do not contact clears revisit."""
    ibo_sess = supabase_client.as_persona("ibo")
    c_due = f"e2e-due-{unique_tag}"
    c_never = f"e2e-nev-{unique_tag}"
    c_dnc = f"e2e-dnc-{unique_tag}"
    n_due = f"RevisitDue {unique_tag}"
    n_never = f"NotIntNever {unique_tag}"
    n_dnc = f"DncClear {unique_tag}"
    today_iso = date.today().isoformat()
    try:
        _create_contact_rest(ibo_sess, person_id=c_due, name=n_due)
        _create_contact_rest(ibo_sess, person_id=c_never, name=n_never)
        _create_contact_rest(ibo_sess, person_id=c_dnc, name=n_dnc)
        for cid in (c_due, c_never, c_dnc):
            ibo_sess.move_pipeline_card(cid, "contact")

        driver = app_session("ibo", viewport="desktop")
        driver.open_pipeline(board="recruiting")
        _wait_board_ready(driver.page)
        mine_btn = _scope_switch(driver.page, "mine")
        mine_btn.wait_for(state="visible", timeout=10_000)
        mine_btn.click()
        driver.page.wait_for_timeout(150)

        # 1) UI Take off the board -> Not now + today's revisit date + note
        dlg_due = _open_take_off_board_dialog(driver.page, n_due)
        _select_outcome(dlg_due, re.compile(r"^Not\s+now$", re.IGNORECASE))
        _fill_revisit_date(dlg_due, today_iso)
        _fill_revisit_note(dlg_due, f"Call today {unique_tag}")
        _confirm_take_off_board(dlg_due)
        row_due = _poll_card(
            ibo_sess,
            "pipeline_cards",
            "person_id",
            c_due,
            lambda r: r.get("column_id") == "not_now" and r.get("revisit_at") == today_iso,
        )
        assert row_due["column_id"] == "not_now"
        assert row_due["revisit_at"] == today_iso
        assert row_due["revisit_note"] == f"Call today {unique_tag}"

        # 2) UI Take off the board -> Not interested + "Never contact again" + note
        dlg_never = _open_take_off_board_dialog(driver.page, n_never)
        _select_outcome(dlg_never, re.compile(r"^Not\s+interested$", re.IGNORECASE))
        _select_never_contact_again(dlg_never)
        _fill_revisit_note(dlg_never, f"Still friend {unique_tag}")
        _confirm_take_off_board(dlg_never)
        row_never = _poll_card(
            ibo_sess,
            "pipeline_cards",
            "person_id",
            c_never,
            lambda r: r.get("column_id") == "not_interested" and r.get("revisit_at") is None,
        )
        assert row_never["column_id"] == "not_interested"
        assert row_never["revisit_at"] is None
        assert row_never["revisit_note"] == f"Still friend {unique_tag}"

        # 3) UI Take off the board -> Do not contact (date picker hidden; revisit cleared)
        dlg_dnc = _open_take_off_board_dialog(driver.page, n_dnc)
        _select_outcome(dlg_dnc, re.compile(r"^Do\s+not\s+contact$", re.IGNORECASE))
        assert dlg_dnc.locator("input[type='date']:visible").count() == 0
        _confirm_take_off_board(dlg_dnc)
        row_dnc = _poll_card(
            ibo_sess,
            "pipeline_cards",
            "person_id",
            c_dnc,
            lambda r: r.get("column_id") == "do_not_contact" and r.get("revisit_at") is None,
        )
        assert row_dnc["column_id"] == "do_not_contact"
        assert row_dnc["revisit_at"] is None
        assert row_dnc["revisit_note"] is None

        # Customer-board DB invariant parity: do_not_contact unconditionally clears revisit fields
        ibo_sess.move_customer_card(c_dnc, "do_not_contact", revisit_at=today_iso, revisit_note="Must clear")
        cc_dnc = ibo_sess.select(
            "customer_cards", columns="column_id,revisit_at,revisit_note", filters={"entry_id": f"eq.{c_dnc}"}
        ).data[0]
        assert cc_dnc["column_id"] == "do_not_contact" and cc_dnc["revisit_at"] is None and cc_dnc["revisit_note"] is None

        # Verify Ready to revisit column surfaces RevisitDue while excluding NotIntNever & DncClear
        driver.open_pipeline(board="recruiting")
        _wait_board_ready(driver.page)
        _scope_switch(driver.page, "mine").click()
        driver.page.wait_for_timeout(150)
        revisit_col = _revisit_column(driver.page)
        revisit_col.wait_for(state="visible", timeout=10_000)
        _expand_column(revisit_col)
        revisit_text = revisit_col.inner_text()
        assert n_due in revisit_text
        assert n_never not in revisit_text
        assert n_dnc not in revisit_text
        driver.assert_healthy(check_overflow=True)
    finally:
        _cleanup_person(ibo_sess, c_due)
        _cleanup_person(ibo_sess, c_never)
        _cleanup_person(ibo_sess, c_dnc)


@pytest.mark.tier3
@pytest.mark.feature("F12", "F13", "F5")
@pytest.mark.mode("supabase")
def test_t3_11_same_column_revisit_update_noop_rejection_and_undo_restores_booking_before(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Same-column revisit_note update succeeds, identical no-op fails 22023, undo restores prior revisit, >500 fails 23514."""
    ibo_sess = supabase_client.as_persona("ibo")
    cid = f"e2e-t311-{unique_tag}"
    d1 = (date.today() + timedelta(days=30)).isoformat()
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=f"RevisitUndo {unique_tag}")

        # Recruiting board
        ibo_sess.move_pipeline_card(cid, "referral_source", revisit_at=d1, revisit_note="Note 1")
        ibo_sess.move_pipeline_card(cid, "referral_source", revisit_at=d1, revisit_note="Note 2")
        noop_p = ibo_sess.move_pipeline_card(
            cid, "referral_source", revisit_at=d1, revisit_note="Note 2", raise_for_status=False
        )
        assert not noop_p.ok and noop_p.error_code == "22023"

        too_long_p = ibo_sess.move_pipeline_card(
            cid, "referral_source", revisit_at=d1, revisit_note="x" * 501, raise_for_status=False
        )
        assert not too_long_p.ok and too_long_p.error_code == "23514"

        latest_pm = ibo_sess.select(
            "pipeline_moves", columns="id", filters={"person_id": f"eq.{cid}"}, order="moved_at.desc", limit=1
        ).data[0]
        ibo_sess.delete("pipeline_moves", filters={"id": f"eq.{latest_pm['id']}"})
        pc_after = ibo_sess.select(
            "pipeline_cards", columns="revisit_at,revisit_note", filters={"person_id": f"eq.{cid}"}
        ).data[0]
        assert pc_after["revisit_at"] == d1 and pc_after["revisit_note"] == "Note 1"

        # Customer board parity
        ibo_sess.move_customer_card(cid, "referral_source", revisit_at=d1, revisit_note="Cust 1")
        ibo_sess.move_customer_card(cid, "referral_source", revisit_at=d1, revisit_note="Cust 2")
        noop_c = ibo_sess.move_customer_card(
            cid, "referral_source", revisit_at=d1, revisit_note="Cust 2", raise_for_status=False
        )
        assert not noop_c.ok and noop_c.error_code == "22023"

        latest_cm = ibo_sess.select(
            "customer_moves", columns="id", filters={"entry_id": f"eq.{cid}"}, order="moved_at.desc", limit=1
        ).data[0]
        ibo_sess.delete("customer_moves", filters={"id": f"eq.{latest_cm['id']}"})
        cc_after = ibo_sess.select(
            "customer_cards", columns="revisit_at,revisit_note", filters={"entry_id": f"eq.{cid}"}
        ).data[0]
        assert cc_after["revisit_at"] == d1 and cc_after["revisit_note"] == "Cust 1"
    finally:
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier3
@pytest.mark.feature("F9", "F10")
@pytest.mark.mode("supabase")
def test_t3_12_adaptive_team_vs_personal_goals_and_1_to_9999_bounds(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Adaptive goal header swaps Team vs Personal goals across Customer/Recruiting boards; 0 & 10000 fail 23514."""
    ibo_sess = supabase_client.as_persona("ibo")
    orig_rows = ibo_sess.select(
        "pipeline_team_settings",
        columns="person_id,mg1_goal,personal_mg1_goal,customer_meeting_goal,personal_customer_meeting_goal",
        filters={"person_id": "eq.2"},
    ).data
    orig = orig_rows[0] if orig_rows else None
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

        # Boundary checks: 0 and 10000 rejected by check constraint (23514)
        bad_low = ibo_sess.update(
            "pipeline_team_settings",
            {"personal_mg1_goal": 0},
            filters={"person_id": "eq.2"},
            raise_for_status=False,
        )
        assert not bad_low.ok and bad_low.error_code == "23514"

        bad_high = ibo_sess.update(
            "pipeline_team_settings",
            {"personal_customer_meeting_goal": 10000},
            filters={"person_id": "eq.2"},
            raise_for_status=False,
        )
        assert not bad_high.ok and bad_high.error_code == "23514"

        driver = app_session("ibo", viewport="desktop")
        # Recruiting: Whole Team (83) vs Just You (29) strictly in scoped goal header
        driver.open_pipeline(board="recruiting")
        _wait_board_ready(driver.page)
        whole_btn = _scope_switch(driver.page, "team")
        just_btn = _scope_switch(driver.page, "mine")
        whole_btn.wait_for(state="visible", timeout=10_000)
        just_btn.wait_for(state="visible", timeout=10_000)

        whole_btn.click()
        _assert_goal_in_header(driver.page, 83)

        just_btn.click()
        _assert_goal_in_header(driver.page, 29)

        # Customer: Whole Team (47) vs Just You (19) strictly in scoped goal header
        driver.open_pipeline(board="customer")
        _wait_board_ready(driver.page)
        whole_btn.wait_for(state="visible", timeout=10_000)
        whole_btn.click()
        _assert_goal_in_header(driver.page, 47)

        just_btn.click()
        _assert_goal_in_header(driver.page, 19)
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


@pytest.mark.tier3
@pytest.mark.feature("F9", "F12", "F3")
@pytest.mark.mobile
def test_t3_13_pipeline_board_list_toggle_and_legacy_customers_redirects(
    app_session: Any,
) -> None:
    """Dual-mode: Board/List view toggle on Desktop & Mobile + legacy /customers redirects."""
    for viewport in ("desktop", "mobile"):
        driver = app_session("leader", viewport=viewport)
        driver.open_pipeline(board="customer")
        main = driver.page.locator("main#main")

        list_toggle = main.get_by_role("radio", name=re.compile(r"^List$", re.IGNORECASE)).or_(
            main.get_by_role("button", name=re.compile(r"^List$", re.IGNORECASE))
        ).or_(main.get_by_role("tab", name=re.compile(r"^List$", re.IGNORECASE)))
        board_toggle = main.get_by_role("radio", name=re.compile(r"^Board$", re.IGNORECASE)).or_(
            main.get_by_role("button", name=re.compile(r"^Board$", re.IGNORECASE))
        ).or_(main.get_by_role("tab", name=re.compile(r"^Board$", re.IGNORECASE)))

        list_toggle.first.wait_for(state="visible", timeout=10_000)
        list_toggle.first.click()
        driver.page.wait_for_timeout(250)
        driver.assert_healthy(check_overflow=True)
        driver.assert_sensitive(["name"], forbidden_raw_values=["Grace Lin", *SEEDED_SECRET_IDS])

        board_toggle.first.click()
        driver.page.wait_for_timeout(250)
        driver.assert_healthy(check_overflow=True)

    # Legacy /customers redirects cleanly to /pipeline?board=customer and /people?seg=contacts
    desktop = app_session("leader", viewport="desktop")
    desktop.goto("/customers")
    parts = urlsplit(desktop.page.url)
    assert parts.path == "/pipeline"
    assert parse_qs(parts.query).get("board") == ["customer"]

    for tab_val in ("customers", "list"):
        desktop.goto("/customers", query={"tab": tab_val})
        p = urlsplit(desktop.page.url)
        assert p.path == "/people"
        desktop.assert_healthy(check_overflow=True)


@pytest.mark.tier3
@pytest.mark.feature("F3", "F4", "F5")
@pytest.mark.mode("supabase")
def test_t3_14_contact_ltv_and_monthly_avg_spend_profile_and_list_filters(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Two sales across two months compute exact LTV ($300) and Monthly Avg Spend ($150) on Profile & /people with URL-synced filters."""
    ibo_sess = supabase_client.as_persona("ibo")
    cid_hi = f"e2e-t314h-{unique_tag}"
    cid_zero = f"e2e-t314z-{unique_tag}"
    cname_hi = f"SpendCalc {unique_tag}"
    cname_zero = f"ZeroSpend {unique_tag}"
    this_month = date.today().replace(day=1)
    prev_month = (this_month - timedelta(days=1)).replace(day=10)

    def _apply_spend_filter(
        page: Page,
        *,
        label_re: re.Pattern[str],
        min_value: str,
        option_re: re.Pattern[str],
        desc: str,
    ) -> None:
        main_el = _main(page)
        num_in = (
            main_el.get_by_label(label_re)
            .or_(main_el.get_by_placeholder(label_re))
            .or_(main_el.get_by_role("spinbutton", name=label_re))
        )
        if num_in.count() > 0 and num_in.first.is_visible():
            tag = str(num_in.first.evaluate("el => el.tagName.toLowerCase()"))
            if tag == "input":
                num_in.first.fill(min_value)
                page.wait_for_timeout(200)
                return
            if tag == "select":
                _select_native_option(num_in.first, option_re)
                page.wait_for_timeout(200)
                return

        trigger = (
            main_el.get_by_role("combobox", name=label_re)
            .or_(main_el.get_by_role("button", name=label_re))
        )
        if trigger.count() > 0 and trigger.first.is_visible():
            t_tag = str(trigger.first.evaluate("el => el.tagName.toLowerCase()"))
            if t_tag == "select":
                _select_native_option(trigger.first, option_re)
                page.wait_for_timeout(200)
                return
            trigger.first.click()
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
            return
        raise AssertionError(f"Missing required {desc} filter control on /people?seg=contacts.")

    def _wait_filtered(page: Page, *, expected_visible: str, expected_hidden: str) -> None:
        deadline = time.monotonic() + 5.0
        main_el = _main(page)
        while time.monotonic() < deadline:
            if main_el.get_by_text(expected_visible).count() >= 1 and main_el.get_by_text(expected_hidden).count() == 0:
                return
            page.wait_for_timeout(120)
        raise AssertionError(
            f"Spend filter did not isolate {expected_visible!r} while hiding {expected_hidden!r} "
            f"(url={page.url!r})."
        )

    try:
        _create_contact_rest(ibo_sess, person_id=cid_hi, name=cname_hi, biz_class="customer")
        _create_contact_rest(ibo_sess, person_id=cid_zero, name=cname_zero, biz_class="contact")
        ibo_sess.insert(
            "sales",
            [
                {
                    "id": f"e2e-ltv1-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": cid_hi,
                    "product": f"Order 1 {unique_tag}",
                    "date": prev_month.isoformat(),
                    "amount": 180,
                    "pv": 60,
                    "person_id": "2",
                },
                {
                    "id": f"e2e-ltv2-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": cid_hi,
                    "product": f"Order 2 {unique_tag}",
                    "date": date.today().isoformat(),
                    "amount": 120,
                    "pv": 40,
                    "person_id": "2",
                },
            ],
        )

        driver = app_session("ibo", viewport="desktop")
        driver.open_person(cid_hi)
        profile_text = _main(driver.page).inner_text()
        assert cname_hi in profile_text
        assert "300" in profile_text
        assert "150" in profile_text
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname_hi, *SEEDED_SECRET_IDS])

        # Verify both LTV ($300) and Monthly Avg Spend ($150) columns & row values on /people?seg=contacts
        driver.open_people(seg="contacts")
        main = _main(driver.page)
        headers_text = main.inner_text()
        assert re.search(r"\b(?:LTV|Lifetime\s+(?:value|revenue))\b", headers_text, re.IGNORECASE)
        assert re.search(r"(?:monthly\s+avg|avg\.?\s*/?\s*mo|monthly\s+spend)", headers_text, re.IGNORECASE)

        search = main.get_by_role("searchbox").or_(main.locator("input[type='search']")).first
        search.wait_for(state="visible", timeout=10_000)
        search.fill(unique_tag)
        driver.page.wait_for_timeout(300)

        hi_row_text = _find_person_row(driver.page, cname_hi).inner_text()
        assert "300" in hi_row_text and "150" in hi_row_text
        assert "nan" not in hi_row_text.lower() and "undefined" not in hi_row_text.lower()
        main.get_by_text(cname_zero).first.wait_for(state="visible", timeout=8_000)

        # Unconditionally exercise LTV filter + non-vacuous URL sync + reload persistence
        before_ltv = parse_qs(urlsplit(driver.page.url).query)
        _apply_spend_filter(
            driver.page,
            label_re=re.compile(r"\b(?:min\s+)?(?:LTV|Lifetime\s+(?:value|revenue))\b", re.IGNORECASE),
            min_value="200",
            option_re=re.compile(r"\$?(?:50|100|200)\+|has\s+spend|paying|>\s*\$?0|any\s+spend", re.IGNORECASE),
            desc="LTV",
        )
        _wait_filtered(driver.page, expected_visible=cname_hi, expected_hidden=cname_zero)
        _assert_filter_synced_to_url(driver.page, before_ltv, context="LTV")
        driver.page.reload(wait_until="domcontentloaded")
        driver.wait_app_ready()
        _wait_filtered(driver.page, expected_visible=cname_hi, expected_hidden=cname_zero)

        # Unconditionally exercise Monthly Avg Spend filter + non-vacuous URL sync + reload persistence
        driver.open_people(seg="contacts")
        search = _main(driver.page).get_by_role("searchbox").or_(_main(driver.page).locator("input[type='search']")).first
        search.wait_for(state="visible", timeout=10_000)
        search.fill(unique_tag)
        driver.page.wait_for_timeout(300)
        _main(driver.page).get_by_text(cname_zero).first.wait_for(state="visible", timeout=8_000)

        before_monthly = parse_qs(urlsplit(driver.page.url).query)
        _apply_spend_filter(
            driver.page,
            label_re=re.compile(r"(?:min\s+)?(?:monthly\s+avg|avg\.?\s*\/?\s*mo|monthly\s+spend)", re.IGNORECASE),
            min_value="100",
            option_re=re.compile(r"\$?(?:50|100)\+|has\s+spend|paying|>\s*\$?0|any", re.IGNORECASE),
            desc="Monthly Avg Spend",
        )
        _wait_filtered(driver.page, expected_visible=cname_hi, expected_hidden=cname_zero)
        _assert_filter_synced_to_url(driver.page, before_monthly, context="Monthly Avg Spend")
        driver.page.reload(wait_until="domcontentloaded")
        driver.wait_app_ready()
        _wait_filtered(driver.page, expected_visible=cname_hi, expected_hidden=cname_zero)
        driver.assert_healthy(check_overflow=True)
    finally:
        _cleanup_person(ibo_sess, cid_hi)
        _cleanup_person(ibo_sess, cid_zero)


@pytest.mark.tier3
@pytest.mark.feature("F15", "F16")
@pytest.mark.mode("supabase")
def test_t3_15_admin_only_feedback_boundary_admin_800_vs_leader_1(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """App Admin ('800') != Leader ('1'): leader has zero access to others' feedback or /settings/feedback triage."""
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")
    admin_sess = supabase_client.as_persona("admin")

    assert leader_sess.is_app_admin() is False
    assert admin_sess.is_app_admin() is True

    fb_id: str | None = None
    try:
        fb_resp = ibo_sess.insert(
            "feedback",
            {"message": f"Admin boundary test {unique_tag}", "context": {"route": "/people"}},
        )
        fb_id = str(fb_resp.data[0]["id"])

        # RLS: leader ("1") cannot read ibo ("2")'s feedback
        assert leader_sess.select("feedback", columns="id", filters={"id": f"eq.{fb_id}"}).data == []
        # RLS: admin ("800") CAN read ibo ("2")'s feedback
        assert len(admin_sess.select("feedback", columns="id", filters={"id": f"eq.{fb_id}"}).data) == 1

        # UI: leader sees NO Feedback inbox or My feedback links in Settings, and /settings/feedback denies triage
        leader_driver = app_session("leader", viewport="desktop")
        leader_driver.open_settings()
        assert leader_driver.page.get_by_role("link", name=re.compile(r"Feedback inbox|My feedback", re.IGNORECASE)).count() == 0
        leader_driver.open_settings_feedback()
        assert f"Admin boundary test {unique_tag}" not in leader_driver.page.locator("main#main").inner_text()
        leader_driver.assert_healthy(check_overflow=True)

        # UI: admin ("800") opens /settings/feedback and sees the report
        admin_driver = app_session("admin", viewport="desktop")
        admin_driver.open_settings_feedback(feedback_id=fb_id)
        admin_driver.page.locator("main#main").get_by_text(unique_tag).first.wait_for(state="visible", timeout=10_000)
        admin_driver.assert_healthy(check_overflow=True)
    finally:
        if fb_id:
            admin_sess.update("feedback", {"status": "done"}, filters={"id": f"eq.{fb_id}"}, raise_for_status=False)
            admin_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)
            ibo_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)


@pytest.mark.tier3
@pytest.mark.feature("F15", "F5", "F16")
@pytest.mark.mode("supabase")
def test_t3_16_member_feedback_dialog_reassurance_and_inline_inbox_reply_thread(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Member sends feedback (reassurance copy, no My feedback link) and replies to admin inline inside /inbox."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_id: str | None = None
    try:
        appr_driver = app_session("apprentice", viewport="desktop")
        appr_driver.open_people(seg="contacts")

        fb_trigger = appr_driver.page.locator("nav[aria-label='Main']:visible").get_by_role(
            "button", name=re.compile(r"^Feedback$", re.IGNORECASE)
        )
        fb_trigger.first.click()
        dlg = appr_driver.dialog(re.compile(r"Send feedback", re.IGNORECASE))
        dlg.wait_for(state="visible", timeout=10_000)
        assert dlg.get_by_role("link", name=re.compile(r"My feedback", re.IGNORECASE)).count() == 0

        dlg.get_by_label(re.compile(r"What would you like changed|Feedback", re.IGNORECASE)).first.fill(
            f"Inline inbox feedback {unique_tag}"
        )
        dlg.get_by_role("button", name="Send", exact=True).click()
        appr_driver.wait_for_toast(r"Sent to the app team.*Inbox")

        # Locate created feedback row and have admin triage + reply
        rows = admin_sess.select(
            "feedback",
            columns="id,message",
            filters={"message": f"ilike.*{unique_tag}*"},
            order="created_at.desc",
            limit=1,
        ).data
        assert rows, "Submitted feedback row not found by admin."
        fb_id = str(rows[0]["id"])

        admin_sess.update(
            "feedback",
            {"status": "planned", "outcome_reason": f"Scheduled {unique_tag}"},
            filters={"id": f"eq.{fb_id}"},
        )
        admin_sess.insert(
            "feedback_replies",
            {"feedback_id": fb_id, "body": f"Admin reply {unique_tag}"},
        )

        # Member opens /inbox?feedback=<id> and reads + replies inline inside /inbox
        appr_driver.open_inbox(feedback_id=fb_id)
        assert urlsplit(appr_driver.page.url).path == "/inbox"
        appr_driver.page.get_by_text(f"Admin reply {unique_tag}").first.wait_for(state="visible", timeout=10_000)

        expected_reply = f"Member follow-up {unique_tag}"
        reply_box = appr_driver.page.locator("textarea:visible").last
        reply_box.fill(expected_reply)
        send_reply = appr_driver.page.get_by_role("button", name=re.compile(r"^(Send|Reply)", re.IGNORECASE)).last
        send_reply.click()

        deadline = time.monotonic() + 6.0
        saved = False
        while time.monotonic() < deadline:
            replies = admin_sess.select(
                "feedback_replies",
                columns="id,body,is_admin",
                filters={"feedback_id": f"eq.{fb_id}"},
            ).data
            if any(expected_reply in str(r.get("body") or "") for r in replies or []):
                saved = True
                break
            time.sleep(0.15)
        assert saved, f"Expected member follow-up reply {expected_reply!r} persisted in feedback_replies."
        assert urlsplit(appr_driver.page.url).path == "/inbox"
        appr_driver.assert_healthy(check_overflow=True)
    finally:
        if fb_id:
            admin_sess.update("feedback", {"status": "done"}, filters={"id": f"eq.{fb_id}"}, raise_for_status=False)
            apprentice_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)
            admin_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)


@pytest.mark.tier3
@pytest.mark.feature("F16", "F3", "F5")
@pytest.mark.mobile
def test_t3_17_new_apprentice_starter_nav_unlocked_people_contacts_only_and_inbox(
    app_session: Any,
) -> None:
    """Dual-mode: new_apprentice ('700') gets Personal nav, Contacts-only /people, and unlocked /inbox."""
    for viewport in ("desktop", "mobile"):
        driver = app_session("new_apprentice", viewport=viewport)
        nav = driver.page.locator("nav[aria-label='Main']:visible")
        nav_text = nav.inner_text()
        assert "personal growth" not in nav_text.lower()
        assert nav.get_by_role("link", name=re.compile(r"^Your list$", re.IGNORECASE)).count() == 0
        assert nav.get_by_role("link", name=re.compile(r"^Customers$", re.IGNORECASE)).count() == 0

        driver.open_people()
        main = driver.page.locator("main#main")
        main_text = main.inner_text()
        assert "Lena Duarte" in main_text
        assert "Alex Romero" in main_text
        assert main.get_by_role("tab", name=re.compile(r"^Team", re.IGNORECASE)).count() == 0
        driver.assert_healthy(check_overflow=True)
        driver.assert_sensitive(["name"], forbidden_raw_values=["Lena Duarte", "Alex Romero", *SEEDED_SECRET_IDS])

        driver.open_inbox()
        assert driver.page.locator("main#main h1#locked-title").count() == 0
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)


@pytest.mark.tier3
@pytest.mark.feature("F1", "F2", "F6")
@pytest.mark.mode("supabase")
def test_t3_18_strict_crossline_isolation_avoiding_deputy_trap(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Strict crossline isolation for ibo ('2'), apprentice ('4'), and new_apprentice ('700') across tables & RPCs."""
    date_from = (date.today() - timedelta(days=30)).isoformat()
    date_to = (date.today() + timedelta(days=1)).isoformat()

    checks = (
        ("ibo", "invisible_to_ibo"),
        ("apprentice", "invisible_to_apprentice"),
        ("new_apprentice", "invisible_to_new_apprentice"),
    )
    for persona_key, fixture_key in checks:
        sess = supabase_client.as_persona(persona_key)
        inv = SEEDED_FIXTURES["crossline_isolation"][fixture_key]
        forbidden_ids = set(inv["team_ids"]) | set(inv["contact_ids"])

        visible_people = {str(r["id"]) for r in sess.select("people", columns="id").data}
        assert forbidden_ids.isdisjoint(visible_people), f"{persona_key} saw crossline people"

        visible_sales_owners = {str(r["person_id"]) for r in sess.select("sales", columns="person_id").data}
        assert set(inv["team_ids"]).isdisjoint(visible_sales_owners)

        visible_pc = {str(r["person_id"]) for r in sess.select("pipeline_cards", columns="person_id").data}
        assert forbidden_ids.isdisjoint(visible_pc)

        visible_cc = {str(r["entry_id"]) for r in sess.select("customer_cards", columns="entry_id").data}
        assert forbidden_ids.isdisjoint(visible_cc)

        totals_owners = {str(r["person_id"]) for r in sess.downline_monthly_sales_totals()}
        assert set(inv["team_ids"]).isdisjoint(totals_owners)

        cust_counts = sess.customer_person_counts(list(inv["team_ids"])[:2], date_from, date_to)
        assert cust_counts == []
        rec_counts = sess.pipeline_person_counts(list(inv["team_ids"])[:2], date_from, date_to)
        assert rec_counts == []

    # Crossline write attempts must be rejected
    ibo_sess = supabase_client.as_persona("ibo")
    assert not ibo_sess.move_pipeline_card("10", "first_meeting", raise_for_status=False).ok
    assert not ibo_sess.move_customer_card("c7", "first_meeting", raise_for_status=False).ok
    bad_sale = ibo_sess.insert(
        "sales",
        {
            "id": f"e2e-xline-{unique_tag}",
            "workspace_id": WORKSPACE_ID,
            "customer_id": "c7",
            "product": "Blocked",
            "date": date.today().isoformat(),
            "amount": 50,
            "pv": 15,
            "person_id": "3",
        },
        raise_for_status=False,
    )
    assert not bad_sale.ok


@pytest.mark.tier3
@pytest.mark.feature("F14", "F4", "F16")
@pytest.mark.visual
@pytest.mark.mobile
def test_t3_19_team_map_pie_menu_profile_navigation_dismiss_and_reduced_motion(
    app_session: Any,
) -> None:
    """Dual-mode: /mindmap pie menu Escape & outside-click dismiss, reduced motion, themes, Profile deep-link."""
    anita = get_persona("ibo")
    for viewport in ("desktop", "mobile"):
        driver = app_session("leader", viewport=viewport, reduced_motion="reduce")
        _open_mindmap_and_click_node(driver, anita.name, tap=(viewport == "mobile"))
        profile_action = _pie_menu_action(driver, r"^Profile$")
        customer_action = _pie_menu_action(driver, r"^Customer\s+pipeline$")
        recruiting_action = _pie_menu_action(driver, r"^Recruiting\s+pipeline$")
        profile_action.first.wait_for(state="visible", timeout=10_000)
        customer_action.first.wait_for(state="visible", timeout=10_000)
        recruiting_action.first.wait_for(state="visible", timeout=10_000)

        # Escape dismisses pie menu
        driver.page.keyboard.press("Escape")
        profile_action.first.wait_for(state="hidden", timeout=5_000)

        # Outside-click on empty canvas dismisses pie menu
        _open_mindmap_and_click_node(driver, anita.name, tap=(viewport == "mobile"))
        profile_action.first.wait_for(state="visible", timeout=10_000)
        cx, cy = _find_empty_canvas_point(driver.page)
        driver.page.mouse.click(cx, cy)
        profile_action.first.wait_for(state="hidden", timeout=5_000)

        # Reopen and test theme/glass health while open
        _open_mindmap_and_click_node(driver, anita.name, tap=(viewport == "mobile"))
        profile_action.first.wait_for(state="visible", timeout=10_000)
        for theme, glass in (("dark", False), ("dark", True), ("light", False)):
            driver.set_theme(theme, glass=glass, reduced_motion="reduce")
            driver.assert_healthy(check_overflow=True)

        # Follow Profile slice -> /people/2
        profile_action.first.click()
        driver.page.wait_for_url(re.compile(r"/people/2(\?|$)"), timeout=10_000)
        driver.wait_app_ready()
        driver.assert_healthy(check_overflow=True)
        driver.assert_sensitive(["name"], forbidden_raw_values=[anita.name, *SEEDED_SECRET_IDS])
        assert_page_brand_neutral(driver.page)


@pytest.mark.tier3
@pytest.mark.feature("F12", "F4", "F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_t3_20_agent_assigned_card_task_creates_inbox_notification_and_completes_on_ui(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Agent add_card_task assigned to downline creates task_assigned inbox notification & syncs to UI."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(ibo_sess, access="write", label=f"E2E T3 TaskNotif {unique_tag}")

    cid = f"e2e-t320-{unique_tag}"
    task_title = f"Prep deck {unique_tag}"
    task_id: str | None = None
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=f"TaskSync {unique_tag}", biz_class="prospect")
        apprentice_sess.move_pipeline_card(cid, "first_meeting")

        # Note: if F18 A4 downline grant RPC is live, activate brief grant so upline write succeeds cleanly
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 15, raise_for_status=False)

        added = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "add_card_task",
                {
                    "person_id": cid,
                    "board": "recruiting",
                    "title": task_title,
                    "assignee_id": "4",
                },
            ),
            "add_card_task",
        )
        task_id = _extract_id(added, "task")
        assert_no_secret_leak(added)

        # Verify task_assigned notification created for apprentice ("4") and visible in /inbox
        notifs = apprentice_sess.select(
            "notifications",
            columns="id,type,ref_id",
            filters={"recipient_id": "eq.4", "type": "eq.task_assigned", "ref_id": f"eq.{task_id}"},
        ).data
        assert len(notifs) == 1

        appr_driver = app_session("apprentice", viewport="desktop")
        appr_driver.open_inbox()
        assert task_title in appr_driver.page.locator("main#main").inner_text()
        appr_driver.open_person(cid)
        assert task_title in appr_driver.page.locator("main#main").inner_text()
        appr_driver.assert_healthy(check_overflow=True)

        # Complete via agent and verify done in DB
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key,
                "complete_card_task",
                {"task_id": task_id, "done": True},
            ),
            "complete_card_task",
        )
        done_row = apprentice_sess.select("card_tasks", columns="id,done", filters={"id": f"eq.{task_id}"}).data[0]
        assert done_row["done"] is True
    finally:
        if task_id:
            apprentice_sess.delete("notifications", filters={"ref_id": f"eq.{task_id}"}, raise_for_status=False)
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier3
@pytest.mark.feature("F6", "F8", "F17")
@pytest.mark.agent
@pytest.mark.mode("supabase")
def test_t3_21_settings_upline_privacy_card_live_toggles_enforce_f17_agent_cutoffs(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    """Live Settings UplinePrivacyCard toggles immediately enforce F17 agent view-only and private cutoffs."""
    _require_agent_ready(agent_client)
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    handle = agent_client.pair_for_persona(ibo_sess, access="write", label=f"E2E T3 PrivUI {unique_tag}")

    cid = f"e2e-t321-{unique_tag}"
    tid = f"e2e-t321t-{unique_tag}"
    try:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _create_contact_rest(apprentice_sess, person_id=cid, name=f"LivePrivUI {unique_tag}", biz_class="customer")
        apprentice_sess.move_customer_card(cid, "first_meeting")
        apprentice_sess.insert(
            "card_tasks",
            {
                "id": tid,
                "workspace_id": WORKSPACE_ID,
                "person_id": None,
                "entry_id": cid,
                "title": f"PrivUI Task {unique_tag}",
                "done": False,
                "assignee_id": "4",
                "position": 0,
                "created_by": "4",
            },
        )
        ibo_sess.set_agent_connection_downline_grant(handle.connection_id, 15, raise_for_status=False)

        # Open defaults: upline agent can update downline customer
        _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key, "update_customer", {"id": cid, "location": "Open Edit OK"}
            ),
            "update_customer(open)",
        )

        # Downline toggles Contacts -> View only in Settings UI
        appr_driver = app_session("apprentice", viewport="desktop")
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Contacts",
            option_label="View only",
            session=apprentice_sess,
            expected_column="contacts_access",
            expected_value="view",
        )
        assert agent_client.call_tool_http(
            handle.connection_key, "update_customer", {"id": cid, "location": "Blocked View"}
        ).status in (403, 422)
        assert agent_client.call_tool_http(
            handle.connection_key, "complete_card_task", {"task_id": tid, "done": True}
        ).status in (403, 422)

        # Downline toggles Contacts -> Private in Settings UI
        _set_privacy_in_settings_ui(
            appr_driver,
            axis="Contacts",
            option_label="Private",
            session=apprentice_sess,
            expected_column="contacts_access",
            expected_value="private",
        )
        assert agent_client.call_tool_http(
            handle.connection_key, "get_card", {"person_id": cid, "board": "customer"}
        ).status in (403, 422)
        custs = _mcp_ok(
            agent_client.mcp_call_tool(
                handle.connection_key, "list_customers", {"mine_only": False, "search": unique_tag}
            ),
            "list_customers(private)",
        )
        assert not any(c["id"] == cid for c in custs.get("customers", []))
        assert_no_secret_leak(custs)
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
        _cleanup_person(apprentice_sess, cid, mover_sessions=(ibo_sess,))


@pytest.mark.tier3
@pytest.mark.feature("F1", "F2", "F4")
@pytest.mark.mode("supabase")
def test_t3_22_list_entries_retirement_convert_revoke_and_unified_contact_in_events_reports(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Retired list_entries & referred_by_entry absent, convert_card_followups revoked, unified contact works in events/reports."""
    ibo_sess = supabase_client.as_persona("ibo")

    # Retired table/column & revoked helper RPC checks
    assert not ibo_sess.select("list_entries", columns="id", raise_for_status=False).ok
    assert not ibo_sess.select("people", columns="id,referred_by_entry", raise_for_status=False).ok
    revoked_rpc = ibo_sess.rpc("convert_card_followups", {}, raise_for_status=False)
    assert not revoked_rpc.ok and (revoked_rpc.error_code == "42501" or revoked_rpc.status in (401, 403, 404))

    cid = f"e2e-t322-{unique_tag}"
    cname = f"PureContact {unique_tag}"
    ev_id = f"e2e-ev322-{unique_tag}"
    att_id = f"e2e-att322-{unique_tag}"
    try:
        _create_contact_rest(ibo_sess, person_id=cid, name=cname, biz_class="contact")
        ibo_sess.insert(
            "contacts",
            {
                "id": f"e2e-ck322-{unique_tag}",
                "workspace_id": WORKSPACE_ID,
                "person_id": cid,
                "by_id": "2",
                "date": date.today().isoformat(),
                "note": f"Checkin {unique_tag}",
                "source": "manual",
            },
        )
        ibo_sess.insert(
            "events",
            {
                "id": ev_id,
                "workspace_id": WORKSPACE_ID,
                "name": f"Unified Event {unique_tag}",
                "category_id": "w1-monthly_meeting",
                "date": (date.today() + timedelta(days=5)).isoformat(),
                "format": "both",
                "created_by": "2",
            },
        )
        ibo_sess.insert(
            "attendances",
            {
                "id": att_id,
                "workspace_id": WORKSPACE_ID,
                "event_id": ev_id,
                "person_id": cid,
                "desire_to_attend": "yes",
                "has_ticket": False,
                "attended": False,
            },
        )

        driver = app_session("ibo", viewport="desktop")
        driver.open_person(cid)
        assert cname in driver.page.locator("main#main").inner_text()
        driver.assert_sensitive(["name"], forbidden_raw_values=[cname, *SEEDED_SECRET_IDS])

        driver.goto("/reports")
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)
    finally:
        ibo_sess.delete("attendances", filters={"id": f"eq.{att_id}"}, raise_for_status=False)
        ibo_sess.delete("events", filters={"id": f"eq.{ev_id}"}, raise_for_status=False)
        _cleanup_person(ibo_sess, cid)


@pytest.mark.tier3
@pytest.mark.feature("F3", "F9", "F12", "F16")
@pytest.mark.visual
@pytest.mark.mobile
def test_t3_23_cross_route_theme_glass_mobile_overflow_brand_and_sensitive_sweep(
    app_session: Any,
) -> None:
    """Dual-mode: full route sweep across light/dark/glass on Desktop (1440x900) & Mobile (375x812)."""
    rec_due_name = SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"]
    routes: list[tuple[str, dict[str, str] | None, tuple[str, ...], list[str]]] = [
        ("/people", {"seg": "contacts"}, ("name",), ["Grace Lin"]),
        ("/people", {"seg": "team"}, ("name",), ["Anita Patel"]),
        ("/people/c1", None, ("name",), ["Grace Lin"]),
        ("/pipeline", {"board": "customer"}, ("name",), ["Grace Lin"]),
        ("/pipeline", {"board": "recruiting"}, ("name",), [rec_due_name]),
        ("/mindmap", None, ("name",), ["Maria Reyes", "Anita Patel"]),
        ("/inbox", None, (), ["Maria Reyes"]),
        ("/settings", None, (), ["Maria Reyes"]),
    ]

    for viewport in ("desktop", "mobile"):
        driver = app_session("leader", viewport=viewport)
        for path, query, expected_kinds, forbidden in routes:
            driver.goto(path, query=query)
            driver.assert_healthy(check_overflow=True)
            assert_page_brand_neutral(driver.page)
            driver.assert_sensitive(
                expected_kinds,
                forbidden_raw_values=[*forbidden, *SEEDED_SECRET_IDS],
            )

        # Sweep light / dark / glass on /pipeline & /people
        driver.open_pipeline(board="customer")
        for theme, glass in (("light", False), ("dark", False), ("light", True), ("dark", True)):
            driver.set_theme(theme, glass=glass)
            driver.assert_healthy(check_overflow=True)
        driver.set_theme("light", glass=False)


@pytest.mark.tier3
@pytest.mark.feature("F12", "F16", "F11")
@pytest.mark.mode("supabase")
def test_t3_24_customize_steps_dialog_custom_stage_names_helper_text_and_downline_inheritance(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """CustomizeStepsDialog exact helper copy, stage rename + custom step, Hotspots sync, downline inheritance & override."""
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    # Length-safe under DB constraints: stage_names <= 30 chars, pipeline_steps <= 24 chars
    renamed_stage = f"Meet {unique_tag}"
    custom_step = f"Prep {unique_tag}"
    downline_stage = f"Own {unique_tag}"
    expected_helper = "People below you see your stage names unless they set their own."
    removed_legacy = (
        "Click a stage name to rename it.",
        "Stages keep their order and meaning",
        "Steps between them are yours",
        "Hide your upline's steps",
    )

    try:
        ibo_driver = app_session("ibo", viewport="desktop")
        ibo_driver.open_pipeline(board="recruiting")
        _wait_board_ready(ibo_driver.page)

        cust_btn = _main(ibo_driver.page).get_by_role(
            "button", name=re.compile(r"Customize\s+steps|^Steps$", re.IGNORECASE)
        ).first
        cust_btn.wait_for(state="visible", timeout=10_000)
        cust_btn.click()

        dlg = ibo_driver.dialog(re.compile(r"Customize.*steps", re.IGNORECASE)).first
        dlg.wait_for(state="visible", timeout=10_000)
        dlg_text = dlg.inner_text()
        assert dlg_text.count(expected_helper) == 1, (
            f"Expected exact single helper sentence in CustomizeStepsDialog; got: {dlg_text!r}"
        )
        for legacy in removed_legacy:
            assert legacy not in dlg_text, f"Legacy CustomizeStepsDialog text still rendered: {legacy!r}"

        # Rename built-in stage 'First meeting' -> renamed_stage
        rename_btn = dlg.get_by_role("button", name=re.compile(r"^Rename stage First meeting$", re.IGNORECASE)).first
        rename_btn.wait_for(state="visible", timeout=10_000)
        rename_btn.click()
        stage_input = (
            dlg.locator("input[data-stage-name-input]")
            .or_(dlg.get_by_label(re.compile(r"^Name of stage 2$", re.IGNORECASE)))
        ).first
        stage_input.wait_for(state="visible", timeout=8_000)
        stage_input.fill(renamed_stage)
        stage_input.press("Enter")
        dlg.get_by_role(
            "button", name=re.compile(rf"^Reset {re.escape(renamed_stage)} to First meeting$", re.IGNORECASE)
        ).first.wait_for(state="visible", timeout=10_000)

        # Add custom step after 'Contact made'
        step_input = dlg.get_by_label(re.compile(r"^New step after Contact made$", re.IGNORECASE)).first
        step_input.wait_for(state="visible", timeout=8_000)
        step_input.fill(custom_step)
        step_input.press("Enter")
        dlg.get_by_text(custom_step).first.wait_for(state="visible", timeout=10_000)

        # Close CustomizeStepsDialog cleanly (focus outside input so Escape closes dialog)
        close_btn = dlg.get_by_role("button", name=re.compile(r"^(?:Close|Done)$", re.IGNORECASE))
        if close_btn.count() > 0 and close_btn.first.is_visible():
            close_btn.first.click()
        else:
            ibo_driver.page.keyboard.press("Escape")
        dlg.wait_for(state="hidden", timeout=8_000)

        # Assert board headers & F11 Hotspots reflect renamed_stage and custom_step
        _main(ibo_driver.page).get_by_text(renamed_stage).first.wait_for(state="visible", timeout=10_000)
        _main(ibo_driver.page).get_by_text(custom_step).first.wait_for(state="visible", timeout=10_000)
        hotspots = _open_hotspots(ibo_driver.page)
        assert renamed_stage in hotspots.inner_text()
        ibo_driver.page.keyboard.press("Escape")
        hotspots.wait_for(state="hidden", timeout=5_000)
        ibo_driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(ibo_driver.page)

        # Poll Postgres until Anita's stage rename & custom step commit before opening downline session
        eff_rows: Any = []
        inherited = False
        sync_deadline = time.monotonic() + 6.0
        while time.monotonic() < sync_deadline:
            eff_rows = apprentice_sess.rpc("effective_stage_names", {"p_include_own": True}).data
            if isinstance(eff_rows, list) and any(
                r.get("pipeline") == "recruiting"
                and r.get("stage_key") == "first_meeting"
                and r.get("name") == renamed_stage
                and str(r.get("from_person_id")) == "2"
                for r in eff_rows
            ):
                inherited = True
                break
            time.sleep(0.15)
        assert inherited, f"Expected Jamal to inherit first_meeting={renamed_stage!r} from '2'; got {eff_rows!r}"

        step_committed = False
        step_rows: list[dict[str, Any]] = []
        step_deadline = time.monotonic() + 6.0
        while time.monotonic() < step_deadline:
            step_rows = (
                ibo_sess.select(
                    "pipeline_steps",
                    columns="id,label",
                    filters={"owner_id": "eq.2", "label": f"eq.{custom_step}"},
                ).data
                or []
            )
            if step_rows:
                step_committed = True
                break
            time.sleep(0.15)
        assert step_committed, f"Expected custom pipeline step {custom_step!r} to persist in pipeline_steps."

        appr_driver = app_session("apprentice", viewport="desktop")
        appr_driver.open_pipeline(board="recruiting")
        _wait_board_ready(appr_driver.page)
        _main(appr_driver.page).get_by_text(renamed_stage).first.wait_for(state="visible", timeout=10_000)
        _main(appr_driver.page).get_by_text(custom_step).first.wait_for(state="visible", timeout=10_000)

        # Downline self-override ("unless they set their own") leaves Anita's stage name untouched
        appr_cust = _main(appr_driver.page).get_by_role(
            "button", name=re.compile(r"Customize\s+steps|^Steps$", re.IGNORECASE)
        ).first
        appr_cust.wait_for(state="visible", timeout=10_000)
        appr_cust.click()
        appr_dlg = appr_driver.dialog(re.compile(r"Customize.*steps", re.IGNORECASE)).first
        appr_dlg.wait_for(state="visible", timeout=10_000)
        appr_ren = appr_dlg.get_by_role(
            "button", name=re.compile(rf"^Rename stage {re.escape(renamed_stage)}$", re.IGNORECASE)
        ).first
        appr_ren.wait_for(state="visible", timeout=10_000)
        appr_ren.click()
        appr_in = (
            appr_dlg.locator("input[data-stage-name-input]")
            .or_(appr_dlg.get_by_label(re.compile(r"^Name of stage 2$", re.IGNORECASE)))
        ).first
        appr_in.wait_for(state="visible", timeout=8_000)
        appr_in.fill(downline_stage)
        appr_in.press("Enter")
        appr_dlg.get_by_role(
            "button",
            name=re.compile(rf"^Reset {re.escape(downline_stage)} to {re.escape(renamed_stage)}$", re.IGNORECASE),
        ).first.wait_for(state="visible", timeout=10_000)

        appr_close = appr_dlg.get_by_role("button", name=re.compile(r"^(?:Close|Done)$", re.IGNORECASE))
        if appr_close.count() > 0 and appr_close.first.is_visible():
            appr_close.first.click()
        else:
            appr_driver.page.keyboard.press("Escape")
        appr_dlg.wait_for(state="hidden", timeout=8_000)

        _main(appr_driver.page).get_by_text(downline_stage).first.wait_for(state="visible", timeout=10_000)

        # Poll Postgres until Jamal's own stage_names override commits (ensures persistence & clean teardown)
        jamal_committed = False
        jamal_rows: list[dict[str, Any]] = []
        jamal_deadline = time.monotonic() + 6.0
        while time.monotonic() < jamal_deadline:
            jamal_rows = (
                apprentice_sess.select(
                    "stage_names",
                    columns="person_id,name",
                    filters={"person_id": "eq.4", "pipeline": "eq.recruiting", "stage_key": "eq.first_meeting"},
                ).data
                or []
            )
            if jamal_rows and jamal_rows[0].get("name") == downline_stage:
                jamal_committed = True
                break
            time.sleep(0.15)
        assert jamal_committed, (
            f"Expected Jamal's stage_names override {downline_stage!r} to persist in Postgres; got {jamal_rows!r}"
        )

        anita_rows = ibo_sess.select(
            "stage_names",
            columns="name",
            filters={"person_id": "eq.2", "pipeline": "eq.recruiting", "stage_key": "eq.first_meeting"},
        ).data
        assert anita_rows and anita_rows[0]["name"] == renamed_stage
        appr_driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(appr_driver.page)
    finally:
        apprentice_sess.delete(
            "stage_names",
            filters={"person_id": "eq.4", "pipeline": "eq.recruiting", "stage_key": "eq.first_meeting"},
            raise_for_status=False,
        )
        ibo_sess.delete(
            "stage_names",
            filters={"person_id": "eq.2", "pipeline": "eq.recruiting", "stage_key": "eq.first_meeting"},
            raise_for_status=False,
        )
        ibo_sess.delete(
            "pipeline_steps",
            filters={"owner_id": "eq.2", "label": f"eq.{custom_step}"},
            raise_for_status=False,
        )


@pytest.mark.tier3
@pytest.mark.feature("F3", "F4", "F12")
@pytest.mark.visual
@pytest.mark.mode("supabase")
def test_t3_25_heat_glow_hot_warm_cold_sort_profile_update_and_people_filter(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Anti-alphabetical + anti-recency Hot->Warm->Cold sort, CSS-token heat glow across themes, profile heat update & filter sync."""
    ibo_sess = supabase_client.as_persona("ibo")
    c_hot = f"e2e-t325h-{unique_tag}"
    c_warm = f"e2e-t325w-{unique_tag}"
    c_cold = f"e2e-t325c-{unique_tag}"
    # Anti-alphabetical names (Alpha Cold < Bravo Warm < Zulu Hot) defeat alphabetical sort
    n_cold = f"Alpha Cold {unique_tag}"
    n_warm = f"Bravo Warm {unique_tag}"
    n_hot = f"Zulu Hot {unique_tag}"

    try:
        _create_contact_rest(ibo_sess, person_id=c_cold, name=n_cold, list_tier="C", rating="cold")
        _create_contact_rest(ibo_sess, person_id=c_warm, name=n_warm, list_tier="B", rating="warm")
        _create_contact_rest(ibo_sess, person_id=c_hot, name=n_hot, list_tier="A", rating="hot")

        # Insert in hot -> warm -> cold order so cold has the newest entered_at (defeats recency sort too!)
        for cid, rating in ((c_hot, "hot"), (c_warm, "warm"), (c_cold, "cold")):
            ibo_sess.move_pipeline_card(cid, "contact", rating=rating)
            ibo_sess.move_customer_card(cid, "contact")
            time.sleep(0.06)

        driver = app_session("ibo", viewport="desktop")
        # 1) Recruiting board: strict Hot < Warm < Cold y-order + token-driven heat glow across themes
        driver.open_pipeline(board="recruiting")
        _wait_board_ready(driver.page)
        _scope_switch(driver.page, "mine").click()
        driver.page.wait_for_timeout(200)

        rec_col = _column_by_key(driver.page, "contact")
        rec_col.wait_for(state="visible", timeout=10_000)
        _expand_column(rec_col)

        hot_card = _card_in_column(rec_col, n_hot)
        warm_card = _card_in_column(rec_col, n_warm)
        cold_card = _card_in_column(rec_col, n_cold)
        for card in (hot_card, warm_card, cold_card):
            card.wait_for(state="visible", timeout=10_000)

        hot_box = hot_card.bounding_box()
        warm_box = warm_card.bounding_box()
        cold_box = cold_card.bounding_box()
        assert hot_box and warm_box and cold_box
        assert hot_box["y"] < warm_box["y"] < cold_box["y"], (
            f"Expected strict Hot ({hot_box['y']}) < Warm ({warm_box['y']}) < Cold ({cold_box['y']})."
        )

        hot_sig = _card_heat_signature(hot_card)
        cold_sig = _card_heat_signature(cold_card)
        hot_css = {k: v for k, v in hot_sig.items() if k != "badgeTexts"}
        cold_css = {k: v for k, v in cold_sig.items() if k != "badgeTexts"}
        assert hot_css != cold_css, (
            f"Expected distinct CSS-token heat glow/styling between Hot and Cold cards: "
            f"hot={hot_css!r} cold={cold_css!r}"
        )

        for theme, glass in (("light", False), ("dark", False), ("light", True), ("dark", True)):
            driver.set_theme(theme, glass=glass)
            _assert_no_raw_inline_colors(driver.page, "main#main")
            driver.assert_healthy(check_overflow=True)
        driver.set_theme("light", glass=False)

        # Dual-board Customer parity check
        driver.open_pipeline(board="customer")
        _wait_board_ready(driver.page)
        _scope_switch(driver.page, "mine").click()
        driver.page.wait_for_timeout(200)
        cust_col = _column_by_key(driver.page, "contact")
        cust_col.wait_for(state="visible", timeout=10_000)
        _expand_column(cust_col)
        c_hot_box = _card_in_column(cust_col, n_hot).bounding_box()
        c_warm_box = _card_in_column(cust_col, n_warm).bounding_box()
        c_cold_box = _card_in_column(cust_col, n_cold).bounding_box()
        assert c_hot_box and c_warm_box and c_cold_box
        assert c_hot_box["y"] < c_warm_box["y"] < c_cold_box["y"]

        # 2) Promote Alpha Cold -> Hot on Unified Profile /people/{c_cold}
        driver.open_person(c_cold)
        main = _main(driver.page)
        inline_hot = main.get_by_role("radio", name=re.compile(r"^Hot$", re.IGNORECASE)).or_(
            main.get_by_role("button", name=re.compile(r"^Hot$", re.IGNORECASE))
        )
        if inline_hot.count() > 0 and inline_hot.first.is_visible():
            inline_hot.first.click()
        else:
            details_tab = (
                main.get_by_role("tab", name=re.compile(r"^Details$", re.IGNORECASE))
                .or_(main.get_by_role("button", name=re.compile(r"^Details$", re.IGNORECASE)))
            ).first
            details_tab.wait_for(state="visible", timeout=10_000)
            details_tab.click()
            edit_btn = main.get_by_role("button", name=re.compile(r"^Edit(?:\s+details)?$", re.IGNORECASE)).first
            edit_btn.wait_for(state="visible", timeout=10_000)
            edit_btn.click()
            _select_form_choice_required(
                main,
                driver.page,
                button_re=re.compile(r"^Hot$", re.IGNORECASE),
                field_re=re.compile(r"heat|rating|warmth", re.IGNORECASE),
                option_re=re.compile(r"^Hot\b", re.IGNORECASE),
                field_desc="profile rating='hot'",
            )
            save_btn = main.get_by_role("button", name=re.compile(r"^Save(?:\s+changes)?$", re.IGNORECASE)).first
            save_btn.wait_for(state="visible", timeout=8_000)
            save_btn.click()

        deadline = time.monotonic() + 6.0
        persisted_rating = None
        while time.monotonic() < deadline:
            persisted_rating = ibo_sess.select("people", columns="rating", filters={"id": f"eq.{c_cold}"}).data[0]["rating"]
            if persisted_rating == "hot":
                break
            time.sleep(0.15)
        assert persisted_rating == "hot", f"Expected rating='hot' persisted after profile edit; got {persisted_rating!r}"

        # 3) Verify /people?seg=contacts Heat filter includes both Zulu Hot & promoted Alpha Cold, excludes Bravo Warm
        driver.open_people(seg="contacts")
        search = _main(driver.page).get_by_role("searchbox").or_(_main(driver.page).locator("input[type='search']")).first
        search.wait_for(state="visible", timeout=10_000)
        search.fill(unique_tag)
        driver.page.wait_for_timeout(250)
        before_heat = parse_qs(urlsplit(driver.page.url).query)
        _select_filter_option(
            driver.page,
            re.compile(r"heat|rating|warmth", re.IGNORECASE),
            re.compile(r"^Hot\b", re.IGNORECASE),
            direct_chip_re=re.compile(r"^Hot$", re.IGNORECASE),
        )
        _assert_filter_synced_to_url(driver.page, before_heat, context="Hot heat")
        _main(driver.page).get_by_text(n_hot).first.wait_for(state="visible", timeout=8_000)
        _main(driver.page).get_by_text(n_cold).first.wait_for(state="visible", timeout=8_000)
        assert _main(driver.page).get_by_text(n_warm).count() == 0

        # 4) Verify Recruiting board re-sorted promoted Alpha Cold strictly above Bravo Warm
        driver.open_pipeline(board="recruiting")
        _wait_board_ready(driver.page)
        _scope_switch(driver.page, "mine").click()
        driver.page.wait_for_timeout(200)
        rec_col_after = _column_by_key(driver.page, "contact")
        _expand_column(rec_col_after)
        promoted_box = _card_in_column(rec_col_after, n_cold).bounding_box()
        warm_box_after = _card_in_column(rec_col_after, n_warm).bounding_box()
        assert promoted_box and warm_box_after
        assert promoted_box["y"] < warm_box_after["y"], (
            f"Expected promoted Hot card ({promoted_box['y']}) above Warm ({warm_box_after['y']})."
        )
        driver.assert_sensitive(["name"], forbidden_raw_values=[n_hot, n_warm, n_cold, *SEEDED_SECRET_IDS])
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)
    finally:
        _cleanup_person(ibo_sess, c_hot)
        _cleanup_person(ibo_sess, c_warm)
        _cleanup_person(ibo_sess, c_cold)


@pytest.mark.tier3
@pytest.mark.feature("F15", "F16", "F5")
@pytest.mark.mobile
@pytest.mark.mode("supabase")
def test_t3_26_mobile_home_inbox_card_feedback_deeplink_and_inline_reply(
    app_session: Any,
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Mobile 375x812: Home InboxCard unread feedback reply deep-links directly to /inbox?feedback=<id> & replies inline."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_msg = f"Mobile home feedback {unique_tag}"
    admin_reply = f"Mobile admin reply {unique_tag}"
    member_reply = f"Mobile follow-up {unique_tag}"
    fb_id: str | None = None
    try:
        fb_resp = apprentice_sess.insert(
            "feedback",
            {"message": fb_msg, "context": {"route": "/pipeline"}},
        )
        assert fb_resp.ok and fb_resp.data
        fb_id = str(fb_resp.data[0]["id"])

        admin_sess.update(
            "feedback",
            {"status": "planned", "outcome_reason": f"Mobile planned {unique_tag}"},
            filters={"id": f"eq.{fb_id}"},
        )
        admin_sess.insert(
            "feedback_replies",
            {"feedback_id": fb_id, "body": admin_reply},
        )

        # Open Home / on Mobile 375x812 and click the exact unread notification inside InboxCard (zero open_inbox fallback)
        driver = app_session("apprentice", viewport="mobile")
        driver.goto("/")
        driver.dismiss_apprentice_notice()
        driver.assert_healthy(check_overflow=True)

        inbox_list = driver.page.locator("ul[aria-label='Latest unread notifications']").first
        inbox_list.wait_for(state="visible", timeout=15_000)
        fb_row = inbox_list.locator("li").filter(has_text=admin_reply).first
        fb_row.wait_for(state="visible", timeout=10_000)
        fb_ctrl = fb_row.locator("a, button").first
        fb_ctrl.wait_for(state="visible", timeout=8_000)
        fb_ctrl.click()

        # Must navigate directly to /inbox?feedback=<fb_id>
        driver.page.wait_for_url(re.compile(r"/inbox\b"), timeout=15_000)
        driver.wait_app_ready()
        parsed = urlsplit(driver.page.url)
        assert parsed.path.rstrip("/") == "/inbox"
        assert parse_qs(parsed.query).get("feedback") == [fb_id]

        # Inline/drawer thread displays original feedback + admin reply and accepts mobile reply
        thread = _locate_inbox_feedback_thread(driver.page, admin_reply)
        assert fb_msg in thread.inner_text()
        reply_box = thread.locator("textarea:visible").last
        reply_box.wait_for(state="visible", timeout=8_000)
        reply_box.fill(member_reply)
        send_btn = thread.get_by_role("button", name=re.compile(r"^(?:Send|Reply)\b", re.IGNORECASE)).last
        send_btn.wait_for(state="visible", timeout=8_000)
        send_btn.click()

        deadline = time.monotonic() + 6.0
        saved = False
        while time.monotonic() < deadline:
            replies = admin_sess.select(
                "feedback_replies",
                columns="id,body",
                filters={"feedback_id": f"eq.{fb_id}"},
            ).data
            if any(member_reply in str(r.get("body") or "") for r in replies or []):
                saved = True
                break
            time.sleep(0.15)
        assert saved, f"Expected mobile inline reply {member_reply!r} persisted in feedback_replies."

        assert urlsplit(driver.page.url).path.rstrip("/") == "/inbox"
        driver.assert_healthy(check_overflow=True)
        driver.assert_sensitive(
            ("name", "message"),
            forbidden_raw_values=(fb_msg, admin_reply, member_reply, *SEEDED_SECRET_IDS),
        )
        assert_page_brand_neutral(driver.page)
    finally:
        if fb_id:
            admin_sess.update("feedback", {"status": "done"}, filters={"id": f"eq.{fb_id}"}, raise_for_status=False)
            apprentice_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)
            admin_sess.delete("notifications", filters={"ref_id": f"eq.{fb_id}"}, raise_for_status=False)
