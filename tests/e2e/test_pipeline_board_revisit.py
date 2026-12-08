"""Opaque-box E2E tests for Pipeline Board Columns, Ready to revisit, Heat Glow,
Per-Column '+' Contact Picker & List View (F12) and the 'Take off the board'
Outcome & Revisit Timer Flow (F13).

Covers Tiers 1 & 2 across Customer Pipeline and Recruiting Pipeline using
strictly public user sessions and browser interactions. Every test is 100%
brand-neutral and performs complete LIFO move + contact teardown.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal

import pytest
from helpers.personas import SEEDED_FIXTURES, WORKSPACE_ID

if TYPE_CHECKING:
    from helpers.app_driver import AppDriver
    from helpers.supabase_opaque import SupabaseSession
    from playwright.sync_api import Locator, Page


# ======================================================================
# Module-local opaque-box UI & Supabase helpers (DRY)
# ======================================================================

_TEAM_SCOPE_RE = re.compile(r"^\s*Whole\s+(?:team|business)\s*$", re.IGNORECASE)
_MINE_SCOPE_RE = re.compile(r"^\s*Just\s+(?:you|mine|me)\s*$", re.IGNORECASE)
_BOARD_VIEW_RE = re.compile(r"^\s*Board\s*$", re.IGNORECASE)
_LIST_VIEW_RE = re.compile(r"^\s*List\s*$", re.IGNORECASE)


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


_COLUMN_LABEL_MAP: dict[str, tuple[str, str]] = {
    "not_contacted": ("Not contacted yet", r"Not\s+contacted\s+yet"),
    "not_now": ("Not now", r"Not\s+now"),
    "referral_source": ("Referral source", r"Referral\s+source"),
    "not_interested": ("Not interested", r"Not\s+interested"),
    "do_not_contact": ("Do not contact", r"Do\s+not\s+contact"),
}


def _column_by_key(page: Page, col_key: str) -> Locator:
    """Locate a standard pipeline column container by ``data-drop-column`` or fallback."""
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
        count = candidates.count()
        if count > 0:
            # Pass 1 (innermost -> outermost): prefer tightest full-height column wrapper (>= 100px)
            # so a 32-36px header bar containing '+' or '?' is never returned over the full column.
            for idx in range(count - 1, -1, -1):
                cand = candidates.nth(idx)
                if not cand.is_visible():
                    continue
                box = cand.bounding_box()
                if box and box["height"] >= 100:
                    return cand
            # Pass 2 (short/empty column fallback): accept tightest visible interactive container
            for idx in range(count - 1, -1, -1):
                cand = candidates.nth(idx)
                if not cand.is_visible():
                    continue
                if cand.locator("button, li, article").count() > 0:
                    return cand
            return candidates.first
    return by_attr.first


def _revisit_column(page: Page) -> Locator:
    """Locate the always-visible ``Ready to revisit`` column with drop-attribute fallback."""
    main = _main(page)
    direct = main.locator(
        "[data-drop-column='revisit'], [data-column='revisit'], [aria-label^='Ready to revisit' i]"
    )
    if direct.count() > 0:
        return direct.first

    other_drop_cols = page.locator("[data-drop-column]:not([data-drop-column='revisit'])")

    # Structural sibling of [data-drop-column='not_contacted'] containing 'Ready to revisit'
    not_contacted = main.locator("[data-drop-column='not_contacted']").first
    if not_contacted.count() > 0:
        sibling = (
            not_contacted.locator("xpath=../*")
            .filter(has_text=re.compile(r"Ready\s+to\s+revisit", re.IGNORECASE))
            .filter(has_not=other_drop_cols)
        )
        if sibling.count() > 0:
            return sibling.first

    # Separate-band or attribute-less fallback: exclude all containers holding any other drop column
    fallback = (
        main.locator("section, div")
        .filter(has_text=re.compile(r"Ready\s+to\s+revisit", re.IGNORECASE))
        .filter(has_not=other_drop_cols)
    )
    count = fallback.count()
    if count > 0:
        # Prefer tightest column-height (>= 100px) candidate so an above-board tip banner
        # mentioning 'Ready to revisit' (height ~32-48px) is skipped in favor of the actual column.
        for idx in range(count - 1, -1, -1):
            cand = fallback.nth(idx)
            if not cand.is_visible():
                continue
            box = cand.bounding_box()
            if box and box["height"] >= 100:
                return cand
        return fallback.first

    heading = main.get_by_text(re.compile(r"^\s*Ready\s+to\s+revisit\s*$", re.IGNORECASE)).first
    return heading.locator("xpath=ancestor::*[self::section or self::div][1]")


def _expand_column(col: Locator) -> None:
    """Click desktop ``+N more`` truncation button inside ``col`` if present."""
    more_btn = col.locator("button:visible").filter(
        has_text=re.compile(r"^\s*\+\d+\s+more\s*$", re.IGNORECASE)
    )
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
    """Locate the per-column '+' add trigger without colliding with contact names or '+N more'."""
    return col.get_by_role(
        "button",
        name=re.compile(r"^\s*\+\s*$|\b(?:add|place)\b", re.IGNORECASE),
    ).filter(has_not_text=re.compile(r"^\s*\+\d+\s+more\s*$", re.IGNORECASE))


def _wait_visible_overlay(page: Page, *, timeout_ms: int = 8_000) -> Locator:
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


def _card_in_column(col: Locator, person_name: str) -> Locator:
    _expand_column(col)
    return col.locator("button, a, li, article, [role='button'], div").filter(has_text=person_name).last


def _open_card_sheet(page: Page, person_name: str) -> Locator:
    """Click a card or list row for ``person_name`` and wait for the unified CardSheet dialog."""
    _expand_all_columns(page)
    main = _main(page)
    target = main.get_by_text(person_name, exact=False).first
    target.scroll_into_view_if_needed()
    target.click()
    sheet = page.get_by_role("dialog").filter(has_text=person_name).last
    sheet.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(200)
    return sheet


def _open_take_off_board_dialog(page: Page, person_name: str) -> Locator:
    """Open CardSheet for ``person_name`` and launch the 'Take off the board' dialog."""
    sheet = _open_card_sheet(page, person_name)
    btn = sheet.get_by_role("button", name=re.compile(r"take\s+off\s+(?:the\s+)?board", re.IGNORECASE))
    btn.first.wait_for(state="visible", timeout=8_000)
    btn.first.click()

    # Qualify by BOTH outcome options so an underlying CardSheet (even on a Do not contact card) never collides
    dialog = (
        page.get_by_role("dialog")
        .filter(has_text=re.compile(r"Not\s+now", re.IGNORECASE))
        .filter(has_text=re.compile(r"Do\s+not\s+contact", re.IGNORECASE))
        .last
    )
    dialog.wait_for(state="visible", timeout=10_000)
    page.wait_for_timeout(200)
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
    """Set a custom revisit date inside the Take-off-the-board dialog."""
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


def _iso_day_offset(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _poll_card(
    session: SupabaseSession,
    table: str,
    id_col: str,
    cid: str,
    predicate: Callable[[dict[str, Any]], bool],
    *,
    timeout_s: float = 4.0,
) -> dict[str, Any]:
    """Poll ``table`` for ``cid`` every 150ms until ``predicate(row)`` holds or ``timeout_s`` elapses."""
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


def _delete_contact_moves(session: SupabaseSession, contact_id: str) -> None:
    """Undo all ``pipeline_moves`` and ``customer_moves`` for ``contact_id`` in LIFO order."""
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


def _cleanup_contacts_by_name(session: SupabaseSession, exact_name: str) -> None:
    resp = session.select(
        "people",
        columns="id",
        filters={"name": f"eq.{exact_name}"},
        raise_for_status=False,
    )
    if resp.ok and isinstance(resp.data, list):
        for row in resp.data:
            cid = row.get("id")
            if cid:
                _cleanup_contact(session, str(cid))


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
    contact_id = f"e2e-{unique_tag}-{suffix}"
    contact_name = f"E2E Card {unique_tag} {suffix}"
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


def _assert_no_raw_inline_colors(page: Page, root_selector: str = "main#main") -> None:
    """Inspect raw DOM ``style`` attributes (NEVER ``getComputedStyle``) for raw hex/rgb/hsl/oklch colors."""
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
                        cls: typeof el.className === "string" ? el.className.slice(0, 60) : "",
                        style: styleAttr.slice(0, 120),
                    });
                }
            }
            return found;
        }""",
        root_selector,
    )
    assert violations == [], f"Raw hardcoded inline color(s) found under {root_selector!r}: {violations!r}"


def _card_heat_signature(card: Locator, *, exclude_names: tuple[str, ...] = ()) -> dict[str, Any]:
    """Capture visual heat-glow / indicator styling from the full single-card container (independent of person name)."""
    return card.evaluate(
        """(el, excludeNames) => {
            let root = el;
            let cur = el.parentElement;
            while (cur && !cur.matches("[data-drop-column], [data-column], main, body")) {
                const txt = cur.textContent || "";
                if (excludeNames.some((n) => n && txt.includes(n))) break;
                if (cur.querySelectorAll("[data-sensitive='name']").length > 1) break;
                root = cur;
                if (cur.matches("article, li")) break;
                cur = cur.parentElement;
            }
            const s = window.getComputedStyle(root);
            const childVisuals = Array.from(root.querySelectorAll("span, div, svg"))
                .filter((n) => !n.hasAttribute("data-sensitive"))
                .map((n) => {
                    const cs = window.getComputedStyle(n);
                    return `${cs.backgroundColor}|${cs.borderColor}|${cs.borderLeftColor}|${cs.boxShadow}|${cs.backgroundImage}|${cs.color}`;
                })
                .slice(0, 16);
            const badgeTexts = Array.from(root.querySelectorAll("span, div"))
                .filter((n) => !n.hasAttribute("data-sensitive") && n.children.length === 0)
                .map((n) => (n.textContent || "").trim())
                .filter((t) => /^(?:hot|warm|cold)$/i.test(t));
            const heatHolder = root.matches("[data-heat], [data-rating]")
                ? root
                : root.querySelector("[data-heat], [data-rating]");
            const dataHeat = heatHolder
                ? (heatHolder.getAttribute("data-heat") || heatHolder.getAttribute("data-rating") || "")
                : "";
            return {
                boxShadow: s.boxShadow,
                borderColor: s.borderColor,
                borderLeftColor: s.borderLeftColor,
                backgroundColor: s.backgroundColor,
                backgroundImage: s.backgroundImage,
                outlineColor: s.outlineColor,
                dataHeat,
                childVisuals,
                badgeTexts,
            };
        }""",
        list(exclude_names),
    )


# ======================================================================
# Feature F12 — Pipeline Board Columns, Ready to revisit, Heat Glow,
# '+' Contact Picker & List View (6 Tier 1 + 6 Tier 2 = 12 tests)
# ======================================================================


@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_t1_column_order_left_to_right_both_boards(app_session: Callable[..., AppDriver]) -> None:
    """Both boards order Not contacted yet -> Ready to revisit -> active milestones -> outcome columns."""
    driver = app_session("leader")
    page = driver.page

    board_sequences = (
        (
            "recruiting",
            (
                "not_contacted",
                "revisit",
                "contact",
                "first_meeting",
                "first_plan",
                "registered",
                "not_now",
                "referral_source",
                "not_interested",
                "do_not_contact",
            ),
        ),
        (
            "customer",
            (
                "not_contacted",
                "revisit",
                "contact",
                "first_meeting",
                "first_sale",
                "on_ditto",
                "not_now",
                "referral_source",
                "not_interested",
                "do_not_contact",
            ),
        ),
    )

    for board, expected_keys in board_sequences:
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        xs: list[tuple[str, float]] = []
        for key in expected_keys:
            col = _column_by_key(page, key)
            col.wait_for(state="visible", timeout=8_000)
            box = col.bounding_box()
            assert box is not None and box["width"] > 0, f"Column {key!r} missing bounding box on {board}."
            xs.append((key, box["x"]))

        for idx in range(len(xs) - 1):
            left_key, left_x = xs[idx]
            right_key, right_x = xs[idx + 1]
            assert left_x < right_x, (
                f"Expected {left_key!r} (x={left_x}) strictly left of {right_key!r} (x={right_x}) on {board}: {xs}"
            )

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_t1_revisit_due_card_auto_surfaces_in_ready_to_revisit(
    app_session: Callable[..., AppDriver],
) -> None:
    """Due revisit cards (revisit_at <= today) surface in Ready to revisit; future ones stay in Not now."""
    driver = app_session("leader")
    page = driver.page

    rec_due = SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["name"]  # Caleb Moss
    rec_future = SEEDED_FIXTURES["revisit_future"]["recruiting_leader"]["name"]  # Tessa Bell
    cust_due = SEEDED_FIXTURES["revisit_due"]["customer_leader"]["name"]  # Toby Vance
    cust_future = SEEDED_FIXTURES["revisit_future"]["customer_leader"]["name"]  # Nina Cho

    # Recruiting
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    rev_col = _revisit_column(page)
    not_now_col = _column_by_key(page, "not_now")
    _expand_column(rev_col)
    _expand_column(not_now_col)
    assert rec_due in rev_col.inner_text()
    assert rec_future not in rev_col.inner_text()
    assert rec_future in not_now_col.inner_text()

    # Customer
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    cust_rev = _revisit_column(page)
    cust_not_now = _column_by_key(page, "not_now")
    _expand_column(cust_rev)
    _expand_column(cust_not_now)
    assert cust_due in cust_rev.inner_text()
    assert cust_future not in cust_rev.inner_text()
    assert cust_future in cust_not_now.inner_text()

    driver.assert_sensitive(("name",), forbidden_raw_values=(cust_due, cust_future))
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.mode("supabase")
@pytest.mark.visual
def test_f12_t1_heat_glow_and_hot_warm_cold_sort_order(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Cards sort Hot -> Warm -> Cold under Just You scope with token-driven heat styling (zero raw inline colors)."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cold_id, cold_name = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="cold", rating="cold", add_cleanup=driver.add_cleanup
    )
    warm_id, warm_name = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="warm", rating="warm", add_cleanup=driver.add_cleanup
    )
    hot_id, hot_name = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="hot", rating="hot", add_cleanup=driver.add_cleanup
    )

    # Insert into contact column in hot -> warm -> cold order so cold has the newest entered_at
    # (default recency sort entered_at DESC would invert the order if heat sorting broke).
    leader_sess.move_pipeline_card(hot_id, "contact", rating="hot")
    time.sleep(0.05)
    leader_sess.move_pipeline_card(warm_id, "contact", rating="warm")
    time.sleep(0.05)
    leader_sess.move_pipeline_card(cold_id, "contact", rating="cold")

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(200)

    contact_col = _column_by_key(page, "contact")
    _expand_column(contact_col)

    hot_card = _card_in_column(contact_col, hot_name)
    warm_card = _card_in_column(contact_col, warm_name)
    cold_card = _card_in_column(contact_col, cold_name)

    hot_box = hot_card.bounding_box()
    warm_box = warm_card.bounding_box()
    cold_box = cold_card.bounding_box()
    assert hot_box and warm_box and cold_box
    assert hot_box["y"] < warm_box["y"] < cold_box["y"], (
        f"Expected Hot ({hot_box['y']}) < Warm ({warm_box['y']}) < Cold ({cold_box['y']}) order."
    )

    hot_sig = _card_heat_signature(hot_card, exclude_names=(warm_name, cold_name))
    cold_sig = _card_heat_signature(cold_card, exclude_names=(hot_name, warm_name))
    assert hot_sig != cold_sig, (
        f"Expected distinct CSS-token heat glow/visual styling on Hot vs Cold cards, got identical: {hot_sig!r}"
    )

    _assert_no_raw_inline_colors(page, "main#main")
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.mode("supabase")
def test_f12_t1_column_plus_picker_badges_and_inline_new_contact(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Per-column '+' contact picker shows A/B/C tier, heat, column pill, and inline New contact creation."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")
    created_name = f"Inline Pick {unique_tag}"
    driver.add_cleanup(lambda: _cleanup_contacts_by_name(leader_sess, created_name))

    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    # Scope '+' button strictly inside the Contact column
    contact_col = _column_by_key(page, "contact")
    plus_btn = _column_plus_button(contact_col).first
    plus_btn.wait_for(state="visible", timeout=8_000)
    plus_btn.click()

    picker = _wait_visible_overlay(page, timeout_ms=8_000)
    picker_text = picker.inner_text()

    # Active contact Mia Parker ("le-1-4", tier A, hot) should show tier, heat, and current-column pill
    mia_name = SEEDED_FIXTURES["pure_contacts"]["leader_hot"]["name"]
    assert mia_name in picker_text, f"Expected active contact {mia_name!r} in '+' picker."
    assert re.search(r"\bA\b|A-list", picker_text), f"Expected A/B/C tier badge in '+' picker: {picker_text[:250]!r}"
    assert re.search(r"\b(?:Hot|Warm|Cold)\b", picker_text, re.IGNORECASE)
    picker_pill_text = re.sub(
        r"\b(?:new|create|add|search|pick|select)\s+(?:a\s+)?(?:new\s+)?contacts?\b|\badd\s+new\b",
        "",
        picker_text,
        flags=re.IGNORECASE,
    )
    assert re.search(
        r"Not\s+contacted|First\s+sale|On\s+Ditto|First\s+meeting|Not\s+now|Referral\s+source|Contact\s+made",
        picker_pill_text,
        re.IGNORECASE,
    ), f"Expected current-column pill label in '+' picker: {picker_text[:250]!r}"

    # Trigger inline New contact creation inside picker
    new_btn = picker.get_by_role(
        "button", name=re.compile(r"new\s+contact|create\s+contact|add\s+new", re.IGNORECASE)
    ).first
    new_btn.wait_for(state="visible", timeout=6_000)
    new_btn.click()
    page.wait_for_timeout(150)

    active_form = _wait_visible_overlay(page, timeout_ms=8_000)
    name_input = active_form.get_by_label(re.compile(r"name", re.IGNORECASE)).or_(
        active_form.locator("input[type='text'], input:not([type])")
    ).first
    name_input.wait_for(state="visible", timeout=6_000)
    name_input.fill(created_name)

    # Select tier A and rating Hot when exposed on inline form
    tier_a = active_form.get_by_role("button", name=re.compile(r"^\s*A(?:-list)?\s*$", re.IGNORECASE)).or_(
        active_form.get_by_role("radio", name=re.compile(r"^\s*A(?:-list)?\s*$", re.IGNORECASE))
    )
    if tier_a.count() > 0 and tier_a.first.is_visible():
        tier_a.first.click()
    heat_hot = active_form.get_by_role("button", name=re.compile(r"^\s*Hot\s*$", re.IGNORECASE)).or_(
        active_form.get_by_role("radio", name=re.compile(r"^\s*Hot\s*$", re.IGNORECASE))
    )
    if heat_hot.count() > 0 and heat_hot.first.is_visible():
        heat_hot.first.click()

    submit_btn = active_form.get_by_role(
        "button", name=re.compile(r"\b(?:create|add|save|place)\b", re.IGNORECASE)
    ).filter(has_not_text=re.compile(r"cancel", re.IGNORECASE)).last
    submit_btn.click()

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        _expand_column(contact_col)
        if contact_col.get_by_text(created_name).count() > 0:
            break
        page.wait_for_timeout(150)
    contact_col.get_by_text(created_name).first.wait_for(state="visible", timeout=8_000)
    assert created_name in contact_col.inner_text(), f"Created contact {created_name!r} did not appear in Contact column."

    db_rows = leader_sess.select(
        "people",
        columns="id,name,list_tier,rating",
        filters={"name": f"eq.{created_name}"},
    ).data or []
    assert len(db_rows) == 1
    assert db_rows[0]["name"] == created_name

    driver.assert_sensitive(("name",), forbidden_raw_values=(created_name,))
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.visual
def test_f12_t1_list_view_sortable_rows_and_unified_card_sheet(
    app_session: Callable[..., AppDriver],
) -> None:
    """List view renders sortable rows and opens unified CardSheet with <Sensitive> on names and notes."""
    driver = app_session("leader")
    page = driver.page
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)

    _view_switch(page, "list").click()
    page.wait_for_timeout(200)
    main = _main(page)
    rows = main.locator("tbody tr, [role='row']")
    assert rows.count() >= 2, "Expected scannable rows in Recruiting List view."

    # Click a sortable column header (Name / Stage / Heat) to exercise sorting without error
    sort_header = main.locator("th button, [role='columnheader'] button, th[aria-sort]").first
    if sort_header.count() > 0 and sort_header.is_visible():
        sort_header.click()
        page.wait_for_timeout(150)

    # Open Carlos Rivera ("9", seeded note "Bring to Fall Weekend") -> unified CardSheet
    sheet = _open_card_sheet(page, "Carlos Rivera")
    sheet_text = sheet.inner_text()
    assert "Carlos Rivera" in sheet_text
    assert sheet.get_by_role("button", name=re.compile(r"take\s+off\s+(?:the\s+)?board", re.IGNORECASE)).count() > 0
    assert (
        sheet.get_by_role("link", name=re.compile(r"open\s+profile|profile", re.IGNORECASE)).count() > 0
        or sheet.get_by_role("button", name=re.compile(r"open\s+profile|profile", re.IGNORECASE)).count() > 0
    )

    driver.assert_sensitive(
        ("name", "note"),
        forbidden_raw_values=("Carlos Rivera", "Bring to Fall Weekend"),
    )

    page.keyboard.press("Escape")
    sheet.wait_for(state="hidden", timeout=5_000)
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.mode("supabase")
def test_f12_t1_dual_board_same_contact_on_customer_and_recruiting(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """One unified public.people row appears simultaneously on Customer and Recruiting boards."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="dual", biz_class="prospect", add_cleanup=driver.add_cleanup
    )
    leader_sess.move_customer_card(cid, "first_meeting")
    leader_sess.move_pipeline_card(cid, "contact")

    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    cust_col = _column_by_key(page, "first_meeting")
    _expand_column(cust_col)
    assert cname in cust_col.inner_text()

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    rec_col = _column_by_key(page, "contact")
    _expand_column(rec_col)
    assert cname in rec_col.inner_text()

    people_rows = leader_sess.select("people", columns="id,name", filters={"id": f"eq.{cid}"}).data or []
    assert len(people_rows) == 1
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F12")
def test_f12_t2_ready_to_revisit_stays_visible_when_empty(app_session: Callable[..., AppDriver]) -> None:
    """Ready to revisit column remains visibly rendered even when 0 revisit-due cards exist."""
    driver = app_session("new_apprentice")  # "700" has 0 seeded revisit-due cards
    page = driver.page
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)

    not_contacted = _column_by_key(page, "not_contacted")
    revisit = _revisit_column(page)
    contact = _column_by_key(page, "contact")

    revisit.wait_for(state="visible", timeout=8_000)
    nc_box = not_contacted.bounding_box()
    rev_box = revisit.bounding_box()
    c_box = contact.bounding_box()
    assert nc_box and rev_box and c_box
    assert rev_box["width"] > 0 and rev_box["height"] > 0
    assert nc_box["x"] < rev_box["x"] < c_box["x"]

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.mode("supabase")
def test_f12_t2_archived_contact_never_in_plus_picker_or_board_or_list(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Archived contact (A5) never appears in per-column '+' picker, Board, or List view."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="archpick", biz_class="contact", add_cleanup=driver.add_cleanup
    )
    leader_sess.archive_contact(cid)

    for board in ("customer", "recruiting"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)
        _scope_switch(page, "mine").click()
        page.wait_for_timeout(150)
        _expand_all_columns(page)
        assert cname not in _main(page).inner_text()

        # Check '+' picker scoped to Contact column (including picker search if present)
        contact_col = _column_by_key(page, "contact")
        plus_btn = _column_plus_button(contact_col).first
        plus_btn.click()
        picker = _wait_visible_overlay(page, timeout_ms=8_000)
        search_box = picker.locator("input[type='search'], input[type='text'], input[placeholder*='search' i]")
        if search_box.count() > 0 and search_box.first.is_visible():
            search_box.first.fill(unique_tag)
            page.wait_for_timeout(150)
        assert cname not in picker.inner_text(), f"Archived contact leaked into {board} '+' picker."
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)

        # Check List view
        _view_switch(page, "list").click()
        page.wait_for_timeout(150)
        assert cname not in _main(page).inner_text()

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.mode("supabase")
def test_f12_t2_same_active_column_move_rejected_22023(
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Moving a card to its current active column is rejected with SQLSTATE 22023 on both RPCs."""
    leader_sess = supabase_client.as_persona("leader")
    cid, _ = _create_ephemeral_contact(leader_sess, unique_tag, suffix="samecol", biz_class="prospect")
    try:
        leader_sess.move_pipeline_card(cid, "contact")
        leader_sess.move_customer_card(cid, "contact")

        rec_noop = leader_sess.move_pipeline_card(cid, "contact", raise_for_status=False)
        assert not rec_noop.ok and rec_noop.error_code == "22023", (
            f"Expected 22023 for same-column recruiting move, got {rec_noop.status} / {rec_noop.error_code}"
        )

        cust_noop = leader_sess.move_customer_card(cid, "contact", raise_for_status=False)
        assert not cust_noop.ok and cust_noop.error_code == "22023", (
            f"Expected 22023 for same-column customer move, got {cust_noop.status} / {cust_noop.error_code}"
        )
    finally:
        _cleanup_contact(leader_sess, cid)


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.mode("supabase")
def test_f12_t2_prospect_cannot_skip_to_post_registered_and_registered_cannot_move_own_card(
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Prospect skipping directly to a post-Registered step fails 22023; registered self-move fails 42501."""
    leader_sess = supabase_client.as_persona("leader")
    apprentice_sess = supabase_client.as_persona("apprentice")  # person_id = "4"

    # Query existing post-Registered step for leader; create a short-labeled temp one if absent
    existing = leader_sess.select(
        "pipeline_steps",
        columns="id",
        filters={"owner_id": "eq.1", "band": "eq.registered"},
    ).data or []
    created_step_id: str | None = None
    cid: str | None = None
    try:
        if existing:
            post_reg_step_id = str(existing[0]["id"])
        else:
            created_step_id = f"e2e-pr-{unique_tag[-8:]}"
            leader_sess.insert(
                "pipeline_steps",
                {
                    "id": created_step_id,
                    "workspace_id": WORKSPACE_ID,
                    "owner_id": "1",
                    "band": "registered",
                    "label": f"Step {unique_tag[-8:]}",  # <= 24 chars
                    "position": 0,
                },
            )
            post_reg_step_id = created_step_id

        cid, _ = _create_ephemeral_contact(leader_sess, unique_tag, suffix="skipreg", biz_class="prospect")
        leader_sess.move_pipeline_card(cid, "first_plan")

        # 1. Prospect skipping directly to post-Registered step -> 22023
        skip_resp = leader_sess.move_pipeline_card(cid, post_reg_step_id, raise_for_status=False)
        assert not skip_resp.ok and skip_resp.error_code == "22023", (
            f"Expected 22023 when prospect skips to post-Registered step, got {skip_resp.status} / {skip_resp.error_code}"
        )

        # 2. Registered person moving own card to post-Registered step OR 'registered' -> 42501
        self_step = apprentice_sess.move_pipeline_card("4", post_reg_step_id, raise_for_status=False)
        assert not self_step.ok and self_step.error_code == "42501", (
            f"Expected 42501 on registered self-move to post-Registered step, got {self_step.status} / {self_step.error_code}"
        )

        self_reg = apprentice_sess.move_pipeline_card("4", "registered", raise_for_status=False)
        assert not self_reg.ok and self_reg.error_code == "42501", (
            f"Expected 42501 on registered self-move to 'registered', got {self_reg.status} / {self_reg.error_code}"
        )

        # Bonus check: registered person leaving registered band raises 22023 (checked before self-move)
        leave_band = apprentice_sess.move_pipeline_card("4", "not_now", raise_for_status=False)
        assert not leave_band.ok and leave_band.error_code == "22023", (
            f"Expected 22023 when registered person moves to 'not_now', got {leave_band.status} / {leave_band.error_code}"
        )
    finally:
        if cid is not None:
            _cleanup_contact(leader_sess, cid)
        if created_step_id is not None:
            leader_sess.delete("pipeline_steps", filters={"id": f"eq.{created_step_id}"}, raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.visual
def test_f12_t2_light_dark_glass_token_heat_glow_no_raw_colors(
    app_session: Callable[..., AppDriver],
) -> None:
    """Light, Dark, Light+Glass, and Dark+Glass render boards via CSS tokens with zero raw inline colors."""
    driver = app_session("leader")
    page = driver.page

    for board in ("recruiting", "customer"):
        driver.open_pipeline(board=board)
        _wait_board_ready(page)

        driver.set_theme("light", glass=False)
        light_bg = page.evaluate("() => window.getComputedStyle(document.body).backgroundColor")
        _assert_no_raw_inline_colors(page, "main#main")
        driver.assert_healthy(check_overflow=True)

        driver.set_theme("dark", glass=False)
        dark_bg = page.evaluate("() => window.getComputedStyle(document.body).backgroundColor")
        assert dark_bg != light_bg, "Expected surface background token to adapt between Light and Dark themes."
        _assert_no_raw_inline_colors(page, "main#main")
        driver.assert_healthy(check_overflow=True)

        for theme in ("light", "dark"):
            driver.set_theme(theme, glass=True)
            _assert_no_raw_inline_colors(page, "main#main")
            driver.assert_healthy(check_overflow=True)


@pytest.mark.tier2
@pytest.mark.feature("F12")
def test_f12_t2_do_not_contact_card_excluded_from_ready_to_revisit_and_reminders(
    app_session: Callable[..., AppDriver],
) -> None:
    """Seeded Do not contact card (Al Chen) sits in Do not contact and never appears in Ready to revisit or Today."""
    driver = app_session("leader")
    page = driver.page
    dnc_name = SEEDED_FIXTURES["do_not_contact"]["customer_leader"]["name"]  # Al Chen

    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dnc_col = _column_by_key(page, "do_not_contact")
    rev_col = _revisit_column(page)
    _expand_column(dnc_col)
    _expand_column(rev_col)
    assert dnc_name in dnc_col.inner_text()
    assert dnc_name not in rev_col.inner_text()

    # Home Today reminders must also exclude Do not contact
    driver.goto("/")
    page.wait_for_timeout(200)
    assert dnc_name not in _main(page).inner_text()
    driver.assert_healthy()


# ======================================================================
# Feature F13 — 'Take off the board' Outcome & Revisit Timer Flow
# 6 Tier 1 + 6 Tier 2 = 12 tests
# ======================================================================


@pytest.mark.tier1
@pytest.mark.feature("F13")
def test_f13_t1_take_off_board_dialog_shows_all_outcomes_and_revisit_options(
    app_session: Callable[..., AppDriver],
) -> None:
    """Take-off-the-board dialog presents all 4 outcomes, revisit presets, custom date, Never, and note input."""
    driver = app_session("leader")
    page = driver.page
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dialog = _open_take_off_board_dialog(page, SEEDED_FIXTURES["customers"]["c1"]["name"])
    text = dialog.inner_text()
    for outcome in ("Not now", "Referral source", "Not interested", "Do not contact"):
        assert re.search(outcome, text, re.IGNORECASE), f"Missing outcome {outcome!r} in Take-off-the-board dialog."

    _select_outcome(dialog, re.compile(r"^\s*Not\s+now\b", re.IGNORECASE))
    not_now_text = dialog.inner_text()
    assert re.search(r"\b(?:1\s*m|1\s*mo|1\s*month)\b", not_now_text, re.IGNORECASE)
    assert re.search(r"\b(?:3\s*m|3\s*mo|3\s*months)\b", not_now_text, re.IGNORECASE)
    assert re.search(r"\b(?:6\s*m|6\s*mo|6\s*months)\b", not_now_text, re.IGNORECASE)
    assert re.search(r"\b(?:1\s*y|1\s*yr|1\s*year|12\s*m)\b", not_now_text, re.IGNORECASE)
    assert re.search(r"never(?:\s+contact\s+again)?|don.?t\s+revisit|no\s+revisit", not_now_text, re.IGNORECASE)
    assert (
        dialog.locator("input[type='date']").count() > 0
        or re.search(r"custom|pick\s+a?\s*date", not_now_text, re.IGNORECASE)
    )
    assert dialog.locator("textarea, input[type='text']").count() > 0

    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden", timeout=5_000)
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t1_not_now_preset_or_custom_date_persists_and_undo_works(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Moving to Not now via UI persists revisit_at/revisit_note and Undo toast restores prior active column."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="notnow", biz_class="prospect", add_cleanup=driver.add_cleanup
    )
    leader_sess.move_pipeline_card(cid, "contact")

    target_date = _iso_day_offset(90)
    note_text = f"Check back Q3 {unique_tag}"

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dialog = _open_take_off_board_dialog(page, cname)
    _select_outcome(dialog, re.compile(r"^\s*Not\s+now\b", re.IGNORECASE))
    _fill_revisit_date(dialog, target_date)
    _fill_revisit_note(dialog, note_text)
    _confirm_take_off_board(dialog)

    driver.wait_for_toast(re.compile(r"moved|taken\s+off|not\s+now|undo", re.IGNORECASE))

    # Verify DB persisted column, revisit_at, revisit_note
    card_row = _poll_card(
        leader_sess,
        "pipeline_cards",
        "person_id",
        cid,
        lambda r: r.get("column_id") == "not_now",
    )
    assert card_row.get("column_id") == "not_now"
    assert card_row.get("revisit_at") == target_date
    assert card_row.get("revisit_note") == note_text

    # Click Undo on Sonner toast -> card returns to 'contact' with revisit fields cleared
    undo_btn = page.locator("[data-sonner-toast]").get_by_role("button", name=re.compile(r"undo", re.IGNORECASE)).first
    undo_btn.wait_for(state="visible", timeout=6_000)
    undo_btn.click()

    restored_row = _poll_card(
        leader_sess,
        "pipeline_cards",
        "person_id",
        cid,
        lambda r: r.get("column_id") == "contact",
    )
    assert restored_row.get("column_id") == "contact"
    assert restored_row.get("revisit_at") is None
    assert restored_row.get("revisit_note") is None

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t1_referral_source_preserves_revisit_at_and_note(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Moving to Referral source preserves revisit_at and revisit_note on both Recruiting and Customer boards."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="ref", biz_class="prospect", add_cleanup=driver.add_cleanup
    )
    leader_sess.move_pipeline_card(cid, "contact")
    leader_sess.move_customer_card(cid, "contact")

    rec_date = _iso_day_offset(90)
    rec_note = f"Happy to introduce coworkers {unique_tag}"
    cust_date = _iso_day_offset(60)
    cust_note = f"Refers neighbors for home products {unique_tag}"

    # Recruiting UI flow
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dialog = _open_take_off_board_dialog(page, cname)
    _select_outcome(dialog, re.compile(r"^\s*Referral\s+source\b", re.IGNORECASE))
    _fill_revisit_date(dialog, rec_date)
    _fill_revisit_note(dialog, rec_note)
    _confirm_take_off_board(dialog)
    dialog.wait_for(state="hidden", timeout=8_000)

    rec_row = _poll_card(
        leader_sess,
        "pipeline_cards",
        "person_id",
        cid,
        lambda r: r.get("column_id") == "referral_source",
    )
    assert rec_row == {"column_id": "referral_source", "revisit_at": rec_date, "revisit_note": rec_note}

    # Customer RPC parity
    leader_sess.move_customer_card(cid, "referral_source", revisit_at=cust_date, revisit_note=cust_note)
    cust_row = leader_sess.select(
        "customer_cards",
        columns="column_id,revisit_at,revisit_note",
        filters={"entry_id": f"eq.{cid}"},
    ).data[0]
    assert cust_row == {"column_id": "referral_source", "revisit_at": cust_date, "revisit_note": cust_note}

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t1_not_interested_preserves_revisit_at_and_note(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Moving to Not interested preserves revisit_at and revisit_note on both Customer and Recruiting boards."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="notint", biz_class="prospect", add_cleanup=driver.add_cleanup
    )
    leader_sess.move_customer_card(cid, "contact")
    leader_sess.move_pipeline_card(cid, "contact")

    target_date = _iso_day_offset(180)
    cust_note = f"Still friends, check in later {unique_tag}"
    rec_note = f"Not looking for side work now {unique_tag}"

    # Customer UI flow
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dialog = _open_take_off_board_dialog(page, cname)
    _select_outcome(dialog, re.compile(r"^\s*Not\s+interested\b", re.IGNORECASE))
    _fill_revisit_date(dialog, target_date)
    _fill_revisit_note(dialog, cust_note)
    _confirm_take_off_board(dialog)
    dialog.wait_for(state="hidden", timeout=8_000)

    cust_row = _poll_card(
        leader_sess,
        "customer_cards",
        "entry_id",
        cid,
        lambda r: r.get("column_id") == "not_interested",
    )
    assert cust_row == {"column_id": "not_interested", "revisit_at": target_date, "revisit_note": cust_note}

    # Recruiting RPC parity
    leader_sess.move_pipeline_card(cid, "not_interested", revisit_at=target_date, revisit_note=rec_note)
    rec_row = leader_sess.select(
        "pipeline_cards",
        columns="column_id,revisit_at,revisit_note",
        filters={"person_id": f"eq.{cid}"},
    ).data[0]
    assert rec_row == {"column_id": "not_interested", "revisit_at": target_date, "revisit_note": rec_note}

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t1_moving_revisit_due_card_to_active_column_clears_revisit_fields(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Moving a revisit-due card back to an active column clears revisit_at & revisit_note and leaves Ready to revisit."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="reengage", biz_class="prospect", add_cleanup=driver.add_cleanup
    )
    past_date = _iso_day_offset(-2)
    note = f"Ready for follow-up {unique_tag}"
    leader_sess.move_pipeline_card(cid, "not_now", revisit_at=past_date, revisit_note=note)
    leader_sess.move_customer_card(cid, "not_now", revisit_at=past_date, revisit_note=note)

    # Confirm card surfaces in Ready to revisit on Recruiting UI
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    rev_col = _revisit_column(page)
    _expand_column(rev_col)
    assert cname in rev_col.inner_text()

    # Move back into active columns on both boards
    leader_sess.move_pipeline_card(cid, "first_meeting")
    leader_sess.move_customer_card(cid, "contact")

    rec_row = leader_sess.select(
        "pipeline_cards",
        columns="column_id,revisit_at,revisit_note",
        filters={"person_id": f"eq.{cid}"},
    ).data[0]
    cust_row = leader_sess.select(
        "customer_cards",
        columns="column_id,revisit_at,revisit_note",
        filters={"entry_id": f"eq.{cid}"},
    ).data[0]
    assert rec_row == {"column_id": "first_meeting", "revisit_at": None, "revisit_note": None}
    assert cust_row == {"column_id": "contact", "revisit_at": None, "revisit_note": None}

    # Reload UI and verify card moved out of Ready to revisit into First meeting
    page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)
    rev_after = _revisit_column(page)
    fm_col = _column_by_key(page, "first_meeting")
    _expand_column(rev_after)
    _expand_column(fm_col)
    assert cname not in rev_after.inner_text()
    assert cname in fm_col.inner_text()

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t1_undo_move_restores_prior_revisit_at_and_note(
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Deleting the latest move (< 1h) restores prior column_id, revisit_at, and revisit_note from booking_before."""
    leader_sess = supabase_client.as_persona("leader")
    cid, _ = _create_ephemeral_contact(leader_sess, unique_tag, suffix="undorev", biz_class="prospect")
    d1 = _iso_day_offset(30)
    n1 = f"Restore me {unique_tag}"
    try:
        leader_sess.move_pipeline_card(cid, "not_now", revisit_at=d1, revisit_note=n1)
        leader_sess.move_customer_card(cid, "not_now", revisit_at=d1, revisit_note=n1)

        rec_active = leader_sess.move_pipeline_card(cid, "contact")
        cust_active = leader_sess.move_customer_card(cid, "contact")
        rec_move_id = rec_active.data["move"]["id"]
        cust_move_id = cust_active.data["move"]["id"]

        # Undo latest move on both boards
        leader_sess.delete("pipeline_moves", filters={"id": f"eq.{rec_move_id}"})
        leader_sess.delete("customer_moves", filters={"id": f"eq.{cust_move_id}"})

        rec_card = leader_sess.select(
            "pipeline_cards",
            columns="column_id,revisit_at,revisit_note",
            filters={"person_id": f"eq.{cid}"},
        ).data[0]
        cust_card = leader_sess.select(
            "customer_cards",
            columns="column_id,revisit_at,revisit_note",
            filters={"entry_id": f"eq.{cid}"},
        ).data[0]
        assert rec_card == {"column_id": "not_now", "revisit_at": d1, "revisit_note": n1}
        assert cust_card == {"column_id": "not_now", "revisit_at": d1, "revisit_note": n1}
    finally:
        _cleanup_contact(leader_sess, cid)


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t2_do_not_contact_clears_revisit_and_hides_timing_ui(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Selecting Do not contact hides/disables revisit timing in UI and ALWAYS nulls revisit fields in DB."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="dnc", biz_class="prospect", add_cleanup=driver.add_cleanup
    )
    past = _iso_day_offset(-1)
    leader_sess.move_pipeline_card(cid, "not_now", revisit_at=past, revisit_note="Old reminder")
    leader_sess.move_customer_card(cid, "not_now", revisit_at=past, revisit_note="Old reminder")

    # UI flow on Recruiting: select Do not contact -> timing controls hidden or disabled
    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dialog = _open_take_off_board_dialog(page, cname)
    _select_outcome(dialog, re.compile(r"^\s*Do\s+not\s+contact\b", re.IGNORECASE))

    date_inputs = dialog.locator("input[type='date']:visible")
    if date_inputs.count() > 0:
        assert date_inputs.first.is_disabled(), "Date picker must be hidden or disabled for Do not contact."
    preset_3m = dialog.get_by_role("button", name=re.compile(r"\b(?:3\s*m|3\s*months)\b", re.IGNORECASE))
    if preset_3m.count() > 0 and preset_3m.first.is_visible():
        assert preset_3m.first.is_disabled(), "Revisit presets must be hidden or disabled for Do not contact."

    _confirm_take_off_board(dialog)
    dialog.wait_for(state="hidden", timeout=8_000)

    rec_row = _poll_card(
        leader_sess,
        "pipeline_cards",
        "person_id",
        cid,
        lambda r: r.get("column_id") == "do_not_contact",
    )
    assert rec_row == {"column_id": "do_not_contact", "revisit_at": None, "revisit_note": None}

    rev_col = _revisit_column(page)
    _expand_column(rev_col)
    assert cname not in rev_col.inner_text()

    # Customer RPC: even when caller explicitly passes revisit_at & revisit_note, DB MUST store null/null
    leader_sess.move_customer_card(
        cid,
        "do_not_contact",
        revisit_at=past,
        revisit_note="Must always be cleared",
    )
    cust_row = leader_sess.select(
        "customer_cards",
        columns="column_id,revisit_at,revisit_note",
        filters={"entry_id": f"eq.{cid}"},
    ).data[0]
    assert cust_row == {"column_id": "do_not_contact", "revisit_at": None, "revisit_note": None}

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t2_revisit_note_boundary_500_succeeds_501_rejected(
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Exact revisit_note boundary: 500 chars succeeds on both RPCs; 501 chars fails with 23514."""
    leader_sess = supabase_client.as_persona("leader")
    cid, _ = _create_ephemeral_contact(leader_sess, unique_tag, suffix="len500", biz_class="prospect")
    note_500 = "x" * 500
    note_501 = "y" * 501
    target_date = _iso_day_offset(45)

    try:
        # 500 chars succeeds on both boards
        rec_ok = leader_sess.move_pipeline_card(cid, "not_now", revisit_at=target_date, revisit_note=note_500)
        cust_ok = leader_sess.move_customer_card(cid, "not_now", revisit_at=target_date, revisit_note=note_500)
        assert rec_ok.ok and cust_ok.ok
        assert len(rec_ok.data["card"]["revisit_note"]) == 500
        assert len(cust_ok.data["card"]["revisit_note"]) == 500

        # 501 chars rejected with 23514 on both boards
        rec_bad = leader_sess.move_pipeline_card(
            cid, "not_now", revisit_at=target_date, revisit_note=note_501, raise_for_status=False
        )
        cust_bad = leader_sess.move_customer_card(
            cid, "not_now", revisit_at=target_date, revisit_note=note_501, raise_for_status=False
        )
        assert not rec_bad.ok and rec_bad.error_code == "23514", (
            f"Expected 23514 on 501-char recruiting revisit_note, got {rec_bad.status} / {rec_bad.error_code}"
        )
        assert not cust_bad.ok and cust_bad.error_code == "23514", (
            f"Expected 23514 on 501-char customer revisit_note, got {cust_bad.status} / {cust_bad.error_code}"
        )
    finally:
        _cleanup_contact(leader_sess, cid)


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t2_same_column_update_only_revisit_at_or_only_note_succeeds(
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Updating ONLY revisit_at or ONLY revisit_note while in not_now/referral_source/not_interested succeeds; exact no-op fails 22023."""
    leader_sess = supabase_client.as_persona("leader")
    cid, _ = _create_ephemeral_contact(leader_sess, unique_tag, suffix="sameupd", biz_class="prospect")
    d1 = _iso_day_offset(30)
    d2 = _iso_day_offset(90)
    n1 = f"First note {unique_tag}"
    n2 = f"Updated note {unique_tag}"

    try:
        for outcome in ("not_now", "referral_source", "not_interested"):
            for rpc_fn in (leader_sess.move_pipeline_card, leader_sess.move_customer_card):
                r1 = rpc_fn(cid, outcome, revisit_at=d1, revisit_note=n1)
                assert r1.ok

                # Same column, only revisit_at changed -> SUCCEEDS
                r2 = rpc_fn(cid, outcome, revisit_at=d2, revisit_note=n1)
                assert r2.ok and r2.data["card"]["revisit_at"] == d2 and r2.data["card"]["revisit_note"] == n1

                # Same column, only revisit_note changed -> SUCCEEDS
                r3 = rpc_fn(cid, outcome, revisit_at=d2, revisit_note=n2)
                assert r3.ok and r3.data["card"]["revisit_at"] == d2 and r3.data["card"]["revisit_note"] == n2

                # Exact identical repeat -> fails 22023 ('Already there')
                r4 = rpc_fn(cid, outcome, revisit_at=d2, revisit_note=n2, raise_for_status=False)
                assert not r4.ok and r4.error_code == "22023", (
                    f"Expected 22023 for identical {outcome} no-op, got {r4.status} / {r4.error_code}"
                )
    finally:
        _cleanup_contact(leader_sess, cid)


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.mode("supabase")
def test_f13_t2_never_contact_again_stores_null_revisit_stays_off_ready_to_revisit(
    app_session: Callable[..., AppDriver],
    supabase_client: Any,
    unique_tag: str,
) -> None:
    """Selecting 'Never contact again' on Not interested stores revisit_at=null and keeps card off Ready to revisit."""
    driver = app_session("leader")
    page = driver.page
    leader_sess = supabase_client.as_persona("leader")

    cid, cname = _create_ephemeral_contact(
        leader_sess, unique_tag, suffix="never", biz_class="prospect", add_cleanup=driver.add_cleanup
    )
    leader_sess.move_pipeline_card(cid, "not_now", revisit_at=_iso_day_offset(-1), revisit_note="Due now")
    final_note = f"Keep friendly, no follow-up {unique_tag}"

    driver.open_pipeline(board="recruiting")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dialog = _open_take_off_board_dialog(page, cname)
    _select_outcome(dialog, re.compile(r"^\s*Not\s+interested\b", re.IGNORECASE))

    never_opt = (
        dialog.get_by_role("button", name=re.compile(r"never(?:\s+contact\s+again)?|no\s+revisit|don.?t\s+revisit", re.IGNORECASE))
        .or_(dialog.get_by_role("radio", name=re.compile(r"never(?:\s+contact\s+again)?|no\s+revisit|don.?t\s+revisit", re.IGNORECASE)))
    ).first
    never_opt.wait_for(state="visible", timeout=6_000)
    never_opt.click()
    page.wait_for_timeout(120)

    _fill_revisit_note(dialog, final_note)
    _confirm_take_off_board(dialog)
    dialog.wait_for(state="hidden", timeout=8_000)

    row = _poll_card(
        leader_sess,
        "pipeline_cards",
        "person_id",
        cid,
        lambda r: r.get("column_id") == "not_interested",
    )
    assert row.get("column_id") == "not_interested"
    assert row.get("revisit_at") is None
    assert row.get("revisit_note") == final_note

    rev_col = _revisit_column(page)
    ni_col = _column_by_key(page, "not_interested")
    _expand_column(rev_col)
    _expand_column(ni_col)
    assert cname not in rev_col.inner_text()
    assert cname in ni_col.inner_text()

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F13")
def test_f13_t2_ui_revisit_note_enforces_500_char_limit(app_session: Callable[..., AppDriver]) -> None:
    """Take-off-the-board dialog enforces the 500-char revisit_note limit (maxLength clamp or validation block)."""
    driver = app_session("leader")
    page = driver.page
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)
    _scope_switch(page, "mine").click()
    page.wait_for_timeout(150)

    dialog = _open_take_off_board_dialog(page, SEEDED_FIXTURES["customers"]["c1"]["name"])
    _select_outcome(dialog, re.compile(r"^\s*Not\s+now\b", re.IGNORECASE))

    note_input = _fill_revisit_note(dialog, "z" * 501)
    page.wait_for_timeout(120)
    actual_val = note_input.input_value()

    confirm_btn = dialog.get_by_role(
        "button", name=re.compile(r"\b(?:take\s+off|confirm|move|save|apply)\b", re.IGNORECASE)
    ).filter(has_not_text=re.compile(r"cancel", re.IGNORECASE)).last
    clamped = len(actual_val) <= 500
    blocked = confirm_btn.is_disabled() or bool(
        re.search(r"500|too\s+long|max|character", dialog.inner_text(), re.IGNORECASE)
    )
    assert clamped or blocked, (
        f"Expected UI revisit_note to clamp <= 500 chars or show validation error, got len={len(actual_val)}."
    )

    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden", timeout=5_000)
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.mobile
@pytest.mark.visual
def test_f13_t2_mobile_take_off_board_dialog_fits_no_overflow(
    app_session: Callable[..., AppDriver],
) -> None:
    """Mobile 375x812 Take-off-the-board dialog fits cleanly without horizontal overflow across themes."""
    driver = app_session("leader", viewport="mobile")
    page = driver.page
    driver.open_pipeline(board="customer")
    _wait_board_ready(page)

    dialog = _open_take_off_board_dialog(page, SEEDED_FIXTURES["customers"]["c1"]["name"])
    _select_outcome(dialog, re.compile(r"^\s*Not\s+now\b", re.IGNORECASE))

    for theme, glass in (("light", False), ("dark", False), ("dark", True)):
        driver.set_theme(theme, glass=glass)
        page.wait_for_timeout(150)
        box = dialog.bounding_box()
        assert box is not None and box["width"] > 0
        assert box["x"] >= -1 and box["x"] + box["width"] <= 376, (
            f"Take-off-the-board dialog overflows 375px mobile viewport ({theme}, glass={glass}): {box}"
        )
        driver.assert_healthy(check_overflow=True)

    page.keyboard.press("Escape")
    dialog.wait_for(state="hidden", timeout=5_000)
    driver.assert_healthy(check_overflow=True)
