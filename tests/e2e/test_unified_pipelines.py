"""Opaque-box E2E tests for Unified Pipelines (F9), Adaptive Goal Header (F10),
and Inline Milestone Conversions + Interactive Hotspots Breakdown (F11).

Covers Tiers 1 & 2 across Customer Pipeline and Recruiting Pipeline on the
single ``/pipeline`` surface using strictly public user sessions and browser
interactions. All tests are 100% brand-neutral and clean up every mutation
deterministically in LIFO order.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers.brand_guard import assert_page_brand_neutral
from helpers.personas import SEEDED_FIXTURES, WORKSPACE_ID, get_persona

if TYPE_CHECKING:
    from helpers.app_driver import AppDriver
    from helpers.supabase_opaque import SupabaseSession
    from playwright.sync_api import Locator, Page


# ======================================================================
# Module-local opaque-box UI & Supabase helpers (DRY)
# ======================================================================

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
_GOAL_TRIGGER_RE = re.compile(
    r"edit.*goal|set.*goal|change.*goal|\bgoal\b|^\d+$|[/]\s*\d+",
    re.IGNORECASE,
)
_PIPELINE_CONTROL_RE = re.compile(
    r"^\s*(?:Customer(?:\s+pipeline)?|Recruiting(?:\s+pipeline)?|"
    r"Whole\s+(?:team|business)|Just\s+(?:you|mine|me)|Board|List)\s*$",
    re.IGNORECASE,
)
_GOAL_TEXT_RE = re.compile(r"\bgoal\b|[/]\s*\d+", re.IGNORECASE)


def _main(page: Page) -> Locator:
    return page.locator("main#main")


def _url_query(page: Page) -> dict[str, list[str]]:
    return parse_qs(urlsplit(page.url).query)


def _url_path(page: Page) -> str:
    return urlsplit(page.url).path.rstrip("/") or "/"


def _segment_control(root: Locator, pattern: re.Pattern[str]) -> Locator:
    """Locate a segmented control option rendered as tab, radio, or button."""
    return (
        root.get_by_role("tab", name=pattern)
        .or_(root.get_by_role("radio", name=pattern))
        .or_(root.get_by_role("button", name=pattern))
    )


def _is_control_active(locator: Locator) -> bool:
    for attr in ("aria-selected", "aria-checked", "aria-pressed"):
        if locator.get_attribute(attr) == "true":
            return True
    state = (locator.get_attribute("data-state") or "").lower()
    return state in ("active", "on", "checked")


def _board_switch(page: Page, board: Literal["customer", "recruiting"]) -> Locator:
    pattern = _CUSTOMER_BOARD_RE if board == "customer" else _RECRUITING_BOARD_RE
    return _segment_control(_main(page), pattern).first


def _scope_switch(page: Page, scope: Literal["team", "mine"]) -> Locator:
    pattern = _TEAM_SCOPE_RE if scope == "team" else _MINE_SCOPE_RE
    return _segment_control(_main(page), pattern).first


def _view_switch(page: Page, view: Literal["board", "list"]) -> Locator:
    pattern = _BOARD_VIEW_RE if view == "board" else _LIST_VIEW_RE
    return _segment_control(_main(page), pattern).first


def _wait_board_ready(page: Page, *, timeout_ms: int = 12_000) -> None:
    """Wait until pipeline columns or list rows are visible inside ``main#main``."""
    main = _main(page)
    surface = main.locator(
        "[data-drop-column], table, [role='table'], [aria-label*='pipeline' i]"
    ).first
    surface.wait_for(state="visible", timeout=timeout_ms)


def _expand_all_truncated_columns(page: Page) -> None:
    """Expand any desktop ``+N more`` column truncation buttons so all cards are visible."""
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


def _wait_visible_overlay(page: Page, *, timeout_ms: int = 10_000) -> Locator:
    """Wait for a visible dialog or non-tooltip Radix popper, preferring ``[role='dialog']``."""
    combined = page.locator(
        "[role='dialog']:visible, "
        "[data-radix-popper-content-wrapper]:visible:not(:has([role='tooltip']))"
    )
    combined.first.wait_for(state="visible", timeout=timeout_ms)
    dialogs = page.locator("[role='dialog']:visible")
    if dialogs.count() > 0:
        return dialogs.last
    return page.locator(
        "[data-radix-popper-content-wrapper]:visible:not(:has([role='tooltip']))"
    ).last


def _has_non_button_goal_context(loc: Locator) -> bool:
    """Return True if ``loc`` has visible goal/numeric text outside child ``<button>`` elements."""
    return bool(
        loc.evaluate(
            """(el) => {
                const full = (el.innerText || "").trim();
                if (/\\d/.test(full)) return true;
                const clone = el.cloneNode(true);
                for (const btn of clone.querySelectorAll("button")) {
                    btn.remove();
                }
                const nonBtn = (clone.textContent || "").trim();
                return nonBtn.length > 0 && /\\b(?:goal|target|meeting|plan|month|progress|inherit)\\b/i.test(nonBtn);
            }"""
        )
    )


def _has_goal_control(loc: Locator) -> bool:
    """Return True if ``loc`` contains a visible non-switcher button or input."""
    return (
        loc.locator("button:visible").filter(has_not_text=_PIPELINE_CONTROL_RE).count() > 0
        or loc.locator("input:visible").count() > 0
    )


def _goal_header(page: Page) -> Locator:
    """Locate the adaptive top goal header container inside ``main#main``."""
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

        # Precompute ancestor attributes once; prioritize 4 tiers while preferring containers
        # that do not wrap both scope switchers (tiers 1-3 before relaxing to tier 4).
        annotated: list[tuple[Locator, bool, bool, bool, bool]] = []
        for anc_el in safe_ancestors:
            text = anc_el.inner_text()
            annotated.append(
                (
                    anc_el,
                    _wraps_both_scope_switchers(anc_el),
                    bool(re.search(r"\bgoal\b", text, re.IGNORECASE)),
                    bool(_GOAL_TEXT_RE.search(text)),
                    _has_goal_control(anc_el),
                )
            )

        for allow_scope_switchers in (False, True):
            pool = [item for item in annotated if allow_scope_switchers or not item[1]]
            # Tier 1: literal "goal" word + edit/input control
            for anc_el, _, has_goal_word, _, has_control in pool:
                if has_goal_word and has_control:
                    return anc_el
            # Tier 2: ratio/goal text (e.g. "12 / 80") + edit/input control
            for anc_el, _, _, has_goal_text, has_control in pool:
                if has_goal_text and has_control:
                    return anc_el
            # Tier 3: literal "goal" word (e.g. read-only downline goal header without edit button)
            for anc_el, _, has_goal_word, _, _ in pool:
                if has_goal_word:
                    return anc_el

        # Tier 4: any goal text or control (preferring non-scope-switcher container first)
        for allow_scope_switchers in (False, True):
            pool = [item for item in annotated if allow_scope_switchers or not item[1]]
            for anc_el, _, _, has_goal_text, has_control in pool:
                if has_goal_text or has_control:
                    return anc_el

        non_scope = [item[0] for item in annotated if not item[1]]
        if non_scope:
            return non_scope[-1]
        if safe_ancestors:
            return safe_ancestors[-1]
        return pb.first.locator("xpath=..")

    fallback = (
        main.locator("section, header, div")
        .filter(
            has_text=re.compile(
                r"(?:team|personal|your)?\s*goal|set\s+a?\s*(?:personal\s+)?goal",
                re.IGNORECASE,
            )
        )
        .filter(has_not=page.locator(excluded_descendants))
    )
    count = fallback.count()
    if count > 0:
        # Walk innermost -> outermost (reverse DOM order), skipping board-switcher wrappers.
        innermost_visible: list[tuple[Locator, bool, bool, bool]] = []
        for idx in range(count - 1, -1, -1):
            cand = fallback.nth(idx)
            if not cand.is_visible():
                continue
            if _wraps_both_board_switchers(cand):
                continue
            innermost_visible.append(
                (
                    cand,
                    _wraps_both_scope_switchers(cand),
                    _has_goal_control(cand),
                    _has_non_button_goal_context(cand),
                )
            )

        # Pass 1: container with both a goal control and non-button goal/numeric text
        # (skips pure button-wrapper divs like `<div><button>Edit goal</button></div>`).
        for allow_scope_switchers in (False, True):
            for cand, wraps_scope, has_control, has_context in innermost_visible:
                if (allow_scope_switchers or not wraps_scope) and has_control and has_context:
                    return cand

        # Pass 2: unset CTA banner whose only content is the action button (e.g. "Set a personal goal").
        for allow_scope_switchers in (False, True):
            for cand, wraps_scope, has_control, _ in innermost_visible:
                if (allow_scope_switchers or not wraps_scope) and has_control:
                    return cand

        # Pass 3: read-only text-only goal header with no buttons.
        for allow_scope_switchers in (False, True):
            for cand, wraps_scope, _, _ in innermost_visible:
                if allow_scope_switchers or not wraps_scope:
                    return cand

    return main


def _goal_number_visible(header: Locator, expected: int) -> bool:
    """Check whether the active goal header displays ``expected`` (text or progressbar max)."""
    pb = header.get_by_role("progressbar")
    if pb.count() > 0:
        vmax = pb.first.get_attribute("aria-valuemax")
        if vmax is not None and vmax.strip() == str(expected):
            return True
    text = header.inner_text()
    return bool(re.search(rf"(?<!\d){expected}(?!\d)", text))


def _find_inline_goal_editor(page: Page) -> Locator | None:
    """Locate a mounted inline goal editor inside ``main#main`` outside board columns and tables."""
    main = _main(page)
    excluded_descendants = "[data-drop-column], table, [role='table']"
    numeric_sel = "input[type='number']:visible, input[inputmode='numeric']:visible"
    text_sel = "input[type='text']:visible"

    for inp_sel in (numeric_sel, text_sel):
        inline_form = (
            main.locator("form:visible")
            .filter(has=page.locator(inp_sel))
            .filter(has_not=page.locator(excluded_descendants))
        )
        if inline_form.count() > 0:
            return inline_form.first

    non_board_inputs = main.locator(
        "input[type='number']:visible:not([data-drop-column] input):not(table input):not([role='table'] input), "
        "input[inputmode='numeric']:visible:not([data-drop-column] input):not(table input):not([role='table'] input)"
    )
    if non_board_inputs.count() == 0:
        non_board_inputs = main.locator(
            "input[type='text']:visible:not([data-drop-column] input):not(table input):not([role='table'] input)"
        )
    if non_board_inputs.count() > 0:
        inp = non_board_inputs.first
        current = inp
        best: Locator = main
        for _ in range(4):
            anc = current.locator("xpath=..")
            if anc.count() == 0:
                break
            anc_el = anc.first
            is_root = bool(anc_el.evaluate("el => el.matches('main, body, html')"))
            if is_root or anc_el.locator(excluded_descendants).count() > 0:
                break
            best = anc_el
            if anc_el.locator("button:visible").filter(has_not_text=_PIPELINE_CONTROL_RE).count() > 0:
                return anc_el
            current = anc_el
        return best
    return None


def _open_goal_editor(page: Page) -> Locator:
    """Open the inline goal editor in the top goal header and return the editor container."""
    header = _goal_header(page)
    header.wait_for(state="visible", timeout=10_000)

    # Already an inline input visible?
    direct_input = header.locator("input[type='number'], input[inputmode='numeric'], input[type='text']")
    if direct_input.count() > 0 and direct_input.first.is_visible():
        return header

    trigger = header.get_by_role("button", name=_GOAL_TRIGGER_RE).filter(
        has_not_text=_PIPELINE_CONTROL_RE
    )
    if trigger.count() == 0:
        trigger = header.locator("button:visible").filter(has_not_text=_PIPELINE_CONTROL_RE)
    assert trigger.count() > 0, f"Goal header has no editable trigger button: {header.inner_text()!r}"
    trigger.first.click()
    page.wait_for_timeout(150)

    if direct_input.count() > 0 and direct_input.first.is_visible():
        return header

    dialogs = page.locator("[role='dialog']:visible")
    if dialogs.count() > 0:
        return dialogs.last
    popover = page.locator(
        "[data-radix-popper-content-wrapper]:visible:not(:has([role='tooltip']))"
    )
    if popover.count() > 0:
        return popover.last

    # If entering inline edit mode unmounted the progressbar or unset-CTA wrapper,
    # locate the newly mounted inline form/input inside main#main outside the board/table.
    inline_editor = _find_inline_goal_editor(page)
    if inline_editor is not None:
        return inline_editor
    return header


def _submit_goal_value(page: Page, raw_value: str) -> None:
    """Open the inline goal editor, enter ``raw_value``, and submit."""
    editor = _open_goal_editor(page)
    inp = editor.locator("input[type='number'], input[inputmode='numeric'], input[type='text']").first
    inp.wait_for(state="visible", timeout=8_000)
    inp.fill(raw_value)
    save_btn = editor.get_by_role("button", name=re.compile(r"^\s*(?:save|done|apply|set)\s*$", re.IGNORECASE))
    if save_btn.count() > 0 and save_btn.first.is_visible():
        if save_btn.first.is_enabled():
            save_btn.first.click()
    else:
        inp.press("Enter")
    page.wait_for_timeout(350)


def _clear_goal_via_ui(page: Page) -> None:
    """Clear the active inline goal via UI Clear/Reset control or empty submit."""
    editor = _open_goal_editor(page)
    clear_btn = editor.get_by_role(
        "button",
        name=re.compile(r"clear|reset|remove|use\s+(?:upline|default)|inherit", re.IGNORECASE),
    )
    if clear_btn.count() > 0 and clear_btn.first.is_visible():
        clear_btn.first.click()
        page.wait_for_timeout(350)
        return

    inp = editor.locator("input[type='number'], input[inputmode='numeric'], input[type='text']").first
    inp.wait_for(state="visible", timeout=8_000)
    inp.fill("")
    save_btn = editor.get_by_role("button", name=re.compile(r"^\s*(?:save|done|apply|set)\s*$", re.IGNORECASE))
    if save_btn.count() > 0 and save_btn.first.is_visible() and save_btn.first.is_enabled():
        save_btn.first.click()
    else:
        inp.press("Enter")
    page.wait_for_timeout(350)


def _inline_conversion_chips(page: Page) -> Locator:
    """Locate interactive inline milestone conversion chips inside ``main#main``."""
    main = _main(page)
    labeled = main.get_by_role("button", name=_CONVERSION_LABEL_RE).filter(
        has_not_text=_HOTSPOTS_BTN_RE
    )
    if labeled.count() >= 3:
        return labeled

    # Fall back to visible rate-text chips outside [data-drop-column]
    outside_col_rates = main.locator(
        "button:visible:not([data-drop-column] button)"
    ).filter(has_text=_RATE_TEXT_RE)
    if outside_col_rates.count() >= 3:
        return outside_col_rates
    if labeled.count() > 0 and outside_col_rates.count() > 0:
        return labeled.or_(outside_col_rates)

    # Final fallback if unlabeled milestone rate chips sit inside column headers
    any_rates = main.locator("button:visible").filter(has_text=_RATE_TEXT_RE)
    if any_rates.count() >= 3:
        return any_rates
    if labeled.count() > 0 and any_rates.count() > 0:
        return labeled.or_(any_rates)
    return any_rates if any_rates.count() > 0 else labeled


def _open_hotspots(page: Page) -> Locator:
    """Click an inline conversion chip (or standalone hotspots button) and return the open overlay."""
    chips = _inline_conversion_chips(page)
    if chips.count() > 0:
        chips.first.click()
    else:
        hotspots_btn = _main(page).get_by_role("button", name=_HOTSPOTS_BTN_RE)
        assert hotspots_btn.count() > 0, "Expected at least one inline conversion chip or Hotspots trigger on /pipeline."
        hotspots_btn.first.click()
    overlay = _wait_visible_overlay(page, timeout_ms=10_000)
    page.wait_for_timeout(200)
    return overlay


def _date_window(days_back: int = 180) -> tuple[str, str]:
    """Return ``(date_from, date_to)`` as Postgres ``date`` strings (``YYYY-MM-DD``)."""
    today = date.today()
    return (today - timedelta(days=days_back)).isoformat(), today.isoformat()


def _delete_contact_moves(session: SupabaseSession, contact_id: str) -> None:
    """Undo all ``pipeline_moves`` and ``customer_moves`` for ``contact_id`` in LIFO order.

    Deleting ``public.people`` cascades cards/tasks/notes but NOT move history
    tables (no FK), so moves must be explicitly undone latest-first to keep
    funnel conversion counts completely clean across test runs.
    """
    for table, col in (("pipeline_moves", "person_id"), ("customer_moves", "entry_id")):
        resp = session.select(
            table,
            columns="id",
            filters={col: f"eq.{contact_id}"},
            order="moved_at.desc,id.desc",
            raise_for_status=False,
        )
        if not resp.ok or not isinstance(resp.data, list):
            continue
        remaining = [str(row["id"]) for row in resp.data if isinstance(row, dict) and row.get("id")]
        # Up to len(remaining) passes handle same-millisecond timestamps safely
        for _ in range(len(remaining) + 1):
            if not remaining:
                break
            progressed = False
            next_remaining: list[str] = []
            for move_id in remaining:
                del_resp = session.delete(
                    table,
                    filters={"id": f"eq.{move_id}"},
                    raise_for_status=False,
                )
                deleted = del_resp.ok and isinstance(del_resp.data, list) and len(del_resp.data) > 0
                if deleted:
                    progressed = True
                else:
                    next_remaining.append(move_id)
            remaining = next_remaining
            if not progressed:
                break


def _cleanup_contact(session: SupabaseSession, contact_id: str) -> None:
    """Zero-leak teardown for an ephemeral contact: restore, undo moves LIFO, delete (or archive)."""
    session.restore_contact(contact_id, raise_for_status=False)
    _delete_contact_moves(session, contact_id)
    del_resp = session.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)
    deleted = del_resp.ok and isinstance(del_resp.data, list) and len(del_resp.data) > 0
    if not deleted:
        session.archive_contact(contact_id, raise_for_status=False)


def _create_ephemeral_contact(
    session: SupabaseSession,
    unique_tag: str,
    *,
    suffix: str = "c",
    biz_class: str = "prospect",
    list_tier: str = "A",
    rating: str = "warm",
    add_cleanup: Callable[[Callable[[], Any]], None] | None = None,
) -> tuple[str, str]:
    """Insert a tagged contact in ``public.people`` and register zero-leak cleanup."""
    contact_id = f"e2e-{unique_tag}-{suffix}"
    contact_name = f"E2E Contact {unique_tag} {suffix}"
    session.insert(
        "people",
        {
            "id": contact_id,
            "workspace_id": WORKSPACE_ID,
            "name": contact_name,
            "email": f"{unique_tag}-{suffix}@example.com",
            "biz_class": biz_class,
            "owner_id": session.persona.person_id,
            "sponsor_id": session.persona.person_id,
            "list_tier": list_tier,
            "rating": rating,
        },
    )
    if add_cleanup is not None:
        add_cleanup(lambda: _cleanup_contact(session, contact_id))
    return contact_id, contact_name


def _snapshot_goals(session: SupabaseSession) -> dict[str, Any] | None:
    pid = session.persona.person_id
    resp = session.select(
        "pipeline_team_settings",
        columns=(
            "person_id,workspace_id,mg1_goal,customer_meeting_goal,"
            "personal_mg1_goal,personal_customer_meeting_goal"
        ),
        filters={"person_id": f"eq.{pid}"},
    )
    rows = resp.data or []
    return dict(rows[0]) if rows else None


def _restore_goals(session: SupabaseSession, snapshot: dict[str, Any] | None) -> None:
    pid = session.persona.person_id
    if snapshot is None:
        session.delete(
            "pipeline_team_settings",
            filters={"person_id": f"eq.{pid}"},
            raise_for_status=False,
        )
    else:
        session.upsert(
            "pipeline_team_settings",
            {
                "person_id": pid,
                "workspace_id": snapshot.get("workspace_id") or WORKSPACE_ID,
                "mg1_goal": snapshot.get("mg1_goal"),
                "customer_meeting_goal": snapshot.get("customer_meeting_goal"),
                "personal_mg1_goal": snapshot.get("personal_mg1_goal"),
                "personal_customer_meeting_goal": snapshot.get("personal_customer_meeting_goal"),
            },
            on_conflict="person_id",
            raise_for_status=False,
        )


def _register_goal_restore(
    session: SupabaseSession,
    add_cleanup: Callable[[Callable[[], Any]], None],
) -> dict[str, Any] | None:
    snapshot = _snapshot_goals(session)
    add_cleanup(lambda: _restore_goals(session, snapshot))
    return snapshot


def _assert_no_pipeline_clutter(page: Page) -> None:
    """Assert removed legacy controls (Teams dropdown, Add prospect, Conversions tab, top KPI strip) are absent."""
    main = _main(page)
    assert main.get_by_role("combobox", name=re.compile(r"leader.?s?\s+team|teams?", re.IGNORECASE)).count() == 0, (
        "Removed Teams dropdown should not appear on /pipeline."
    )
    assert main.get_by_role(
        "button",
        name=re.compile(r"^\s*(?:all\s+)?teams?\s*$|leader.?s?\s+team", re.IGNORECASE),
    ).count() == 0, "Removed Teams button should not appear on /pipeline."
    assert main.get_by_role("button", name=re.compile(r"add\s+(?:prospect|someone)", re.IGNORECASE)).count() == 0, (
        "Removed Add prospect button should not appear on /pipeline."
    )
    assert main.get_by_role("tab", name=re.compile(r"conversions", re.IGNORECASE)).count() == 0, (
        "Removed Conversions tab should not appear on /pipeline."
    )
    assert main.get_by_role("link", name=re.compile(r"^\s*Conversions\s*$", re.IGNORECASE)).count() == 0, (
        "Removed Conversions link should not appear on /pipeline."
    )
    assert main.get_by_role("button", name=re.compile(r"^\s*Conversions\s*$", re.IGNORECASE)).count() == 0, (
        "Removed Conversions button should not appear on /pipeline."
    )
    assert main.get_by_text(re.compile(r"In your pipeline now", re.IGNORECASE)).count() == 0, (
        "Removed redundant top metric card 'In your pipeline now' should not appear on /pipeline."
    )
    assert main.get_by_text(
        re.compile(r"\b(?:vs|same as)\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b", re.IGNORECASE)
    ).count() == 0, "Removed redundant month-vs-month KPI strip should not appear on /pipeline."


# ======================================================================
# Feature F9 — Merged Ultra-Clean Unified Pipelines (/pipeline)
# 6 Tier 1 + 6 Tier 2 = 12 tests
# ======================================================================


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_t1_switch_customer_and_recruiting_pipelines(app_session: Callable[..., AppDriver]) -> None:
    """Single /pipeline surface cleanly switches between Customer Pipeline and Recruiting Pipeline."""
    driver = app_session("leader")
    page = driver.page
    driver.open_pipeline()
    _wait_board_ready(page)

    customer_btn = _board_switch(page, "customer")
    recruiting_btn = _board_switch(page, "recruiting")
    customer_btn.wait_for(state="visible")
    recruiting_btn.wait_for(state="visible")

    customer_btn.click()
    _wait_board_ready(page)
    _expand_all_truncated_columns(page)
    query = _url_query(page)
    assert _is_control_active(customer_btn) or query.get("board") == ["customer"]
    main_text = _main(page).inner_text()
    assert "Not contacted yet" in main_text
    assert "Ready to revisit" in main_text
    assert SEEDED_FIXTURES["customers"]["c1"]["name"] in main_text

    recruiting_btn.click()
    _wait_board_ready(page)
    _expand_all_truncated_columns(page)
    query = _url_query(page)
    assert _is_control_active(recruiting_btn) or query.get("board") == ["recruiting"]
    rec_text = _main(page).inner_text()
    assert "Not contacted yet" in rec_text
    assert "Ready to revisit" in rec_text
    assert SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"] in rec_text

    assert_page_brand_neutral(page)
    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(
            SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"],
            get_persona("leader").name,
        ),
    )
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_t1_switch_whole_team_and_just_you_scope(app_session: Callable[..., AppDriver]) -> None:
    """Whole Team | Just You scope toggle filters downline cards cleanly on both pipelines."""
    driver = app_session("leader")
    page = driver.page
    own_customer = SEEDED_FIXTURES["customers"]["c1"]["name"]  # Grace Lin (owner 1)
    downline_customer = SEEDED_FIXTURES["customers"]["c8"]["name"]  # Kofi Mensah (owner 4)

    driver.open_pipeline(board="customer")
    _wait_board_ready(page)

    team_btn = _scope_switch(page, "team")
    mine_btn = _scope_switch(page, "mine")
    team_btn.wait_for(state="visible")
    mine_btn.wait_for(state="visible")

    team_btn.click()
    page.wait_for_timeout(150)
    _expand_all_truncated_columns(page)
    team_text = _main(page).inner_text()
    assert own_customer in team_text
    assert downline_customer in team_text

    mine_btn.click()
    page.wait_for_timeout(150)
    _expand_all_truncated_columns(page)
    mine_text = _main(page).inner_text()
    assert _is_control_active(mine_btn)
    assert own_customer in mine_text
    assert downline_customer not in mine_text

    # Repeat scope toggle on Recruiting pipeline
    _board_switch(page, "recruiting").click()
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    _expand_all_truncated_columns(page)
    assert "Carlos Rivera" in _main(page).inner_text()

    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    _expand_all_truncated_columns(page)
    rec_mine_text = _main(page).inner_text()
    assert SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"] in rec_mine_text
    assert "Carlos Rivera" not in rec_mine_text

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_t1_toggle_board_and_list_view_both_pipelines(app_session: Callable[..., AppDriver]) -> None:
    """Board | List toggle renders structured rows on both Customer and Recruiting pipelines."""
    driver = app_session("leader")
    page = driver.page
    main = _main(page)

    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    assert main.locator("[data-drop-column]").count() >= 4

    list_btn = _view_switch(page, "list")
    board_btn = _view_switch(page, "board")
    list_btn.click()
    page.wait_for_timeout(200)
    assert _is_control_active(list_btn) or main.locator("table, [role='table']").count() > 0
    assert main.locator("[data-drop-column]").count() == 0
    list_text = main.inner_text()
    assert SEEDED_FIXTURES["customers"]["c1"]["name"] in list_text
    assert SEEDED_FIXTURES["customers"]["c2"]["name"] in list_text

    board_btn.click()
    _wait_board_ready(page)
    assert main.locator("[data-drop-column]").count() >= 4

    # Repeat on Recruiting pipeline
    _board_switch(page, "recruiting").click()
    _wait_board_ready(page)
    _view_switch(page, "list").click()
    page.wait_for_timeout(200)
    assert main.locator("[data-drop-column]").count() == 0
    rec_list_text = main.inner_text()
    assert SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"] in rec_list_text
    assert "Carlos Rivera" in rec_list_text

    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(
            SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"],
            "Carlos Rivera",
        ),
    )
    _view_switch(page, "board").click()
    _wait_board_ready(page)
    assert main.locator("[data-drop-column]").count() >= 4
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_t1_removed_clutter_controls_absent(app_session: Callable[..., AppDriver]) -> None:
    """Teams dropdown, Add prospect button, Conversions tab, and redundant KPI strip are absent."""
    driver = app_session("leader")
    page = driver.page

    for board in ("customer", "recruiting"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _assert_no_pipeline_clutter(page)
        assert_page_brand_neutral(page)
        driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_t1_deep_link_downline_customer_and_recruiting_boards(
    app_session: Callable[..., AppDriver],
) -> None:
    """Deep-linking /pipeline?board=...&person=<id> renders the downline's isolated board."""
    driver = app_session("leader")
    page = driver.page
    jamal = get_persona("apprentice")  # person_id = "4"

    driver.open_pipeline(board="customer", person=jamal.person_id)
    _wait_board_ready(page)
    _expand_all_truncated_columns(page)
    query = _url_query(page)
    assert query.get("board") == ["customer"]
    assert query.get("person") == [jamal.person_id]
    cust_text = _main(page).inner_text()
    assert jamal.name in cust_text
    assert SEEDED_FIXTURES["customers"]["c8"]["name"] in cust_text  # Kofi Mensah (owner 4)
    assert SEEDED_FIXTURES["customers"]["c1"]["name"] not in cust_text  # Grace Lin (owner 1)

    driver.assert_sensitive(("name",), forbidden_raw_values=(jamal.name, SEEDED_FIXTURES["customers"]["c8"]["name"]))

    driver.open_pipeline(board="recruiting", person=jamal.person_id)
    _wait_board_ready(page)
    _expand_all_truncated_columns(page)
    query = _url_query(page)
    assert query.get("board") == ["recruiting"]
    assert query.get("person") == [jamal.person_id]
    rec_text = _main(page).inner_text()
    assert jamal.name in rec_text
    assert "Carlos Rivera" in rec_text
    assert SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"] not in rec_text

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F9")
@pytest.mark.visual
def test_f9_t1_pipeline_pii_redaction_and_brand_neutrality(app_session: Callable[..., AppDriver]) -> None:
    """All 4 board/layout combinations mark visible names with <Sensitive> and stay brand-neutral."""
    driver = app_session("leader")
    page = driver.page
    leader_name = get_persona("leader").name

    combos = (
        (
            "customer",
            (
                SEEDED_FIXTURES["customers"]["c1"]["name"],
                SEEDED_FIXTURES["customers"]["c2"]["name"],
                leader_name,
            ),
        ),
        (
            "recruiting",
            (
                SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"],
                SEEDED_FIXTURES["referral_sources"]["recruiting_leader"]["name"],
                leader_name,
            ),
        ),
    )

    for board, forbidden_names in combos:
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _expand_all_truncated_columns(page)
        driver.assert_sensitive(("name",), forbidden_raw_values=forbidden_names)
        assert_page_brand_neutral(page)
        driver.assert_healthy()

        _view_switch(page, "list").click()
        page.wait_for_timeout(200)
        driver.assert_sensitive(("name",), forbidden_raw_values=forbidden_names)
        assert_page_brand_neutral(page)
        driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.mode("supabase")
def test_f9_t2_archived_contacts_excluded_from_boards_and_lists(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Archived contacts (A5) are excluded from both boards and list views and reappear on restore."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess,
        unique_tag,
        suffix="arch",
        biz_class="prospect",
        list_tier="A",
        rating="hot",
        add_cleanup=driver.add_cleanup,
    )
    leader_sess.move_customer_card(cid, "contact")
    leader_sess.move_pipeline_card(cid, "contact")

    # Archive the contact
    leader_sess.archive_contact(cid)

    for board in ("customer", "recruiting"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _scope_switch(page, "mine").click()
        page.wait_for_timeout(150)
        _expand_all_truncated_columns(page)
        assert cname not in _main(page).inner_text(), f"Archived contact leaked onto {board} board."

        _view_switch(page, "list").click()
        page.wait_for_timeout(150)
        assert cname not in _main(page).inner_text(), f"Archived contact leaked onto {board} list view."

    # Restore and confirm reappearance on both boards
    leader_sess.restore_contact(cid)
    for board in ("customer", "recruiting"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _scope_switch(page, "mine").click()
        page.wait_for_timeout(150)
        _expand_all_truncated_columns(page)
        assert cname in _main(page).inner_text(), f"Restored contact missing from {board} board."

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f9_t2_new_apprentice_defaults_to_customer_and_recruiting_locked(
    app_session: Callable[..., AppDriver],
) -> None:
    """new_apprentice ('700') defaults to Customer Pipeline and has Recruiting locked until first_sponsor."""
    driver = app_session("new_apprentice")
    page = driver.page
    driver.open_pipeline()
    _wait_board_ready(page)
    _expand_all_truncated_columns(page)

    main = _main(page)
    cust_text = main.inner_text()
    assert SEEDED_FIXTURES["customers"]["c11"]["name"] in cust_text  # Lena Duarte

    # Recruiting option must be disabled, omitted, or refuse unlocking on click
    rec_control = _segment_control(main, _RECRUITING_BOARD_RE)
    if rec_control.count() > 0 and rec_control.first.is_visible():
        is_disabled = (
            rec_control.first.is_disabled()
            or rec_control.first.get_attribute("aria-disabled") == "true"
        )
        if not is_disabled:
            rec_control.first.click()
            page.wait_for_timeout(250)
            after_click_text = main.inner_text()
            combined_text = f"{after_click_text}\n{' '.join(driver.toasts())}"
            has_click_lock = bool(
                re.search(
                    r"first\s+sponsor|sponsor\s+your\s+first|unlock|locked",
                    combined_text,
                    re.IGNORECASE,
                )
            )
            stayed_on_customer = (
                _url_query(page).get("board") == ["customer"]
                or SEEDED_FIXTURES["customers"]["c11"]["name"] in after_click_text
            )
            assert has_click_lock or stayed_on_customer, (
                "Clickable Recruiting toggle for new_apprentice must show a lock notice or stay on Customer."
            )
            assert main.locator("[data-drop-column='registered'], [data-drop-column='first_plan']").count() == 0, (
                "Clicking Recruiting toggle for new_apprentice must never expose Recruiting columns."
            )

    # Direct navigation to /pipeline?board=recruiting must never expose a recruiting board
    driver.open_pipeline(board="recruiting")
    page.wait_for_timeout(250)
    direct_text = main.inner_text()
    has_lock_notice = bool(
        re.search(r"first\s+sponsor|sponsor\s+your\s+first|unlock|locked", direct_text, re.IGNORECASE)
    )
    redirected_to_customer = (
        _url_query(page).get("board") == ["customer"]
        or SEEDED_FIXTURES["customers"]["c11"]["name"] in direct_text
    )
    assert has_lock_notice or redirected_to_customer, (
        "Direct /pipeline?board=recruiting for new_apprentice must show lock gate or redirect to Customer."
    )
    assert main.locator("[data-drop-column='registered'], [data-drop-column='first_plan']").count() == 0

    assert_page_brand_neutral(page)
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f9_t2_candidate_blocked_from_pipeline_route(app_session: Callable[..., AppDriver]) -> None:
    """Candidate ('20') is denied access to /pipeline, /pipeline?board=customer, and /pipeline?board=recruiting."""
    driver = app_session("candidate")
    page = driver.page

    for board in (None, "customer", "recruiting"):
        driver.open_pipeline(board=board)
        page.wait_for_timeout(200)
        main = _main(page)
        assert main.locator("[data-drop-column]").count() == 0, (
            f"Candidate must not see interactive pipeline columns on board={board!r}."
        )
        body_text = main.inner_text()
        assert SEEDED_FIXTURES["customers"]["c1"]["name"] not in body_text
        assert SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"] not in body_text
        assert "Not contacted yet" not in body_text
        # Must either be redirected off /pipeline OR shown the locked/unavailable screen
        on_pipeline = _url_path(page) == "/pipeline"
        if on_pipeline:
            assert re.search(
                r"opens?\s+when\s+you\s+register|starts?\s+when\s+you\s+register|locked|not\s+available|don.?t\s+have\s+a\s+pipeline",
                body_text,
                re.IGNORECASE,
            ), f"Expected locked gate message for candidate on /pipeline, got: {body_text[:200]!r}"

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.mode("supabase")
def test_f9_t2_upline_privacy_private_and_view_only_enforcement(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Downline privacy='private' hides cards & shows notice; privacy='view' enforces read-only UI and RLS 42501."""
    driver = app_session("ibo")
    page = driver.page
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    jamal = get_persona("apprentice")  # "4", downline of Anita ("2")
    driver.add_cleanup(lambda: apprentice_sess.reset_upline_privacy(raise_for_status=False))

    # 1. private: PostgREST returns [] and UI hides Jamal's cards with a private/empty notice
    apprentice_sess.set_upline_privacy(contacts_access="private", recruiting_access="private")

    cust_rows = ibo_sess.select("customer_cards", filters={"entry_id": "eq.c8"}).data or []
    rec_rows = ibo_sess.select("pipeline_cards", filters={"person_id": "eq.9"}).data or []
    assert cust_rows == [], f"Private contacts_access leaked customer_cards: {cust_rows!r}"
    assert rec_rows == [], f"Private recruiting_access leaked pipeline_cards: {rec_rows!r}"

    for board, hidden_name in (
        ("customer", SEEDED_FIXTURES["customers"]["c8"]["name"]),
        ("recruiting", "Carlos Rivera"),
    ):
        driver.open_pipeline(board=board, person=jamal.person_id)
        page.wait_for_timeout(250)
        text = _main(page).inner_text()
        assert hidden_name not in text, f"Private {board} card {hidden_name!r} leaked in UI."
        assert re.search(
            r"private|hidden|not\s+shared|kept\s+private|no\s+(?:cards|contacts|prospects)",
            text,
            re.IGNORECASE,
        ), f"Expected private/empty notice on {board} for private downline."

    # 2. view: upline sees cards read-only, UI omits/disables edit triggers, and RPCs refuse mutations
    apprentice_sess.set_upline_privacy(contacts_access="view", recruiting_access="view")

    cust_move = ibo_sess.move_customer_card("le-4-9", "contact", raise_for_status=False)
    assert not cust_move.ok and cust_move.error_code == "42501", (
        f"Expected 42501 on view-only customer move, got {cust_move.status} / {cust_move.error_code}"
    )
    rec_move = ibo_sess.move_pipeline_card("9", "contact", raise_for_status=False)
    assert not rec_move.ok and rec_move.error_code == "42501", (
        f"Expected 42501 on view-only recruiting move, got {rec_move.status} / {rec_move.error_code}"
    )

    driver.open_pipeline(board="customer", person=jamal.person_id)
    _wait_board_ready(page)
    _expand_all_truncated_columns(page)
    view_text = _main(page).inner_text()
    assert SEEDED_FIXTURES["customers"]["c8"]["name"] in view_text
    # Per-column '+' add trigger should be absent or disabled in view-only mode
    contact_col = _main(page).locator("[data-drop-column='contact']").first
    plus_btns = contact_col.get_by_role(
        "button",
        name=re.compile(r"^\s*\+\s*$|\b(?:add|place)\b", re.IGNORECASE),
    ).filter(has_not_text=re.compile(r"^\s*\+\d+\s+more\s*$", re.IGNORECASE))
    if plus_btns.count() > 0:
        assert plus_btns.first.is_disabled() or plus_btns.first.get_attribute("aria-disabled") == "true"

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F9")
def test_f9_t2_legacy_customers_and_conversions_redirects(app_session: Callable[..., AppDriver]) -> None:
    """Legacy /customers, /customers?tab=customers|list, and /pipeline?tab=conversions redirect cleanly."""
    driver = app_session("leader")
    page = driver.page

    driver.goto("/customers")
    page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == "/pipeline", timeout=10_000)
    _wait_board_ready(page)
    assert _url_query(page).get("board") == ["customer"]

    for legacy_tab in ("customers", "list"):
        driver.goto("/customers", query={"tab": legacy_tab})
        page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == "/people", timeout=10_000)
        q = _url_query(page)
        assert not q.get("seg") or q.get("seg") == ["contacts"]

    driver.goto("/pipeline", query={"tab": "conversions"})
    _wait_board_ready(page)
    assert _url_path(page) == "/pipeline"
    assert _url_query(page).get("tab") != ["conversions"]
    _assert_no_pipeline_clutter(page)

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F9")
@pytest.mark.mobile
@pytest.mark.visual
def test_f9_t2_mobile_and_theme_modes_no_overflow(app_session: Callable[..., AppDriver]) -> None:
    """Mobile 375x812 renders /pipeline across all 4 Light/Dark/Glass themes with zero overflow."""
    driver = app_session("leader", viewport="mobile")
    page = driver.page

    for board in ("customer", "recruiting"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        for theme, glass in (("light", False), ("dark", False), ("light", True), ("dark", True)):
            driver.set_theme(theme, glass=glass)
            driver.assert_healthy(check_overflow=True)

        _view_switch(page, "list").click()
        page.wait_for_timeout(200)
        driver.assert_healthy(check_overflow=True)


# ======================================================================
# Feature F10 — Adaptive Team & Personal Goal Header (both pipelines)
# 6 Tier 1 + 6 Tier 2 = 12 tests
# ======================================================================


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_t1_whole_team_displays_team_goal_both_pipelines(app_session: Callable[..., AppDriver]) -> None:
    """Whole Team view displays seeded Team goals (80 Recruiting, 12 Customer) in the top header."""
    driver = app_session("leader")
    page = driver.page
    goals = SEEDED_FIXTURES["team_goals"]["1"]

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), goals["mg1_goal"]), (
        f"Expected Recruiting Team goal {goals['mg1_goal']} in header: {_goal_header(page).inner_text()!r}"
    )

    _board_switch(page, "customer").click()
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), goals["customer_meeting_goal"]), (
        f"Expected Customer Team goal {goals['customer_meeting_goal']} in header: {_goal_header(page).inner_text()!r}"
    )

    assert_page_brand_neutral(page)
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F10")
def test_f10_t1_just_you_displays_personal_goal_both_pipelines(app_session: Callable[..., AppDriver]) -> None:
    """Just You view adapts the top goal header from Team goal to Personal goal context on both boards."""
    driver = app_session("leader")
    page = driver.page

    for board, team_target in (
        ("recruiting", SEEDED_FIXTURES["team_goals"]["1"]["mg1_goal"]),
        ("customer", SEEDED_FIXTURES["team_goals"]["1"]["customer_meeting_goal"]),
    ):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _scope_switch(page, "team").click()
        page.wait_for_timeout(150)
        team_header_text = _goal_header(page).inner_text()
        assert _goal_number_visible(_goal_header(page), team_target)

        _scope_switch(page, "mine").click()
        page.wait_for_timeout(200)
        mine_header = _goal_header(page)
        mine_header_text = mine_header.inner_text()
        assert mine_header_text != team_header_text, (
            f"Goal header did not adapt when switching {board} from Whole Team to Just You."
        )
        assert re.search(
            r"personal|your\s+goal|set\s+a?\s*(?:personal\s+)?goal",
            mine_header_text,
            re.IGNORECASE,
        ), f"Expected Personal goal copy in Just You header on {board}, got: {mine_header_text!r}"

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t1_inline_edit_personal_goal_persists_across_reload(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Inline editing Personal goal on both pipelines persists to pipeline_team_settings across reload."""
    driver = app_session("ibo")
    page = driver.page
    ibo_sess = supabase_client.as_persona("ibo")
    _register_goal_restore(ibo_sess, driver.add_cleanup)

    # Recruiting personal goal -> 14
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    _submit_goal_value(page, "14")

    page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), 14)

    # Customer personal goal -> 7
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    _submit_goal_value(page, "7")

    page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), 7)

    row = _snapshot_goals(ibo_sess)
    assert row is not None
    assert row["personal_mg1_goal"] == 14
    assert row["personal_customer_meeting_goal"] == 7
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t1_inline_edit_team_goal_persists_across_reload(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Inline editing Team goal on both pipelines persists to pipeline_team_settings across reload."""
    driver = app_session("ibo")
    page = driver.page
    ibo_sess = supabase_client.as_persona("ibo")
    _register_goal_restore(ibo_sess, driver.add_cleanup)

    # Recruiting team goal 35 -> 42
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    _submit_goal_value(page, "42")

    page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), 42)

    # Customer team goal 8 -> 11
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    _submit_goal_value(page, "11")

    page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), 11)

    row = _snapshot_goals(ibo_sess)
    assert row is not None
    assert row["mg1_goal"] == 42
    assert row["customer_meeting_goal"] == 11
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t1_upline_inspects_downline_team_and_personal_goals(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Upline inspecting /pipeline?board=...&person=4 sees downline's Team and Personal goals."""
    driver = app_session("leader")
    page = driver.page
    apprentice_sess = supabase_client.as_persona("apprentice")
    jamal = get_persona("apprentice")
    _register_goal_restore(apprentice_sess, driver.add_cleanup)

    apprentice_sess.update(
        "pipeline_team_settings",
        {"personal_mg1_goal": 5, "personal_customer_meeting_goal": 3},
        filters={"person_id": f"eq.{jamal.person_id}"},
    )

    jamal_first = re.escape(jamal.name.split()[0])
    for board, team_val, personal_val in (("recruiting", 12, 5), ("customer", 6, 3)):
        driver.open_pipeline(board=board, person=jamal.person_id)
        _wait_board_ready(page)
        header = _goal_header(page)
        # Team goal visible in default/team view; only click team toggle if not already displayed
        if not _goal_number_visible(header, team_val):
            team_toggle = _segment_control(_main(page), _TEAM_SCOPE_RE)
            if team_toggle.count() > 0 and team_toggle.first.is_visible():
                team_toggle.first.click()
                page.wait_for_timeout(150)
                header = _goal_header(page)
        assert _goal_number_visible(header, team_val), (
            f"Expected downline Team goal {team_val} on {board}, header={header.inner_text()!r}"
        )

        # Personal goal visible either alongside Team goal or via Just You/Personal/<Name> scope toggle
        if not _goal_number_visible(header, personal_val):
            personal_toggle = _segment_control(
                _main(page),
                re.compile(rf"just\s+(?:you|them|mine|{jamal_first})|personal", re.IGNORECASE),
            )
            assert personal_toggle.count() > 0, (
                f"Downline personal goal {personal_val} not shown and no personal toggle found on {board}."
            )
            personal_toggle.first.click()
            page.wait_for_timeout(150)
            header = _goal_header(page)
        assert _goal_number_visible(header, personal_val), (
            f"Expected downline Personal goal {personal_val} on {board}, header={header.inner_text()!r}"
        )

    driver.assert_sensitive(("name",), forbidden_raw_values=(jamal.name,))
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t1_unset_team_goal_inherits_upline_goal(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Unset team goal cleanly inherits the nearest upline's goal on both Recruiting and Customer."""
    leader_driver = app_session("leader")
    tasha = get_persona("new_apprentice")  # mg1_goal=None -> inherits Jamal's 12

    leader_driver.open_pipeline(board="recruiting", person=tasha.person_id)
    _wait_board_ready(leader_driver.page)
    assert _goal_number_visible(_goal_header(leader_driver.page), 12), (
        f"Expected Tasha's unset mg1_goal to inherit Jamal's 12, got: "
        f"{_goal_header(leader_driver.page).inner_text()!r}"
    )
    leader_driver.assert_healthy()

    # Clear Jamal's customer_meeting_goal -> should inherit Anita's 8
    apprentice_driver = app_session("apprentice")
    apprentice_sess = supabase_client.as_persona("apprentice")
    _register_goal_restore(apprentice_sess, apprentice_driver.add_cleanup)

    apprentice_sess.update(
        "pipeline_team_settings",
        {"customer_meeting_goal": None},
        filters={"person_id": f"eq.{apprentice_sess.persona.person_id}"},
    )

    apprentice_driver.open_pipeline(board="customer")
    _wait_board_ready(apprentice_driver.page)
    _scope_switch(apprentice_driver.page, "team").click()
    apprentice_driver.page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(apprentice_driver.page), 8), (
        f"Expected Jamal's cleared customer_meeting_goal to inherit Anita's 8, got: "
        f"{_goal_header(apprentice_driver.page).inner_text()!r}"
    )
    apprentice_driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t2_goal_exact_boundaries_1_and_9999_succeed(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Exact inclusive boundaries 1 and 9999 succeed in inline UI editor and across all 4 DB columns."""
    driver = app_session("ibo")
    page = driver.page
    ibo_sess = supabase_client.as_persona("ibo")
    _register_goal_restore(ibo_sess, driver.add_cleanup)

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    for boundary in (1, 9999):
        _submit_goal_value(page, str(boundary))
        assert _goal_number_visible(_goal_header(page), boundary)
        row = _snapshot_goals(ibo_sess)
        assert row is not None and row["personal_mg1_goal"] == boundary

    # Verify DB boundaries 1 and 9999 across all 4 columns
    for boundary in (1, 9999):
        resp = ibo_sess.update(
            "pipeline_team_settings",
            {
                "mg1_goal": boundary,
                "customer_meeting_goal": boundary,
                "personal_mg1_goal": boundary,
                "personal_customer_meeting_goal": boundary,
            },
            filters={"person_id": f"eq.{ibo_sess.persona.person_id}"},
        )
        assert resp.ok
        saved = resp.data[0]
        assert saved["mg1_goal"] == boundary
        assert saved["customer_meeting_goal"] == boundary
        assert saved["personal_mg1_goal"] == boundary
        assert saved["personal_customer_meeting_goal"] == boundary

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t2_goal_out_of_range_and_non_numeric_rejected_db_and_ui(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Out-of-range (0, -5, 10000) and non-numeric ('abc') goal inputs fail DB check (23514) and UI validation."""
    driver = app_session("ibo")
    page = driver.page
    ibo_sess = supabase_client.as_persona("ibo")
    original = _register_goal_restore(ibo_sess, driver.add_cleanup)
    assert original is not None

    # DB constraint check across all 4 columns
    goal_cols = (
        "mg1_goal",
        "personal_mg1_goal",
        "customer_meeting_goal",
        "personal_customer_meeting_goal",
    )
    for col in goal_cols:
        for bad_val in (0, -5, 10000):
            resp = ibo_sess.update(
                "pipeline_team_settings",
                {col: bad_val},
                filters={"person_id": f"eq.{ibo_sess.persona.person_id}"},
                raise_for_status=False,
            )
            assert not resp.ok and resp.error_code == "23514", (
                f"Expected SQLSTATE 23514 for {col}={bad_val}, got {resp.status} / {resp.error_code}"
            )

    # UI validation rejects 0, -5, 10000, and non-numeric text without persisting bad values
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)

    for bad_str in ("0", "-5", "10000", "abc"):
        editor = _open_goal_editor(page)
        inp = editor.locator("input[type='number'], input[inputmode='numeric'], input[type='text']").first
        inp.wait_for(state="visible", timeout=8_000)
        input_type = (inp.get_attribute("type") or "").lower()
        if input_type == "number" and bad_str == "abc":
            # Native number input refuses alphabetic text — type via keyboard and verify empty/unchanged
            inp.fill("")
            inp.click()
            page.keyboard.type("abc")
            assert inp.input_value() == ""
        else:
            inp.fill(bad_str)
        save_btn = editor.get_by_role(
            "button", name=re.compile(r"^\s*(?:save|done|apply|set)\s*$", re.IGNORECASE)
        )
        if save_btn.count() > 0 and save_btn.first.is_visible() and save_btn.first.is_enabled():
            save_btn.first.click()
        else:
            inp.press("Enter")
        page.wait_for_timeout(200)
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)

    after = _snapshot_goals(ibo_sess)
    assert after is not None
    assert after["mg1_goal"] == original["mg1_goal"]
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t2_upline_cannot_edit_downline_goals_ui_and_rls(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Upline inspecting downline's pipeline cannot edit downline's goals in UI or via PostgREST RLS."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")
    apprentice_sess = supabase_client.as_persona("apprentice")
    jamal = get_persona("apprentice")
    _register_goal_restore(apprentice_sess, driver.add_cleanup)

    for board in ("recruiting", "customer"):
        driver.open_pipeline(board=board, person=jamal.person_id)
        _wait_board_ready(page)
        header = _goal_header(page)
        edit_btn = header.get_by_role("button", name=_GOAL_TRIGGER_RE).filter(
            has_not_text=_PIPELINE_CONTROL_RE
        )
        for idx in range(edit_btn.count()):
            btn = edit_btn.nth(idx)
            if btn.is_visible():
                assert btn.is_disabled() or btn.get_attribute("aria-disabled") == "true", (
                    f"Goal edit button must be absent or disabled when upline inspects downline ({board})."
                )
        assert header.locator("input[type='number']:visible").count() == 0

    # PostgREST UPSERT must fail with 42501 (WITH CHECK violation)
    upsert_resp = leader_sess.upsert(
        "pipeline_team_settings",
        {
            "person_id": jamal.person_id,
            "workspace_id": WORKSPACE_ID,
            "mg1_goal": 99,
            "personal_mg1_goal": 99,
        },
        on_conflict="person_id",
        raise_for_status=False,
    )
    assert not upsert_resp.ok and upsert_resp.error_code == "42501", (
        f"Expected 42501 on upline upsert of downline goals, got {upsert_resp.status} / {upsert_resp.error_code}"
    )

    # PostgREST UPDATE returns either 42501 or 200 with [] (0 rows matched by USING)
    patch_resp = leader_sess.update(
        "pipeline_team_settings",
        {"mg1_goal": 99, "customer_meeting_goal": 99},
        filters={"person_id": f"eq.{jamal.person_id}"},
        raise_for_status=False,
    )
    assert (not patch_resp.ok and patch_resp.error_code == "42501") or (patch_resp.ok and patch_resp.data == []), (
        f"Expected 42501 or 0-row update, got {patch_resp.status} / {patch_resp.data!r}"
    )

    jamal_row = _snapshot_goals(apprentice_sess)
    assert jamal_row is not None
    assert jamal_row["mg1_goal"] == SEEDED_FIXTURES["team_goals"]["4"]["mg1_goal"]
    assert jamal_row["customer_meeting_goal"] == SEEDED_FIXTURES["team_goals"]["4"]["customer_meeting_goal"]
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t2_clearing_personal_and_team_goal_resets_cleanly(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Clearing Personal goal resets to null; clearing Team goal resets to null and inherits upline."""
    driver = app_session("apprentice")
    page = driver.page
    apprentice_sess = supabase_client.as_persona("apprentice")
    _register_goal_restore(apprentice_sess, driver.add_cleanup)

    # Seed a personal goal first so we test set -> cleared
    apprentice_sess.update(
        "pipeline_team_settings",
        {"personal_mg1_goal": 9},
        filters={"person_id": f"eq.{apprentice_sess.persona.person_id}"},
    )

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), 9)

    _clear_goal_via_ui(page)
    row_after_personal = _snapshot_goals(apprentice_sess)
    assert row_after_personal is not None and row_after_personal["personal_mg1_goal"] is None

    # Clear Team goal -> null in DB and UI inherits Anita's 35
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    _clear_goal_via_ui(page)
    row_after_team = _snapshot_goals(apprentice_sess)
    assert row_after_team is not None and row_after_team["mg1_goal"] is None

    page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(150)
    assert _goal_number_visible(_goal_header(page), SEEDED_FIXTURES["team_goals"]["2"]["mg1_goal"]), (
        f"Expected cleared Team goal to inherit Anita's 35, header={_goal_header(page).inner_text()!r}"
    )
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.mode("supabase")
def test_f10_t2_candidate_cannot_write_pipeline_team_settings(supabase_client: Any) -> None:
    """Candidate ('20') is denied writing or reading workspace pipeline_team_settings under RLS."""
    cand_sess = supabase_client.as_persona("candidate")

    upsert_resp = cand_sess.upsert(
        "pipeline_team_settings",
        {
            "person_id": cand_sess.persona.person_id,
            "workspace_id": WORKSPACE_ID,
            "mg1_goal": 10,
            "personal_mg1_goal": 5,
        },
        on_conflict="person_id",
        raise_for_status=False,
    )
    assert not upsert_resp.ok and upsert_resp.error_code == "42501", (
        f"Expected 42501 for candidate writing pipeline_team_settings, got {upsert_resp.status} / {upsert_resp.error_code}"
    )

    sel_resp = cand_sess.select(
        "pipeline_team_settings",
        columns="person_id,mg1_goal,customer_meeting_goal",
        filters={"person_id": "in.(1,6)"},
    )
    assert sel_resp.data == [], f"Candidate should read 0 rows from pipeline_team_settings, got {sel_resp.data!r}"


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.mobile
@pytest.mark.visual
def test_f10_t2_mobile_goal_header_no_overflow_or_clipping(app_session: Callable[..., AppDriver]) -> None:
    """Mobile 375x812 goal header fits cleanly without horizontal overflow or internal clipping."""
    driver = app_session("leader", viewport="mobile")
    page = driver.page

    for board in ("recruiting", "customer"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        for scope in ("team", "mine"):
            _scope_switch(page, scope).click()
            page.wait_for_timeout(150)
            for theme, glass in (("light", False), ("dark", False), ("dark", True)):
                driver.set_theme(theme, glass=glass)
                header = _goal_header(page)
                box = header.bounding_box()
                assert box is not None and box["width"] > 0
                assert box["x"] >= -1 and box["x"] + box["width"] <= 376, (
                    f"Goal header overflows 375px viewport on {board}/{scope}/{theme}: {box}"
                )
                clipped = header.evaluate("el => el.scrollWidth > el.clientWidth + 2")
                assert not clipped, f"Goal header clipped internally on {board}/{scope}/{theme}."
                driver.assert_healthy(check_overflow=True)


# ======================================================================
# Feature F11 — Inline Milestone Conversions + Interactive Hotspots
# 6 Tier 1 + 6 Tier 2 = 12 tests
# ======================================================================


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.mode("supabase")
def test_f11_t1_recruiting_inline_conversion_chips_between_milestones(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Recruiting pipeline renders inline milestone conversion chips backed by pipeline_person_counts()."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    d_from, d_to = _date_window(180)
    rows = leader_sess.pipeline_person_counts(["1", "2", "4", "6"], d_from, d_to)
    by_owner = {str(r["owner_id"]): r for r in rows}
    assert {"1", "2", "4", "6"}.issubset(by_owner.keys())
    for oid in ("1", "2", "4", "6"):
        row = by_owner[oid]
        assert row["contact"] >= row["first_meeting"] >= row["first_plan"] >= row["registered"] >= 0

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(200)

    chips = _inline_conversion_chips(page)
    chip_count = chips.count()
    assert chip_count >= 3, f"Expected >= 3 inline Recruiting conversion chips, found {chip_count}."
    chip_texts = [chips.nth(i).inner_text().strip() for i in range(chip_count)]
    assert any("%" in t for t in chip_texts), f"Expected percentage value on high-sample Recruiting chips: {chip_texts!r}"
    for text in chip_texts:
        assert "NaN" not in text and "Infinity" not in text
    main_text = _main(page).inner_text()
    assert "NaN" not in main_text and "Infinity" not in main_text

    assert_page_brand_neutral(page)
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.mode("supabase")
def test_f11_t1_customer_inline_conversion_chips_between_milestones(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Customer pipeline renders inline milestone conversion chips backed by customer_person_counts()."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    d_from, d_to = _date_window(180)
    rows = leader_sess.customer_person_counts(["1", "2", "4", "6"], d_from, d_to)
    by_owner = {str(r["owner_id"]): r for r in rows}
    assert {"1", "2", "4", "6"}.issubset(by_owner.keys())
    for oid in ("1", "2", "4", "6"):
        row = by_owner[oid]
        assert row["contact"] >= row["first_meeting"] >= row["first_sale"] >= row["on_ditto"] >= 0

    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(200)

    chips = _inline_conversion_chips(page)
    chip_count = chips.count()
    assert chip_count >= 3, f"Expected >= 3 inline Customer conversion chips, found {chip_count}."
    chip_texts = [chips.nth(i).inner_text().strip() for i in range(chip_count)]
    assert any("%" in t for t in chip_texts), f"Expected percentage value on high-sample Customer chips: {chip_texts!r}"
    for text in chip_texts:
        assert "NaN" not in text and "Infinity" not in text
    main_text = _main(page).inner_text()
    assert "NaN" not in main_text and "Infinity" not in main_text

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_t1_clicking_inline_chip_opens_hotspots_breakdown(app_session: Callable[..., AppDriver]) -> None:
    """Clicking an inline conversion chip opens interactive Hotspots breakdown on both boards."""
    driver = app_session("leader")
    page = driver.page

    for board in ("recruiting", "customer"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _scope_switch(page, "team").click()
        page.wait_for_timeout(200)

        overlay = _open_hotspots(page)
        overlay_text = overlay.inner_text()
        assert len(overlay_text.strip()) > 20, f"Hotspots breakdown rendered empty on {board}."
        assert get_persona("ibo").name in overlay_text or get_persona("leader").name in overlay_text
        driver.assert_sensitive(
            ("name",),
            forbidden_raw_values=(get_persona("leader").name, get_persona("ibo").name),
        )

        page.keyboard.press("Escape")
        overlay.wait_for(state="hidden", timeout=5_000)

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_t1_hotspots_displays_biggest_dropoff_and_period_filter(
    app_session: Callable[..., AppDriver],
) -> None:
    """Hotspots breakdown shows drop-off summary, per-person rows with <Sensitive>, and period filtering."""
    driver = app_session("leader")
    page = driver.page
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(200)

    overlay = _open_hotspots(page)
    text = overlay.inner_text()
    assert re.search(
        r"biggest\s+(?:gap|drop)|drop.?off|target|at\s+target|hotspot|rate|conversion",
        text,
        re.IGNORECASE,
    ), f"Expected hotspot / drop-off summary copy in breakdown: {text[:250]!r}"
    for key in ("ibo", "apprentice", "deputy"):
        assert get_persona(key).name in text

    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(
            get_persona("ibo").name,
            get_persona("apprentice").name,
            get_persona("deputy").name,
        ),
    )

    # Exercise period filter (combobox OR segmented buttons inside overlay)
    period_select = overlay.get_by_role("combobox")
    period_btn = overlay.get_by_role(
        "button",
        name=re.compile(r"30\s*days|90\s*days|6\s*months|12\s*months|30d|90d|6m|12m", re.IGNORECASE),
    )
    if period_select.count() > 0 and period_select.first.is_visible():
        period_select.first.click()
        options = page.get_by_role("option")
        assert options.count() >= 2
        options.last.click()
        page.wait_for_timeout(250)
    elif period_btn.count() >= 2:
        period_btn.last.click()
        page.wait_for_timeout(250)
    else:
        raise AssertionError("Expected a period filter control inside Hotspots breakdown.")

    updated_text = overlay.inner_text()
    assert "NaN" not in updated_text and "Infinity" not in updated_text
    page.keyboard.press("Escape")
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F11")
def test_f11_t1_separate_conversions_tab_and_metric_strip_absent(app_session: Callable[..., AppDriver]) -> None:
    """Separate Conversions tab and redundant top metric strip are absent on both pipelines."""
    driver = app_session("leader")
    page = driver.page

    for board in ("recruiting", "customer"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _assert_no_pipeline_clutter(page)
        assert _inline_conversion_chips(page).count() >= 3

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.mode("supabase")
def test_f11_t1_hotspots_downline_and_self_numbers_accuracy(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Mid-leader ('2') sees accurate self + downline ('4') counts in RPCs and Hotspots breakdown."""
    driver = app_session("ibo")
    page = driver.page
    ibo_sess = supabase_client.as_persona("ibo")
    jamal = get_persona("apprentice")
    d_from, d_to = _date_window(180)

    rec_rows = {str(r["owner_id"]): r for r in ibo_sess.pipeline_person_counts(["2", "4"], d_from, d_to)}
    cust_rows = {str(r["owner_id"]): r for r in ibo_sess.customer_person_counts(["2", "4"], d_from, d_to)}
    assert {"2", "4"}.issubset(rec_rows.keys())
    assert {"2", "4"}.issubset(cust_rows.keys())
    assert rec_rows["2"]["contact"] > 0 and rec_rows["4"]["contact"] > 0
    assert cust_rows["2"]["contact"] > 0 and cust_rows["4"]["contact"] > 0

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(200)

    overlay = _open_hotspots(page)
    assert jamal.name in overlay.inner_text()
    driver.assert_sensitive(("name",), forbidden_raw_values=(get_persona("ibo").name, jamal.name))
    page.keyboard.press("Escape")
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.mode("supabase")
def test_f11_t2_below_min_sample_displays_placeholder_dash(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """When denominator < MIN_SAMPLE (10), inline chips show placeholder dash and never bogus 100% or NaN%."""
    driver = app_session("new_apprentice")
    page = driver.page
    tasha_sess = supabase_client.as_persona("new_apprentice")
    d_from, d_to = _date_window(30)

    rows = tasha_sess.customer_person_counts(["700"], d_from, d_to)
    assert len(rows) == 1
    assert rows[0]["contact"] < 10, f"Expected Tasha 30d customer contact count < 10, got {rows[0]!r}"

    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    page.wait_for_timeout(200)

    chips = _inline_conversion_chips(page)
    chip_count = chips.count()
    assert chip_count >= 3, f"Expected >= 3 inline Customer conversion chips, found {chip_count}."
    texts = [chips.nth(i).inner_text().strip() for i in range(chip_count)]
    for t in texts:
        assert "NaN" not in t and "Infinity" not in t
        assert "%" not in t, f"Below-MIN_SAMPLE chip must not render a percentage: {texts!r}"
        assert re.search(r"[–—-]", t), (
            f"Expected placeholder dash on every below-MIN_SAMPLE Customer chip, got {texts!r}"
        )
    main_text = _main(page).inner_text()
    assert "NaN" not in main_text and "Infinity" not in main_text

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.mode("supabase")
def test_f11_t2_zero_denominator_renders_safely_no_nan_or_infinity(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Zero denominators return clean 0 counts in RPCs and safe dash placeholders in UI (zero NaN/Infinity)."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    # Postgres date format YYYY-MM-DD (empty historical window)
    rec_empty = leader_sess.pipeline_person_counts(["700"], "2020-01-01", "2020-01-02")
    cust_empty = leader_sess.customer_person_counts(["700"], "2020-01-01", "2020-01-02")
    assert len(rec_empty) == 1 and rec_empty[0]["contact"] == 0 and rec_empty[0]["registered"] == 0
    assert len(cust_empty) == 1 and cust_empty[0]["contact"] == 0 and cust_empty[0]["on_ditto"] == 0

    # Tasha ("700") has 0 recruiting moves across all time
    driver.open_pipeline(board="recruiting", person="700")
    _wait_board_ready(page)
    page.wait_for_timeout(200)

    chips = _inline_conversion_chips(page)
    assert chips.count() >= 3
    for i in range(chips.count()):
        chip_text = chips.nth(i).inner_text().strip()
        assert "%" not in chip_text, f"Zero-denominator chip must render dash, not percentage: {chip_text!r}"
        assert re.search(r"[–—-]", chip_text), f"Expected dash placeholder on 0-denominator chip, got {chip_text!r}"

    main_text = _main(page).inner_text()
    assert "NaN" not in main_text
    assert "Infinity" not in main_text
    assert "undefined" not in main_text
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.mode("supabase")
def test_f11_t2_crossline_stats_never_leak_in_rpcs_or_hotspots(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
) -> None:
    """Unshared crossline members NEVER appear in *_person_counts RPCs or Hotspots UI."""
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    d_from, d_to = _date_window(365)

    # For ibo ("2"), exclude Marcus ("6") because seeded stat_shares shares 6 -> 2;
    # test strictly unshared crosslines "3" (David Chen) and "8" (Priya Singh).
    assert ibo_sess.pipeline_person_counts(["3", "8"], d_from, d_to) == []
    assert ibo_sess.customer_person_counts(["3", "8"], d_from, d_to) == []

    # For apprentice ("4"), none of these uplines/crosslines share stats with "4"
    forbidden_ids = ["1", "2", "3", "6", "8", "17"]
    assert apprentice_sess.pipeline_person_counts(forbidden_ids, d_from, d_to) == []
    assert apprentice_sess.customer_person_counts(forbidden_ids, d_from, d_to) == []

    # UI Hotspots for apprentice on both boards must never leak any crossline or upline name
    driver = app_session("apprentice")
    page = driver.page
    forbidden_names = (
        SEEDED_FIXTURES["crossline_isolation"]["named_crossline_targets"]["3"]["name"],
        SEEDED_FIXTURES["crossline_isolation"]["named_crossline_targets"]["8"]["name"],
        SEEDED_FIXTURES["crossline_isolation"]["named_crossline_targets"]["17"]["name"],
        get_persona("leader").name,
        get_persona("ibo").name,
        get_persona("deputy").name,
    )

    for board in ("recruiting", "customer"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        overlay = _open_hotspots(page)
        overlay_text = overlay.inner_text()
        for bad_name in forbidden_names:
            assert bad_name not in overlay_text, (
                f"Crossline/upline member {bad_name!r} leaked into apprentice {board} Hotspots."
            )
        page.keyboard.press("Escape")
        overlay.wait_for(state="hidden", timeout=5_000)

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F11")
def test_f11_t2_switching_board_and_scope_updates_conversions_without_stale_data(
    app_session: Callable[..., AppDriver],
) -> None:
    """Cycling Recruiting/Customer and Whole Team/Just You updates chips cleanly without stale values."""
    driver = app_session("leader")
    page = driver.page
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(200)

    def _chip_snapshot() -> list[str]:
        chips = _inline_conversion_chips(page)
        return [chips.nth(i).inner_text().strip() for i in range(chips.count())]

    rec_team_baseline = _chip_snapshot()
    assert len(rec_team_baseline) >= 3

    _scope_switch(page, "mine").click()
    page.wait_for_timeout(200)
    rec_mine = _chip_snapshot()
    assert len(rec_mine) >= 3

    _board_switch(page, "customer").click()
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(200)
    cust_team = _chip_snapshot()
    assert len(cust_team) >= 3
    assert cust_team != rec_team_baseline, (
        f"Expected Customer Team chips ({cust_team!r}) to differ from Recruiting Team ({rec_team_baseline!r})."
    )
    main = _main(page)
    assert main.locator("[data-drop-column='first_plan'], [data-drop-column='registered']").count() == 0
    assert main.locator("[data-drop-column='first_sale']").count() > 0
    assert main.locator("[data-drop-column='on_ditto']").count() > 0

    _scope_switch(page, "mine").click()
    page.wait_for_timeout(200)
    cust_mine = _chip_snapshot()
    assert len(cust_mine) >= 3
    assert rec_mine != rec_team_baseline or cust_mine != cust_team, (
        f"Expected Just You scope to update conversion chips vs Whole Team: "
        f"rec={rec_team_baseline!r}->{rec_mine!r}, cust={cust_team!r}->{cust_mine!r}"
    )

    # Return to Recruiting Whole Team and verify deterministic restoration
    _board_switch(page, "recruiting").click()
    _wait_board_ready(page)
    _scope_switch(page, "team").click()
    page.wait_for_timeout(200)
    assert _chip_snapshot() == rec_team_baseline

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.mobile
@pytest.mark.visual
def test_f11_t2_hotspots_dismiss_escape_outside_click_and_mobile_overflow(
    app_session: Callable[..., AppDriver],
) -> None:
    """Hotspots overlay fits mobile 375x812 with zero overflow and closes on Escape and outside click."""
    driver = app_session("leader", viewport="mobile")
    page = driver.page
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)

    overlay = _open_hotspots(page)
    driver.assert_healthy(check_overflow=True)

    # Dismiss via Escape
    page.keyboard.press("Escape")
    overlay.wait_for(state="hidden", timeout=5_000)

    # Reopen and dismiss via outside click (or close button if full-width sheet intercepts outside clicks)
    overlay = _open_hotspots(page)
    box = overlay.bounding_box()
    close_btn = overlay.get_by_role("button", name=re.compile(r"close|dismiss", re.IGNORECASE))
    if box is not None and box["y"] > 20:
        page.mouse.click(10, 10)
    elif box is not None and box["x"] > 20:
        page.mouse.click(5, 100)
    elif close_btn.count() > 0 and close_btn.first.is_visible():
        close_btn.first.click()
    else:
        page.mouse.click(10, 10)
    overlay.wait_for(state="hidden", timeout=5_000)

    assert _url_path(page) == "/pipeline"
    driver.assert_healthy(check_overflow=True)


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.mode("supabase")
def test_f11_t2_candidate_denied_and_outcome_moves_excluded_from_conversion_rpcs(
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Candidate receives [] from conversion RPCs, outcome moves never inflate counts, and private moves stay hidden."""
    cand_sess = supabase_client.as_persona("candidate")
    leader_sess = supabase_client.as_persona("leader")
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess = supabase_client.as_persona("apprentice")
    d_from, d_to = _date_window(30)

    # 1. Candidate is always denied conversion counts
    assert cand_sess.pipeline_person_counts(["20", "1", "6"], d_from, d_to) == []
    assert cand_sess.customer_person_counts(["20", "1", "6"], d_from, d_to) == []

    # 2. Moving a contact directly to outcome columns must NOT increment milestone counts
    rec_before = leader_sess.pipeline_person_counts(["1"], d_from, d_to)[0]
    cust_before = leader_sess.customer_person_counts(["1"], d_from, d_to)[0]

    cid, _ = _create_ephemeral_contact(leader_sess, unique_tag, suffix="out", biz_class="prospect")
    try:
        leader_sess.move_pipeline_card(cid, "not_now")
        leader_sess.move_pipeline_card(cid, "do_not_contact")
        leader_sess.move_customer_card(cid, "referral_source")
        leader_sess.move_customer_card(cid, "do_not_contact")

        rec_after = leader_sess.pipeline_person_counts(["1"], d_from, d_to)[0]
        cust_after = leader_sess.customer_person_counts(["1"], d_from, d_to)[0]
        assert rec_after == rec_before, f"Outcome moves inflated pipeline_person_counts: {rec_before} -> {rec_after}"
        assert cust_after == cust_before, f"Outcome moves inflated customer_person_counts: {cust_before} -> {cust_after}"
    finally:
        _cleanup_contact(leader_sess, cid)

    # 3. Private downline hides individual moves and conversion counts from uplines while view exposes aggregate integer counts (zero PII)
    try:
        apprentice_sess.set_upline_privacy(contacts_access="private", recruiting_access="private")
        priv_rec_moves = ibo_sess.select("pipeline_moves", filters={"owner_id": "eq.4", "person_id": "eq.9"}).data or []
        priv_cust_moves = ibo_sess.select("customer_moves", filters={"owner_id": "eq.4", "entry_id": "eq.c8"}).data or []
        assert priv_rec_moves == []
        assert priv_cust_moves == []
        assert ibo_sess.pipeline_person_counts(["4"], d_from, d_to) == []
        assert ibo_sess.customer_person_counts(["4"], d_from, d_to) == []
        assert len(apprentice_sess.pipeline_person_counts(["4"], d_from, d_to)) == 1
        assert len(apprentice_sess.customer_person_counts(["4"], d_from, d_to)) == 1

        apprentice_sess.set_upline_privacy(contacts_access="view", recruiting_access="view")
        agg_rec = ibo_sess.pipeline_person_counts(["4"], d_from, d_to)
        agg_cust = ibo_sess.customer_person_counts(["4"], d_from, d_to)
        assert len(agg_rec) == 1 and str(agg_rec[0]["owner_id"]) == "4", (
            f"Expected 1 aggregate recruiting count row for view-only downline '4', got {agg_rec!r}"
        )
        assert len(agg_cust) == 1 and str(agg_cust[0]["owner_id"]) == "4", (
            f"Expected 1 aggregate customer count row for view-only downline '4', got {agg_cust!r}"
        )
        for row in agg_rec:
            assert set(row.keys()) == {"owner_id", "contact", "first_meeting", "first_plan", "registered"}
        for row in agg_cust:
            assert set(row.keys()) == {"owner_id", "contact", "first_meeting", "first_sale", "on_ditto"}
    finally:
        apprentice_sess.reset_upline_privacy(raise_for_status=False)
