"""Opaque-box E2E tests for F1 (Unified People Schema & Contact Archive),
F2 (DB Fixes, Goals, Recursive Visibility, Revisit & Archive Sales Preservation),
and F5 (Dual-Mode Data Layer, Sync, Archive & Growth Path Consistency).

All tests interact strictly through public PostgREST / RPC endpoints with
standard demo user JWTs (public anon key only, zero RLS bypass) and/or real
Playwright browser navigation via ``AppDriver``. Zero ``src/`` imports, zero
internal React/Zustand inspection, and 100% brand-neutral per ``AGENTS.md``.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import pytest
from helpers.app_driver import AppDriver
from helpers.brand_guard import assert_page_brand_neutral
from helpers.config import E2EConfig
from helpers.personas import PERSONAS, SEEDED_FIXTURES, WORKSPACE_ID
from helpers.supabase_opaque import SupabaseOpaqueClient, SupabaseSession

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

# ---------------------------------------------------------------------------
# Shared Regexes & Constants (Strict Opaque-Box Semantic Locators)
# ---------------------------------------------------------------------------
_CONTACTS_SEG_RE = re.compile(r"^Contacts\b", re.IGNORECASE)
_TEAM_SEG_RE = re.compile(r"^Team(?:\s*\(IBOs?\))?\b", re.IGNORECASE)
_ARCHIVE_ACTION_RE = re.compile(r"^Archive(?:\s+(?:contact|person))?$", re.IGNORECASE)
_ARCHIVE_CONFIRM_RE = re.compile(
    r"^(?:Archive(?:\s+(?:contact|person))?|Confirm|Yes,?\s+archive)\b",
    re.IGNORECASE,
)
_RESTORE_ACTION_RE = re.compile(
    r"^(?:Restore(?:\s+(?:contact|person))?|Unarchive(?:\s+(?:contact|person))?)$",
    re.IGNORECASE,
)
_RESTORE_CONFIRM_RE = re.compile(
    r"^(?:Restore(?:\s+(?:contact|person))?|Unarchive|Confirm|Yes,?\s+(?:restore|unarchive))\b",
    re.IGNORECASE,
)
_ARCHIVED_BADGE_RE = re.compile(r"\bArchived\b", re.IGNORECASE)
_PURCHASES_TAB_RE = re.compile(r"^(?:Purchases|Customer|Sales|Orders)\b", re.IGNORECASE)
_LOCKED_PANEL_RE = re.compile(
    r"(?:opens\s+when\s+you\s+register|unlocks\s+when\s+you|switched\s+on|not\s+available\s+yet|register)",
    re.IGNORECASE,
)
_GOAL_COLUMNS: tuple[str, ...] = (
    "mg1_goal",
    "customer_meeting_goal",
    "personal_mg1_goal",
    "personal_customer_meeting_goal",
)


# ---------------------------------------------------------------------------
# PostgREST / Cleanup Helpers (F1, F2 & Supabase-mode F5)
# ---------------------------------------------------------------------------
def _iso_days_from_today(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _current_month_key() -> str:
    today = date.today()
    return f"{today.year:04d}-{today.month:02d}"


def _contact_payload(
    contact_id: str,
    *,
    name: str,
    biz_class: str = "contact",
    owner_id: str | None = None,
    sponsor_id: str | None = None,
    list_tier: str | None = None,
    rating: str | None = None,
    how_known: str | None = None,
    email: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": contact_id,
        "workspace_id": WORKSPACE_ID,
        "name": name,
        "biz_class": biz_class,
    }
    if owner_id is not None:
        payload["owner_id"] = owner_id
    if sponsor_id is not None:
        payload["sponsor_id"] = sponsor_id
    if list_tier is not None:
        payload["list_tier"] = list_tier
    if rating is not None:
        payload["rating"] = rating
    if how_known is not None:
        payload["how_known"] = how_known
    if email is not None:
        payload["email"] = email
    if extra:
        payload.update(extra)
    return payload


def _delete_rows_lifo(items: list[tuple[SupabaseSession, str]], table: str) -> None:
    """Delete tracked rows in strict reverse (LIFO) order using their owning sessions."""
    for sess, row_id in reversed(items):
        sess.delete(table, filters={"id": f"eq.{row_id}"}, raise_for_status=False)


def _snapshot_team_settings(sess: SupabaseSession, person_id: str) -> dict[str, Any] | None:
    resp = sess.select(
        "pipeline_team_settings",
        columns="person_id," + ",".join(_GOAL_COLUMNS),
        filters={"person_id": f"eq.{person_id}"},
    )
    rows = list(resp.data or [])
    return dict(rows[0]) if rows else None


def _restore_team_settings(
    sess: SupabaseSession,
    person_id: str,
    snapshot: dict[str, Any] | None,
) -> None:
    if snapshot is None:
        sess.delete(
            "pipeline_team_settings",
            filters={"person_id": f"eq.{person_id}"},
            raise_for_status=False,
        )
        return
    patch = {col: snapshot.get(col) for col in _GOAL_COLUMNS}
    sess.update(
        "pipeline_team_settings",
        patch,
        filters={"person_id": f"eq.{person_id}"},
        raise_for_status=False,
    )


def _find_monthly_total(
    totals: list[dict[str, Any]],
    person_id: str,
    month: str,
) -> dict[str, Any] | None:
    for row in totals:
        if str(row.get("person_id")) == person_id and str(row.get("month")) == month:
            return dict(row)
    return None


# ---------------------------------------------------------------------------
# Resilient Semantic UI Helpers (F5 Dual-Mode Browser Tests)
# ---------------------------------------------------------------------------
def _people_segment_control(page: Page, kind: Literal["contacts", "team"]) -> Locator:
    pat = _CONTACTS_SEG_RE if kind == "contacts" else _TEAM_SEG_RE
    main = page.locator("main#main")
    return (
        main.get_by_role("tab", name=pat)
        .or_(main.get_by_role("button", name=pat))
        .or_(main.get_by_role("radio", name=pat))
        .or_(main.get_by_role("link", name=pat))
    )


def _select_people_segment(page: Page, kind: Literal["contacts", "team"]) -> None:
    ctrl = _people_segment_control(page, kind).first
    ctrl.wait_for(state="visible")
    ctrl.click()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        state = ctrl.evaluate(
            """el => {
                const isActive =
                    el.getAttribute("aria-pressed") === "true"
                    || el.getAttribute("aria-selected") === "true"
                    || el.getAttribute("aria-checked") === "true"
                    || el.getAttribute("aria-current") === "page"
                    || el.getAttribute("aria-current") === "true"
                    || el.getAttribute("data-state") === "active"
                    || el.getAttribute("data-state") === "on"
                    || el.getAttribute("data-state") === "checked"
                    || el.getAttribute("data-status") === "active";
                const isExplicitlyInactive =
                    el.getAttribute("aria-pressed") === "false"
                    || el.getAttribute("aria-selected") === "false"
                    || el.getAttribute("aria-checked") === "false"
                    || el.getAttribute("aria-current") === "false"
                    || el.getAttribute("data-state") === "inactive"
                    || el.getAttribute("data-state") === "off"
                    || el.getAttribute("data-state") === "unchecked"
                    || el.getAttribute("data-status") === "inactive";
                return { isActive, isExplicitlyInactive };
            }"""
        )
        if state["isActive"] or (not state["isExplicitlyInactive"] and f"seg={kind}" in page.url):
            return
        page.wait_for_timeout(100)
    raise AssertionError(
        f"Expected {kind!r} segment control on /people to become active (url={page.url!r})."
    )


def _people_search_input(page: Page) -> Locator:
    main = page.locator("main#main")
    return (
        main.get_by_role("searchbox")
        .or_(main.get_by_placeholder(re.compile(r"search", re.IGNORECASE)))
        .first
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


def _set_people_archived_view(page: Page, *, show_archived: bool) -> None:
    """Toggle or select the Archived contacts view/filter on /people."""
    main = page.locator("main#main")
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
        popup_attr = (ctrl.get_attribute("aria-haspopup") or "").lower()
        role_attr = (ctrl.get_attribute("role") or "").lower()
        tag = str(ctrl.evaluate("el => el.tagName.toLowerCase()"))
        if popup_attr in ("menu", "listbox") or role_attr == "combobox" or tag == "select":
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

    assert trigger_el is not None, (
        "Could not locate an Archived view/filter control on /people."
    )

    option_re = (
        re.compile(
            r"^(?:Show\s+)?Archived(?:\s+(?:only|contacts))?\b|^Include\s+archived\b",
            re.IGNORECASE,
        )
        if show_archived
        else re.compile(
            r"^(?:Active(?:\s+(?:only|contacts))?|All\s+active|Hide\s+archived|Hidden)\b",
            re.IGNORECASE,
        )
    )

    tag = str(trigger_el.evaluate("el => el.tagName.toLowerCase()"))
    if tag == "select":
        opt_val = trigger_el.evaluate(
            """(sel, pat) => {
                const re = new RegExp(pat, "i");
                for (const o of sel.options) {
                    const label = (o.textContent || "").replace(/\\s+/g, " ").trim();
                    const val = (o.value || "").trim();
                    if (re.test(label) || re.test(val)) {
                        return o.value;
                    }
                }
                return null;
            }""",
            option_re.pattern,
        )
        assert opt_val is not None, (
            f"Could not find <select> option matching {option_re.pattern!r} "
            f"(show_archived={show_archived})."
        )
        trigger_el.select_option(opt_val)
        page.wait_for_timeout(200)
        return

    trigger_el.click()
    choice = (
        page.get_by_role("option", name=option_re)
        .or_(page.get_by_role("menuitemradio", name=option_re))
        .or_(page.get_by_role("menuitemcheckbox", name=option_re))
        .or_(page.get_by_role("menuitem", name=option_re))
    ).first
    choice.wait_for(state="visible")
    choice.click()
    if page.locator("[role='menu']:visible").count() > 0:
        page.keyboard.press("Escape")
    page.wait_for_timeout(200)


def _trigger_profile_action(
    driver: AppDriver,
    action_re: re.Pattern[str],
    confirm_re: re.Pattern[str],
) -> None:
    """Click a direct or overflow-menu profile action and confirm any dialog."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    page = driver.page
    main = page.locator("main#main")
    direct = main.get_by_role("button", name=action_re)
    if direct.count() > 0 and direct.first.is_visible():
        direct.first.click()
    else:
        more = main.get_by_role(
            "button",
            name=re.compile(r"^(?:More(?:\s+(?:actions|options|for\b.*))?|Actions)$", re.IGNORECASE),
        ).first
        more.wait_for(state="visible")
        more.click()
        item = page.get_by_role("menuitem", name=action_re).first
        item.wait_for(state="visible")
        item.click()

    confirm_box = page.get_by_role("alertdialog").or_(page.get_by_role("dialog"))
    try:
        confirm_box.first.wait_for(state="visible", timeout=1_500)
    except PlaywrightTimeoutError:
        return
    confirm_btn = confirm_box.first.get_by_role("button", name=confirm_re).first
    confirm_btn.wait_for(state="visible")
    confirm_btn.click()
    confirm_box.first.wait_for(state="hidden", timeout=driver.config.default_timeout_ms)


def _open_profile_tab(page: Page, tab_name_re: re.Pattern[str]) -> bool:
    """Click a profile tab if visible and not already active; return True when present."""
    tab = page.locator("main#main").get_by_role("tab", name=tab_name_re)
    if tab.count() > 0 and tab.first.is_visible():
        if not _is_control_active(tab.first):
            tab.first.click()
            page.wait_for_timeout(150)
        return True
    return False


def _wait_for_profile_purchase_text(
    page: Page,
    expected_text: str,
    *,
    timeout_ms: int = 8_000,
) -> str:
    """Wait for purchase text on Overview or an optional Purchases tab; return combined text."""
    main = page.locator("main#main")
    initial_text = main.inner_text()
    if expected_text in initial_text:
        return initial_text

    tab_loc = main.get_by_role("tab", name=_PURCHASES_TAB_RE)
    if tab_loc.count() > 0 and tab_loc.first.is_visible():
        overview_deadline = time.monotonic() + 1.5
        while time.monotonic() < overview_deadline:
            initial_text = main.inner_text()
            if expected_text in initial_text:
                return initial_text
            page.wait_for_timeout(150)
        _open_profile_tab(page, _PURCHASES_TAB_RE)

    _wait_for_text_state(main, expected_text, present=True, timeout_ms=timeout_ms)
    return initial_text + "\n" + main.inner_text()


def _inspect_profile_archive_ui(page: Page) -> dict[str, Any]:
    """Inspect Hero/Banner/Status/Restore-action archived indicators, excluding activity logs."""
    return dict(
        page.evaluate(
            """(patterns) => {
                const main = document.querySelector("main#main");
                if (!main) {
                    return {
                        hasBannerOrBadge: false,
                        hasRestoreBtn: false,
                        hasArchiveBtn: false,
                        excerpt: "",
                    };
                }
                const archivedRe = new RegExp(patterns.archived, "i");
                const restoreRe = new RegExp(patterns.restore, "i");
                const archiveRe = new RegExp(patterns.archive, "i");
                const excludedHeadingRe = /\\b(?:activity|history|timeline|notes|log|events|tasks|check-?ins?|purchases|sales|referrals)\\b/i;

                const hiddenTags = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
                const isVisible = (el) => {
                    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
                    if (hiddenTags.has(el.tagName)) return false;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) return false;
                    let cur = el;
                    while (cur && cur.nodeType === Node.ELEMENT_NODE) {
                        if (hiddenTags.has(cur.tagName)) return false;
                        const cs = window.getComputedStyle(cur);
                        if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0") {
                            return false;
                        }
                        if (cur === main) break;
                        cur = cur.parentElement;
                    }
                    return true;
                };

                const hasExcludedHeading = (el) => {
                    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
                    if (
                        el.matches("h1, h2, h3, h4, h5, h6")
                        && excludedHeadingRe.test(el.textContent || "")
                    ) {
                        return true;
                    }
                    const headings = Array.from(el.querySelectorAll("h1, h2, h3, h4, h5, h6"));
                    return headings.some((hd) => excludedHeadingRe.test(hd.textContent || ""));
                };

                const h1 = main.querySelector("h1");

                const isExcludedSection = (el) => {
                    const sec = el.closest("section, article");
                    if (sec && (!h1 || !sec.contains(h1))) {
                        const hd = sec.querySelector("h2, h3, h4, h5, h6");
                        if (hd && excludedHeadingRe.test(hd.textContent || "")) return true;
                    }
                    let cur = el.closest("div");
                    while (cur && cur !== main) {
                        if (h1 && cur.contains(h1)) break;
                        const headings = Array.from(cur.querySelectorAll("h2, h3, h4, h5, h6"));
                        if (headings.length > 0) {
                            const firstH = headings[0];
                            if (
                                excludedHeadingRe.test(firstH.textContent || "")
                                && (
                                    firstH.contains(el)
                                    || Boolean(
                                        firstH.compareDocumentPosition(el)
                                        & Node.DOCUMENT_POSITION_FOLLOWING
                                    )
                                )
                            ) {
                                return true;
                            }
                            break;
                        }
                        cur = cur.parentElement ? cur.parentElement.closest("div") : null;
                    }
                    return false;
                };

                const getVisibleText = (root, excludeH1) => {
                    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
                    const parts = [];
                    let node;
                    while ((node = walker.nextNode())) {
                        const parent = node.parentElement;
                        if (!parent || !isVisible(parent)) continue;
                        if (excludeH1 && parent.closest("h1 [data-sensitive='name']")) continue;
                        if (isExcludedSection(parent)) continue;
                        const t = (node.nodeValue || "").trim();
                        if (t) parts.push(t);
                    }
                    return parts.join(" ");
                };

                let hasRestoreBtn = false;
                let hasArchiveBtn = false;
                for (const btn of main.querySelectorAll("button, [role='button']")) {
                    if (!isVisible(btn)) continue;
                    const label = (btn.getAttribute("aria-label") || btn.textContent || "").trim();
                    if (restoreRe.test(label)) hasRestoreBtn = true;
                    if (archiveRe.test(label)) hasArchiveBtn = true;
                }

                let hasBannerOrBadge = false;
                const excerpts = [];

                for (const el of main.querySelectorAll(
                    "[role='alert'], [role='status'], [role='note'], [data-archived], [data-slot='badge'], header"
                )) {
                    if (!isVisible(el) || isExcludedSection(el)) continue;
                    const txt = getVisibleText(el, el.tagName === "HEADER");
                    if (txt) excerpts.push(txt.slice(0, 120));
                    if (archivedRe.test(txt)) hasBannerOrBadge = true;
                }

                if (h1 && isVisible(h1)) {
                    let hero = h1.parentElement;
                    while (hero && hero !== main && hero.parentElement && hero.parentElement !== main) {
                        if (hero.matches("section, article")) break;
                        const cand = hero.parentElement;
                        if (
                            cand.querySelector("[role='tablist'], section, article")
                            || hasExcludedHeading(cand)
                        ) {
                            break;
                        }
                        hero = cand;
                    }
                    const scopes = [];
                    if (hero && main.contains(hero)) {
                        scopes.push(hero);
                        let prev = hero.previousElementSibling;
                        while (prev && main.contains(prev)) {
                            if (
                                prev.matches("[role='tablist'], section, article")
                                || prev.querySelector("[role='tablist']")
                                || hasExcludedHeading(prev)
                            ) {
                                break;
                            }
                            if (isVisible(prev)) scopes.push(prev);
                            prev = prev.previousElementSibling;
                        }
                        let next = hero.nextElementSibling;
                        while (next && main.contains(next)) {
                            if (
                                next.matches("[role='tablist'], section, article")
                                || next.querySelector("[role='tablist']")
                                || hasExcludedHeading(next)
                            ) {
                                break;
                            }
                            if (isVisible(next)) scopes.push(next);
                            next = next.nextElementSibling;
                        }
                    }
                    for (const scope of scopes) {
                        const scopeText = getVisibleText(scope, true);
                        if (scopeText) excerpts.push(scopeText.slice(0, 160));
                        if (archivedRe.test(scopeText)) hasBannerOrBadge = true;
                    }
                }

                return {
                    hasBannerOrBadge,
                    hasRestoreBtn,
                    hasArchiveBtn,
                    excerpt: excerpts.join(" | ").slice(0, 300),
                };
            }""",
            {
                "archived": _ARCHIVED_BADGE_RE.pattern,
                "restore": _RESTORE_ACTION_RE.pattern,
                "archive": _ARCHIVE_ACTION_RE.pattern,
            },
        )
    )


def _wait_for_db_archived_state(
    sb_session: SupabaseSession,
    cid: str,
    *,
    archived: bool,
    deadline: float,
    page: Page,
) -> bool:
    """Poll Supabase until ``people.archived_at`` matches ``archived`` or deadline expires."""
    while time.monotonic() < deadline:
        rows = sb_session.select(
            "people",
            columns="archived_at",
            filters={"id": f"eq.{cid}"},
            raise_for_status=False,
        ).data
        if rows and (rows[0].get("archived_at") is not None) == archived:
            return True
        page.wait_for_timeout(150)
    return False


def _wait_for_profile_archived_state(
    driver: AppDriver,
    cid: str,
    *,
    archived: bool,
    timeout_ms: int = 8_000,
    sb_session: SupabaseSession | None = None,
) -> None:
    """Wait for Archive/Restore to settle on `/people/{cid}` (handling redirect-on-archive cleanly).

    Verifies Hero/Banner/Status/Restore-action state (never matching activity log text) and,
    in Supabase mode when ``sb_session`` is passed, waits for ``people.archived_at`` to commit
    before returning so subsequent full-page navigations never abort in-flight PATCH requests.
    """
    expected_path = f"/people/{cid}"
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    reopened = False
    last_state: dict[str, Any] = {}

    while time.monotonic() < deadline:
        current_path = urlsplit(driver.page.url).path.rstrip("/")
        if current_path != expected_path:
            if not reopened:
                # App redirected away (e.g. to /people on archive): wait for write to settle, then re-open
                if sb_session is not None:
                    assert _wait_for_db_archived_state(
                        sb_session,
                        cid,
                        archived=archived,
                        deadline=deadline,
                        page=driver.page,
                    ), (
                        f"Redirected after setting archived={archived} for {cid!r}, "
                        "but Supabase people.archived_at did not settle before timeout."
                    )
                else:
                    driver.wait_app_ready()
                    driver.page.wait_for_timeout(200)
                driver.open_person(cid)
                reopened = True
                continue
            driver.page.wait_for_timeout(150)
            continue

        last_state = _inspect_profile_archive_ui(driver.page)
        ui_settled = (
            (last_state["hasBannerOrBadge"] and not last_state["hasArchiveBtn"])
            if archived
            else (not last_state["hasBannerOrBadge"] and not last_state["hasRestoreBtn"])
        )
        if ui_settled:
            if sb_session is not None:
                if _wait_for_db_archived_state(
                    sb_session, cid, archived=archived, deadline=deadline, page=driver.page
                ):
                    return
                raise AssertionError(
                    f"Profile UI showed archived={archived} for {cid!r}, "
                    "but Supabase people.archived_at did not settle before timeout."
                )
            driver.page.wait_for_timeout(150)
            return
        driver.page.wait_for_timeout(150)

    raise AssertionError(
        f"Timed out waiting for profile {cid!r} archived={archived} state "
        f"(url={driver.page.url!r}, state={last_state!r})."
    )


def _read_growth_path_monthly_pv(page: Page) -> int:
    """Extract the monthly PV number displayed on a Team member's Growth Path card."""
    main = page.locator("main#main")
    gp_heading = main.get_by_role("heading", name=re.compile(r"growth\s+path", re.IGNORECASE))
    scope_text = ""
    if gp_heading.count() > 0 and gp_heading.first.is_visible():
        gp_sec = gp_heading.first.locator("xpath=ancestor::section[1]")
        if gp_sec.count() > 0:
            scope_text = gp_sec.first.inner_text()
        else:
            gp_art = gp_heading.first.locator("xpath=ancestor::article[1]")
            if gp_art.count() > 0:
                scope_text = gp_art.first.inner_text()
    if not scope_text:
        scope_text = main.inner_text()

    normalized = re.sub(r"\s+", " ", scope_text)
    # 1. Standalone "{pv} PV this month" (skipping denominator after "/")
    for match in re.finditer(r"(/\s*)?([\d,]+)\s*PV\s+this\s+month\b", normalized, re.IGNORECASE):
        if match.group(1) is None:
            return int(match.group(2).replace(",", ""))
    # 2. Numerator of "{actual} / {target} PV this month"
    match = re.search(r"([\d,]+)\s*/\s*[\d,]+\s*PV\s+this\s+month\b", normalized, re.IGNORECASE)
    if match:
        return int(match.group(1).replace(",", ""))
    # 3. Labelled "Your PV ..." / "Personal PV ..."
    match = re.search(
        r"\b(?:your|personal)\s+pv(?:\s+this\s+month)?[^\d]{0,30}([\d,]+)\b",
        normalized,
        re.IGNORECASE,
    )
    if match:
        return int(match.group(1).replace(",", ""))
    # 4. PV-required fallback (never matches non-PV counts like "Sales this month: 2 / 4")
    for match in re.finditer(r"(/\s*)?([\d,]+)\s*(?:/\s*[\d,]+\s*)?PV\b", normalized, re.IGNORECASE):
        if match.group(1) is None:
            return int(match.group(2).replace(",", ""))

    raise AssertionError(
        f"Expected monthly PV figure on Growth Path card. Scope excerpt: {normalized[:500]!r}"
    )


def _wait_for_text_state(
    container: Locator,
    text: str,
    *,
    present: bool,
    timeout_ms: int = 8_000,
) -> None:
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        body = container.inner_text()
        if (text in body) == present:
            return
        container.page.wait_for_timeout(150)
    actual = container.inner_text()[:400]
    expectation = "appear" if present else "disappear"
    raise AssertionError(
        f"Timed out waiting for {text!r} to {expectation}. Excerpt: {actual!r}"
    )


# ===========================================================================
# FEATURE F1 — Unified public.people Schema, Contact Archive (A5) &
#              list_entries Retirement (6 Tier 1 + 6 Tier 2, supabase mode)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t1_create_unified_contact_with_tier_rating_how_known_and_symmetric_owner(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Unified Tier-2 contacts store A/B/C tier, heat rating, how_known, and symmetric owner/sponsor."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    created: list[tuple[SupabaseSession, str]] = []

    cid_a = f"{unique_tag}-f1a"
    cid_b = f"{unique_tag}-f1b"
    cid_c = f"{unique_tag}-f1c"

    try:
        # 1. Explicit owner_id == sponsor_id with tier A, rating hot, how_known
        resp_a = apprentice.insert(
            "people",
            _contact_payload(
                cid_a,
                name=f"Tier A Contact {unique_tag}",
                biz_class="contact",
                owner_id="4",
                sponsor_id="4",
                list_tier="A",
                rating="hot",
                how_known="Met at coffee shop",
                email=f"{unique_tag}-a@example.com",
            ),
        )
        created.append((apprentice, cid_a))
        row_a = resp_a.data[0]
        assert row_a["id"] == cid_a
        assert row_a["biz_class"] == "contact"
        assert row_a["owner_id"] == "4"
        assert row_a["sponsor_id"] == "4"
        assert row_a["list_tier"] == "A"
        assert row_a["rating"] == "hot"
        assert row_a["how_known"] == "Met at coffee shop"
        assert row_a["added_by"] == "4"
        assert row_a["archived_at"] is None
        assert row_a["archived_by"] is None

        # 2. owner_id only -> people_guard mirrors sponsor_id and stamps added_by
        resp_b = apprentice.insert(
            "people",
            _contact_payload(
                cid_b,
                name=f"Tier B Contact {unique_tag}",
                biz_class="contact",
                owner_id="4",
                list_tier="B",
                rating="warm",
                how_known="Neighborhood walk",
            ),
        )
        created.append((apprentice, cid_b))
        row_b = resp_b.data[0]
        assert row_b["owner_id"] == "4"
        assert row_b["sponsor_id"] == "4"
        assert row_b["added_by"] == "4"
        assert row_b["list_tier"] == "B"
        assert row_b["rating"] == "warm"

        # 3. Upline inserts with sponsor_id only -> owner_id mirrors and added_by records upline actor
        resp_c = ibo.insert(
            "people",
            _contact_payload(
                cid_c,
                name=f"Tier C Contact {unique_tag}",
                biz_class="contact",
                sponsor_id="4",
                list_tier="C",
                rating="cold",
                how_known="Referral from gym",
            ),
        )
        created.append((ibo, cid_c))
        row_c = resp_c.data[0]
        assert row_c["owner_id"] == "4"
        assert row_c["sponsor_id"] == "4"
        assert row_c["added_by"] == "2"
        assert row_c["list_tier"] == "C"
        assert row_c["rating"] == "cold"

        # 4. Clearing optional unified columns back to NULL succeeds and persists
        apprentice.update(
            "people",
            {"list_tier": None, "rating": None, "how_known": None},
            filters={"id": f"eq.{cid_a}"},
        )
        fresh = apprentice.select(
            "people",
            columns="id,list_tier,rating,how_known",
            filters={"id": f"eq.{cid_a}"},
        ).data[0]
        assert fresh["list_tier"] is None
        assert fresh["rating"] is None
        assert fresh["how_known"] is None
    finally:
        _delete_rows_lifo(created, "people")


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t1_tier1_team_members_retain_null_owner_and_remain_intact(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Tier-1 Team (apprentice/ibo) keeps owner_id=NULL alongside Tier-2 Contacts with symmetric owner."""
    leader = supabase_client.as_persona("leader")

    team_keys = ("leader", "ibo", "apprentice", "deputy", "new_apprentice", "admin")
    team_ids = [PERSONAS[k].person_id for k in team_keys]
    team_resp = leader.select(
        "people",
        columns="id,biz_class,owner_id,sponsor_id,archived_at,archived_by",
        filters={"id": f"in.({','.join(team_ids)})"},
    )
    by_id = {row["id"]: row for row in team_resp.data}
    assert set(by_id.keys()) == set(team_ids)

    for key in team_keys:
        persona = PERSONAS[key]
        row = by_id[persona.person_id]
        assert row["biz_class"] in ("apprentice", "ibo")
        assert row["biz_class"] == persona.biz_class
        assert row["owner_id"] is None
        assert row["sponsor_id"] == persona.sponsor_id
        assert row["archived_at"] is None
        assert row["archived_by"] is None

    contact_ids = ("c1", "le-1-1", "574", "20")
    contacts_resp = leader.select(
        "people",
        columns="id,biz_class,owner_id,sponsor_id,archived_at",
        filters={"id": f"in.({','.join(contact_ids)})"},
    )
    c_by_id = {row["id"]: row for row in contacts_resp.data}
    assert set(c_by_id.keys()) == set(contact_ids)
    for cid in contact_ids:
        row = c_by_id[cid]
        assert row["biz_class"] in ("contact", "prospect", "customer")
        assert row["owner_id"] is not None
        assert row["owner_id"] == row["sponsor_id"]
        assert row["archived_at"] is None


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t1_single_people_row_coexists_on_both_pipelines_with_cards_tasks_notes(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """One unified people row holds both Recruiting and Customer cards, tasks, and notes without duplication."""
    apprentice = supabase_client.as_persona("apprentice")
    cid = f"{unique_tag}-dual"
    name = f"Dual Board Human {unique_tag}"
    rec_moves: list[tuple[SupabaseSession, str]] = []
    cust_moves: list[tuple[SupabaseSession, str]] = []
    task_rows: list[tuple[SupabaseSession, str]] = []
    note_rows: list[tuple[SupabaseSession, str]] = []
    people_rows: list[tuple[SupabaseSession, str]] = []

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=name,
                biz_class="contact",
                owner_id="4",
                list_tier="A",
                rating="hot",
                how_known="Coworker",
            ),
        )
        people_rows.append((apprentice, cid))

        rm01 = f"{unique_tag}-rm01"
        r_resp = apprentice.move_pipeline_card(cid, "first_meeting", move_id=rm01)
        rec_moves.append((apprentice, rm01))
        assert r_resp.data["card"]["person_id"] == cid
        assert r_resp.data["card"]["column_id"] == "first_meeting"

        cm01 = f"{unique_tag}-cm01"
        cm02 = f"{unique_tag}-cm02"
        apprentice.move_customer_card(cid, "first_sale", move_id=cm01)
        cust_moves.append((apprentice, cm01))
        c_resp = apprentice.move_customer_card(cid, "on_ditto", move_id=cm02)
        cust_moves.append((apprentice, cm02))
        assert c_resp.data["card"]["entry_id"] == cid
        assert c_resp.data["card"]["column_id"] == "on_ditto"

        tr_id = f"{unique_tag}-tr"
        tc_id = f"{unique_tag}-tc"
        nr_id = f"{unique_tag}-nr"
        nc_id = f"{unique_tag}-nc"

        apprentice.insert(
            "card_tasks",
            {
                "id": tr_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": cid,
                "title": f"Recruiting task {unique_tag}",
                "assignee_id": "4",
            },
        )
        task_rows.append((apprentice, tr_id))
        apprentice.insert(
            "card_tasks",
            {
                "id": tc_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": cid,
                "title": f"Customer task {unique_tag}",
                "assignee_id": "4",
            },
        )
        task_rows.append((apprentice, tc_id))
        apprentice.insert(
            "card_notes",
            {
                "id": nr_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": cid,
                "body": f"Recruiting note {unique_tag}",
            },
        )
        note_rows.append((apprentice, nr_id))
        apprentice.insert(
            "card_notes",
            {
                "id": nc_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": cid,
                "body": f"Customer note {unique_tag}",
            },
        )
        note_rows.append((apprentice, nc_id))

        # Exactly one people row exists for this human, with ditto_since stamped
        matches = apprentice.select(
            "people",
            columns="id,name,ditto_since",
            filters={"name": f"eq.{name}"},
        ).data
        assert len(matches) == 1
        assert matches[0]["id"] == cid
        assert matches[0]["ditto_since"] is not None

        # Both boards' cards, tasks, and notes coexist cleanly
        rec_cards = apprentice.select("pipeline_cards", filters={"person_id": f"eq.{cid}"}).data
        cust_cards = apprentice.select("customer_cards", filters={"entry_id": f"eq.{cid}"}).data
        assert len(rec_cards) == 1 and rec_cards[0]["column_id"] == "first_meeting"
        assert len(cust_cards) == 1 and cust_cards[0]["column_id"] == "on_ditto"

        rec_tasks = apprentice.select("card_tasks", filters={"person_id": f"eq.{cid}"}).data
        cust_tasks = apprentice.select("card_tasks", filters={"entry_id": f"eq.{cid}"}).data
        rec_notes = apprentice.select("card_notes", filters={"person_id": f"eq.{cid}"}).data
        cust_notes = apprentice.select("card_notes", filters={"entry_id": f"eq.{cid}"}).data
        assert {t["id"] for t in rec_tasks} == {tr_id}
        assert {t["id"] for t in cust_tasks} == {tc_id}
        assert {n["id"] for n in rec_notes} == {nr_id}
        assert {n["id"] for n in cust_notes} == {nc_id}
    finally:
        _delete_rows_lifo(note_rows, "card_notes")
        _delete_rows_lifo(task_rows, "card_tasks")
        _delete_rows_lifo(cust_moves, "customer_moves")
        _delete_rows_lifo(rec_moves, "pipeline_moves")
        _delete_rows_lifo(people_rows, "people")


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t1_contact_archive_and_restore_lifecycle_a5(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Reversible Contact Archive (A5) sets archived_at/archived_by, preserves actor on edits, and restores cleanly."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    cid = f"{unique_tag}-arch"
    created: list[tuple[SupabaseSession, str]] = []

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Archive Lifecycle {unique_tag}",
                biz_class="contact",
                owner_id="4",
                list_tier="B",
                rating="warm",
            ),
        )
        created.append((apprentice, cid))

        # Owner archives contact
        arch_resp = apprentice.archive_contact(cid)
        arch_row = arch_resp.data[0]
        assert arch_row["archived_at"] is not None
        assert arch_row["archived_by"] == "4"

        # Upline edits notes while archived -> archived_at & original archived_by preserved
        edit_resp = ibo.update(
            "people",
            {"notes": f"Still archived {unique_tag}"},
            filters={"id": f"eq.{cid}"},
        )
        edited_row = edit_resp.data[0]
        assert edited_row["archived_at"] is not None
        assert edited_row["archived_by"] == "4"

        # Owner restores contact -> both archived_at and archived_by clear to None
        rest_resp = apprentice.restore_contact(cid)
        rest_row = rest_resp.data[0]
        assert rest_row["archived_at"] is None
        assert rest_row["archived_by"] is None

        # Upline archives contact -> archived_by stamps upline actor "2"
        upline_arch = ibo.archive_contact(cid).data[0]
        assert upline_arch["archived_at"] is not None
        assert upline_arch["archived_by"] == "2"

        # Clearing archived_at alone via PATCH auto-clears archived_by via people_guard()
        auto_clear = ibo.update(
            "people",
            {"archived_at": None},
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert auto_clear["archived_at"] is None
        assert auto_clear["archived_by"] is None
    finally:
        _delete_rows_lifo(created, "people")


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t1_undo_registered_promotion_returns_person_to_tier2_contacts(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Promoting a Contact to Registered makes them Tier-1 Team; undoing the move returns them to Tier-2 Contacts."""
    apprentice = supabase_client.as_persona("apprentice")
    leader = supabase_client.as_persona("leader")
    cid = f"{unique_tag}-promo"
    mreg = f"{unique_tag}-rm01"
    rec_moves: list[tuple[SupabaseSession, str]] = []
    created: list[tuple[SupabaseSession, str]] = []

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Promote Undo {unique_tag}",
                biz_class="contact",
                owner_id="4",
                list_tier="A",
                rating="hot",
            ),
        )
        created.append((leader, cid))

        apprentice.move_pipeline_card(cid, "registered", move_id=mreg)
        rec_moves.append((apprentice, mreg))

        promoted = apprentice.select(
            "people",
            columns="id,biz_class,owner_id,sponsor_id,pipeline_stage,business_start_date",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert promoted["biz_class"] == "apprentice"
        assert promoted["owner_id"] is None
        assert promoted["sponsor_id"] == "4"
        assert promoted["pipeline_stage"] == "apprentice"
        assert promoted["business_start_date"] is not None

        # Undo latest move within 1 hour -> returns person to Tier-2 Contacts with owner restored
        apprentice.delete("pipeline_moves", filters={"id": f"eq.{mreg}"})
        rec_moves.clear()

        reverted = apprentice.select(
            "people",
            columns="id,biz_class,owner_id,sponsor_id,business_start_date",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert reverted["biz_class"] == "contact"
        assert reverted["owner_id"] == "4"
        assert reverted["sponsor_id"] == "4"
        assert reverted["business_start_date"] is None

        cards_after = apprentice.select("pipeline_cards", filters={"person_id": f"eq.{cid}"}).data
        assert cards_after == []
    finally:
        _delete_rows_lifo(rec_moves, "pipeline_moves")
        _delete_rows_lifo(created, "people")


@pytest.mark.tier1
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t1_direct_team_departure_and_promoting_archived_contact_clears_archive(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Leaving the team returns a row to Contacts with symmetric owner, and promoting an archived contact clears archive."""
    leader = supabase_client.as_persona("leader")
    apprentice = supabase_client.as_persona("apprentice")
    tid = f"{unique_tag}-tmdep"
    aid = f"{unique_tag}-archpro"
    mreg = f"{unique_tag}-rm01"
    rec_moves: list[tuple[SupabaseSession, str]] = []
    people_rows: list[tuple[SupabaseSession, str]] = []

    try:
        # (a) Direct team departure: apprentice -> contact restores owner_id=sponsor_id & clears pipeline_stage
        leader.insert(
            "people",
            _contact_payload(
                tid,
                name=f"Leaving Team {unique_tag}",
                biz_class="apprentice",
                sponsor_id="1",
            ),
        )
        people_rows.append((leader, tid))

        departed = leader.update(
            "people",
            {"biz_class": "contact"},
            filters={"id": f"eq.{tid}"},
        ).data[0]
        assert departed["biz_class"] == "contact"
        assert departed["owner_id"] == "1"
        assert departed["sponsor_id"] == "1"
        assert departed["pipeline_stage"] is None

        # (b) Promoting an archived contact to Registered clears archived_at / archived_by & owner_id
        apprentice.insert(
            "people",
            _contact_payload(
                aid,
                name=f"Archived Promote {unique_tag}",
                biz_class="contact",
                owner_id="4",
            ),
        )
        people_rows.append((leader, aid))
        apprentice.archive_contact(aid)

        apprentice.move_pipeline_card(aid, "registered", move_id=mreg)
        rec_moves.append((apprentice, mreg))

        promoted = apprentice.select(
            "people",
            columns="id,biz_class,owner_id,sponsor_id,archived_at,archived_by",
            filters={"id": f"eq.{aid}"},
        ).data[0]
        assert promoted["biz_class"] == "apprentice"
        assert promoted["owner_id"] is None
        assert promoted["sponsor_id"] == "4"
        assert promoted["archived_at"] is None
        assert promoted["archived_by"] is None
    finally:
        _delete_rows_lifo(rec_moves, "pipeline_moves")
        _delete_rows_lifo(people_rows, "people")


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t2_invalid_list_tier_rating_biz_class_and_blank_name_rejected_23514(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """DB check constraints and people_guard reject invalid list_tier, rating, biz_class, and blank names with 23514."""
    apprentice = supabase_client.as_persona("apprentice")
    cid = f"{unique_tag}-badvals"
    created: list[tuple[SupabaseSession, str]] = []

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Constraint Guard {unique_tag}",
                biz_class="contact",
                owner_id="4",
                list_tier="A",
                rating="warm",
            ),
        )
        created.append((apprentice, cid))

        bad_patches: tuple[dict[str, Any], ...] = (
            {"list_tier": "D"},
            {"list_tier": "a"},
            {"rating": "lukewarm"},
            {"rating": "HOT"},
            {"biz_class": "lead"},
            {"name": "   "},
        )
        for patch in bad_patches:
            resp = apprentice.update(
                "people",
                patch,
                filters={"id": f"eq.{cid}"},
                raise_for_status=False,
            )
            assert not resp.ok, f"Expected patch {patch!r} to be rejected, got {resp}"
            assert resp.status == 400
            assert resp.error_code == "23514", f"Patch {patch!r} returned {resp.error_code!r}"

        # Original valid values remain completely intact
        fresh = apprentice.select(
            "people",
            columns="id,name,biz_class,list_tier,rating",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert fresh["name"] == f"Constraint Guard {unique_tag}"
        assert fresh["biz_class"] == "contact"
        assert fresh["list_tier"] == "A"
        assert fresh["rating"] == "warm"
    finally:
        _delete_rows_lifo(created, "people")


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t2_archiving_tier1_team_self_and_invalid_archive_pair_rejected(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Archiving Tier-1 apprentice/ibo, archiving self, and mismatched archived_at/archived_by pairs are rejected."""
    leader = supabase_client.as_persona("leader")
    apprentice = supabase_client.as_persona("apprentice")

    # Archiving seeded Tier-1 apprentice ("4") and ibo ("2") fails people_archived_contact_only (23514)
    for team_id in ("4", "2"):
        resp = leader.archive_contact(team_id, raise_for_status=False)
        assert not resp.ok
        assert resp.status == 400
        assert resp.error_code == "23514"

    # Inserting an already-archived Tier-1 apprentice fails 23514
    ins_team_arch = leader.insert(
        "people",
        _contact_payload(
            f"{unique_tag}-badteam",
            name=f"Archived Apprentice {unique_tag}",
            biz_class="apprentice",
            sponsor_id="1",
            extra={
                "archived_at": "2026-01-01T00:00:00Z",
                "archived_by": "1",
            },
        ),
        raise_for_status=False,
    )
    assert not ins_team_arch.ok
    assert ins_team_arch.status == 400
    assert ins_team_arch.error_code == "23514"

    # Self-archiving ("1" archiving "1") is refused by people_guard (42501)
    self_arch = leader.archive_contact("1", raise_for_status=False)
    assert not self_arch.ok
    assert self_arch.status == 403
    assert self_arch.error_code == "42501"

    # Invalid archive pair (archived_at=None, archived_by="4") fails people_archived_pair (23514)
    bad_pair = apprentice.insert(
        "people",
        _contact_payload(
            f"{unique_tag}-badpair",
            name=f"Bad Archive Pair {unique_tag}",
            biz_class="contact",
            owner_id="4",
            extra={"archived_at": None, "archived_by": "4"},
        ),
        raise_for_status=False,
    )
    assert not bad_pair.ok
    assert bad_pair.status == 400
    assert bad_pair.error_code == "23514"

    # Seeded Tier-1 rows remain untouched
    check_rows = leader.select(
        "people",
        columns="id,archived_at,archived_by",
        filters={"id": "in.(1,2,4)"},
    ).data
    assert len(check_rows) == 3
    for row in check_rows:
        assert row["archived_at"] is None
        assert row["archived_by"] is None


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t2_tier1_team_never_persists_owner_id_and_contact_requires_team_owner(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Tier-1 team rows never persist owner_id, and contacts strictly reject non-team owner_id/sponsor_id (23514)."""
    leader = supabase_client.as_persona("leader")
    tid = f"{unique_tag}-tnoown"
    created: list[tuple[SupabaseSession, str]] = []

    try:
        # Attempt inserting temp apprentice with owner_id="1": either rejected (23514) OR normalized to None
        ins_resp = leader.insert(
            "people",
            _contact_payload(
                tid,
                name=f"No Owner Apprentice {unique_tag}",
                biz_class="apprentice",
                sponsor_id="1",
                owner_id="1",
            ),
            raise_for_status=False,
        )
        if ins_resp.ok:
            created.append((leader, tid))
            assert ins_resp.data[0]["owner_id"] is None
            fresh_ins = leader.select(
                "people",
                columns="id,biz_class,owner_id",
                filters={"id": f"eq.{tid}"},
            ).data[0]
            assert fresh_ins["owner_id"] is None

            # Attempt updating temp apprentice with owner_id="1": rejected (23514) OR normalized to None
            upd_resp = leader.update(
                "people",
                {"owner_id": "1"},
                filters={"id": f"eq.{tid}"},
                raise_for_status=False,
            )
            if upd_resp.ok:
                assert upd_resp.data[0]["owner_id"] is None
                fresh_upd = leader.select(
                    "people",
                    columns="id,owner_id",
                    filters={"id": f"eq.{tid}"},
                ).data[0]
                assert fresh_upd["owner_id"] is None
            else:
                assert upd_resp.status == 400
                assert upd_resp.error_code == "23514"
        else:
            assert ins_resp.status == 400
            assert ins_resp.error_code == "23514"

        # Assigning a non-team owner_id (contact "le-1-1" or candidate prospect "20") strictly raises 23514
        for non_team_owner in ("le-1-1", "20"):
            bad_contact = leader.insert(
                "people",
                _contact_payload(
                    f"{unique_tag}-badown-{non_team_owner}",
                    name=f"Invalid Owner {unique_tag}",
                    biz_class="contact",
                    owner_id=non_team_owner,
                    sponsor_id=non_team_owner,
                ),
                raise_for_status=False,
            )
            assert not bad_contact.ok, f"Expected non-team owner {non_team_owner!r} to fail"
            assert bad_contact.status == 400
            assert bad_contact.error_code == "23514"
    finally:
        _delete_rows_lifo(created, "people")


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t2_retired_list_entries_table_and_referred_by_entry_column_absent(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Retired public.list_entries table and people.referred_by_entry column are absent from PostgREST."""
    leader = supabase_client.as_persona("leader")

    sel_table = leader.select("list_entries", columns="id", limit=1, raise_for_status=False)
    assert not sel_table.ok
    assert sel_table.error_code in {"PGRST205", "42P01"}

    ins_table = leader.insert(
        "list_entries",
        {"id": f"{unique_tag}-le", "workspace_id": WORKSPACE_ID, "name": "Legacy Row"},
        raise_for_status=False,
    )
    assert not ins_table.ok
    assert ins_table.error_code in {"PGRST205", "42P01"}

    sel_col = leader.select(
        "people",
        columns="id,referred_by_entry",
        limit=1,
        raise_for_status=False,
    )
    assert not sel_col.ok
    assert sel_col.error_code in {"42703", "PGRST204"}

    ins_col = leader.insert(
        "people",
        _contact_payload(
            f"{unique_tag}-rbe",
            name=f"Legacy Ref {unique_tag}",
            biz_class="contact",
            owner_id="1",
            extra={"referred_by_entry": "le-1-1"},
        ),
        raise_for_status=False,
    )
    assert not ins_col.ok
    assert ins_col.error_code in {"42703", "PGRST204"}


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t2_self_referral_and_invisible_crossline_referrer_rejected(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Self-referral raises 23514 on UPDATE and invisible crossline/upline referrers raise 42501."""
    # Use ibo ("2") who has strict crossline isolation (never leader/deputy who see the entire tree).
    ibo = supabase_client.as_persona("ibo")
    cid = f"{unique_tag}-ref"
    created: list[tuple[SupabaseSession, str]] = []

    try:
        ibo.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Referral Test {unique_tag}",
                biz_class="contact",
                owner_id="2",
            ),
        )
        created.append((ibo, cid))

        # Self-referral on UPDATE triggers people_referred_by_not_self (23514)
        self_ref = ibo.update(
            "people",
            {"referred_by": cid},
            filters={"id": f"eq.{cid}"},
            raise_for_status=False,
        )
        assert not self_ref.ok
        assert self_ref.status == 400
        assert self_ref.error_code == "23514"

        # Invisible crossline contact ("c7") on INSERT triggers referral_guard (42501)
        cross_ins = ibo.insert(
            "people",
            _contact_payload(
                f"{unique_tag}-refbad",
                name=f"Bad Crossline Ref {unique_tag}",
                biz_class="contact",
                owner_id="2",
                extra={"referred_by": "c7"},
            ),
            raise_for_status=False,
        )
        assert not cross_ins.ok
        assert cross_ins.status == 403
        assert cross_ins.error_code == "42501"

        # Invisible crossline team ("3") and invisible upline ("1") on UPDATE trigger referral_guard (42501)
        for hidden_ref in ("3", "1"):
            cross_upd = ibo.update(
                "people",
                {"referred_by": hidden_ref},
                filters={"id": f"eq.{cid}"},
                raise_for_status=False,
            )
            assert not cross_upd.ok, f"Expected invisible referrer {hidden_ref!r} to be refused"
            assert cross_upd.status == 403
            assert cross_upd.error_code == "42501"

        # Positive control: visible contact ("c5" owned by Anita "2") succeeds
        ok_ref = ibo.update(
            "people",
            {"referred_by": "c5"},
            filters={"id": f"eq.{cid}"},
        )
        assert ok_ref.data[0]["referred_by"] == "c5"
    finally:
        _delete_rows_lifo(created, "people")


@pytest.mark.tier2
@pytest.mark.feature("F1")
@pytest.mark.mode("supabase")
def test_f1_t2_candidate_cannot_insert_people_archive_self_or_promote_self(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Candidate ("20") is refused from inserting people, archiving self, or self-promoting."""
    candidate = supabase_client.as_persona("candidate")

    ins_resp = candidate.insert(
        "people",
        _contact_payload(
            f"{unique_tag}-candadd",
            name=f"Blocked Add {unique_tag}",
            biz_class="contact",
            owner_id="20",
        ),
        raise_for_status=False,
    )
    assert not ins_resp.ok
    assert ins_resp.status == 403
    assert ins_resp.error_code == "42501"

    arch_resp = candidate.archive_contact("20", raise_for_status=False)
    assert not arch_resp.ok
    assert arch_resp.status == 403
    assert arch_resp.error_code == "42501"

    promo_resp = candidate.update(
        "people",
        {"biz_class": "apprentice"},
        filters={"id": "eq.20"},
        raise_for_status=False,
    )
    assert not promo_resp.ok
    assert promo_resp.status == 403
    assert promo_resp.error_code == "42501"

    self_row = candidate.select(
        "people",
        columns="id,biz_class,archived_at",
        filters={"id": "eq.20"},
    ).data[0]
    assert self_row["biz_class"] == "prospect"
    assert self_row["archived_at"] is None


# ===========================================================================
# FEATURE F2 — Milestone 1 DB Fixes, Goals, Recursive Visibility, Revisit &
#              Archive Sales Preservation (5 Tier 1 + 5 Tier 2, supabase mode)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t1_pipeline_team_settings_personal_and_team_goals_persist_and_visible(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """pipeline_team_settings stores team and personal goals cleanly and shares read visibility along the chain."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    new_apprentice = supabase_client.as_persona("new_apprentice")

    original = _snapshot_team_settings(apprentice, "4")
    try:
        updated = apprentice.update(
            "pipeline_team_settings",
            {
                "mg1_goal": 24,
                "customer_meeting_goal": 14,
                "personal_mg1_goal": 8,
                "personal_customer_meeting_goal": 5,
            },
            filters={"person_id": "eq.4"},
        ).data[0]
        assert updated["mg1_goal"] == 24
        assert updated["customer_meeting_goal"] == 14
        assert updated["personal_mg1_goal"] == 8
        assert updated["personal_customer_meeting_goal"] == 5

        for viewer in (apprentice, ibo, leader, new_apprentice):
            row = viewer.select(
                "pipeline_team_settings",
                columns="person_id," + ",".join(_GOAL_COLUMNS),
                filters={"person_id": "eq.4"},
            ).data[0]
            assert row["mg1_goal"] == 24
            assert row["customer_meeting_goal"] == 14
            assert row["personal_mg1_goal"] == 8
            assert row["personal_customer_meeting_goal"] == 5

        # Clearing personal goals back to NULL succeeds while keeping team goals intact
        cleared = apprentice.update(
            "pipeline_team_settings",
            {"personal_mg1_goal": None, "personal_customer_meeting_goal": None},
            filters={"person_id": "eq.4"},
        ).data[0]
        assert cleared["personal_mg1_goal"] is None
        assert cleared["personal_customer_meeting_goal"] is None
        assert cleared["mg1_goal"] == 24
        assert cleared["customer_meeting_goal"] == 14
    finally:
        _restore_team_settings(apprentice, "4", original)


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t1_recursive_visible_person_ids_keeps_downline_and_prospect_sponsored_contacts_visible(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """visible_person_ids() walks multi-hop downlines AND contacts sponsored by a demoted prospect."""
    leader = supabase_client.as_persona("leader")
    ibo = supabase_client.as_persona("ibo")
    apprentice = supabase_client.as_persona("apprentice")
    deputy = supabase_client.as_persona("deputy")
    new_apprentice = supabase_client.as_persona("new_apprentice")
    candidate = supabase_client.as_persona("candidate")

    # Part 1: Multi-hop downline visibility on seeded contacts under new_apprentice ("700")
    for upline in (leader, ibo, apprentice):
        vis = set(upline.rpc("visible_person_ids", {}).data or [])
        assert "c11" in vis
        assert "le-700-1" in vis
        found = {
            row["id"]
            for row in upline.select(
                "people",
                columns="id",
                filters={"id": "in.(c11,le-700-1)"},
            ).data
        }
        assert found == {"c11", "le-700-1"}

    # Part 2: True 2-hop recursive prospect-sponsored contact constructed via standard leader JWT
    mid_id = f"{unique_tag}-mid"
    leaf_id = f"{unique_tag}-leaf"
    leaf_created = False
    mid_created = False

    try:
        leader.insert(
            "people",
            _contact_payload(
                mid_id,
                name=f"Mid Demote {unique_tag}",
                biz_class="apprentice",
                sponsor_id="4",
            ),
        )
        mid_created = True

        leader.insert(
            "people",
            _contact_payload(
                leaf_id,
                name=f"Leaf Prospect Contact {unique_tag}",
                biz_class="contact",
                owner_id=mid_id,
                sponsor_id=mid_id,
            ),
        )
        leaf_created = True

        # Demote mid_id to Tier-2 prospect under "4", leaving leaf_id owned by prospect mid_id
        demoted = leader.update(
            "people",
            {"biz_class": "prospect", "owner_id": "4", "sponsor_id": "4"},
            filters={"id": f"eq.{mid_id}"},
        ).data[0]
        assert demoted["biz_class"] == "prospect"
        assert demoted["owner_id"] == "4"

        for upline in (leader, ibo, apprentice, deputy):
            vis = set(upline.rpc("visible_person_ids", {}).data or [])
            assert leaf_id in vis, f"{upline.persona.key} missing recursive prospect contact {leaf_id}"
            rows = upline.select("people", columns="id,owner_id", filters={"id": f"eq.{leaf_id}"}).data
            assert len(rows) == 1
            assert rows[0]["owner_id"] == mid_id

        team_owner = leader.rpc("contact_team_owner", {"p_person_id": leaf_id}).data
        assert team_owner == "4"

        for outsider in (new_apprentice, candidate):
            vis = set(outsider.rpc("visible_person_ids", {}).data or [])
            assert leaf_id not in vis
            rows = outsider.select("people", columns="id", filters={"id": f"eq.{leaf_id}"}).data
            assert rows == []
    finally:
        # CRITICAL CLEANUP ORDER: delete leaf_id FIRST, then mid_id SECOND to avoid orphaning leaf_id.
        if leaf_created:
            leader.delete("people", filters={"id": f"eq.{leaf_id}"}, raise_for_status=False)
        if mid_created:
            leader.delete("people", filters={"id": f"eq.{mid_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t1_move_cards_preserve_revisit_on_not_now_referral_source_and_not_interested(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """move_pipeline_card and move_customer_card persist revisit_at and trimmed revisit_note on all 3 revisit outcomes."""
    apprentice = supabase_client.as_persona("apprentice")
    cid = f"{unique_tag}-rev3"
    rec_moves: list[tuple[SupabaseSession, str]] = []
    cust_moves: list[tuple[SupabaseSession, str]] = []
    created: list[tuple[SupabaseSession, str]] = []

    d30 = _iso_days_from_today(30)
    d60 = _iso_days_from_today(60)
    d180 = _iso_days_from_today(180)

    outcomes: tuple[tuple[str, str, str, str], ...] = (
        ("not_now", d30, "  Check after Q2  ", "Check after Q2"),
        ("referral_source", d60, "Ask for referrals", "Ask for referrals"),
        ("not_interested", d180, "Revisit next season", "Revisit next season"),
    )

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Revisit Three Outcomes {unique_tag}",
                biz_class="contact",
                owner_id="4",
            ),
        )
        created.append((apprentice, cid))

        for idx, (col, rev_date, raw_note, expected_note) in enumerate(outcomes, start=1):
            rm_id = f"{unique_tag}-rm0{idx}"
            r_resp = apprentice.move_pipeline_card(
                cid,
                col,
                revisit_at=rev_date,
                revisit_note=raw_note,
                move_id=rm_id,
            )
            rec_moves.append((apprentice, rm_id))
            assert r_resp.data["card"]["column_id"] == col
            assert r_resp.data["card"]["revisit_at"] == rev_date
            assert r_resp.data["card"]["revisit_note"] == expected_note

            r_row = apprentice.select(
                "pipeline_cards",
                columns="person_id,column_id,revisit_at,revisit_note",
                filters={"person_id": f"eq.{cid}"},
            ).data[0]
            assert r_row["column_id"] == col
            assert r_row["revisit_at"] == rev_date
            assert r_row["revisit_note"] == expected_note

            cm_id = f"{unique_tag}-cm0{idx}"
            c_resp = apprentice.move_customer_card(
                cid,
                col,
                revisit_at=rev_date,
                revisit_note=raw_note,
                move_id=cm_id,
            )
            cust_moves.append((apprentice, cm_id))
            assert c_resp.data["card"]["column_id"] == col
            assert c_resp.data["card"]["revisit_at"] == rev_date
            assert c_resp.data["card"]["revisit_note"] == expected_note

            c_row = apprentice.select(
                "customer_cards",
                columns="entry_id,column_id,revisit_at,revisit_note",
                filters={"entry_id": f"eq.{cid}"},
            ).data[0]
            assert c_row["column_id"] == col
            assert c_row["revisit_at"] == rev_date
            assert c_row["revisit_note"] == expected_note
    finally:
        _delete_rows_lifo(cust_moves, "customer_moves")
        _delete_rows_lifo(rec_moves, "pipeline_moves")
        _delete_rows_lifo(created, "people")


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t1_same_column_revisit_updates_and_undo_restoration_both_boards(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Same-column revisit updates succeed when date or note changes, reject no-ops (22023), and undo restores prior revisit."""
    apprentice = supabase_client.as_persona("apprentice")
    cid = f"{unique_tag}-samecol"
    rec_moves: list[tuple[SupabaseSession, str]] = []
    cust_moves: list[tuple[SupabaseSession, str]] = []
    created: list[tuple[SupabaseSession, str]] = []

    d60 = _iso_days_from_today(60)
    d90 = _iso_days_from_today(90)

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Same Column Revisit {unique_tag}",
                biz_class="contact",
                owner_id="4",
            ),
        )
        created.append((apprentice, cid))

        # --- Recruiting board on not_interested ---
        rm01 = f"{unique_tag}-rm01"
        apprentice.move_pipeline_card(
            cid,
            "not_interested",
            revisit_at=d60,
            revisit_note="Initial note",
            move_id=rm01,
        )
        rec_moves.append((apprentice, rm01))

        # Change revisit_at only
        rm02 = f"{unique_tag}-rm02"
        r2 = apprentice.move_pipeline_card(
            cid,
            "not_interested",
            revisit_at=d90,
            revisit_note="Initial note",
            move_id=rm02,
        )
        rec_moves.append((apprentice, rm02))
        assert r2.data["card"]["revisit_at"] == d90
        assert r2.data["card"]["revisit_note"] == "Initial note"

        # Change revisit_note only (pass existing revisit_at explicitly)
        rm03 = f"{unique_tag}-rm03"
        r3 = apprentice.move_pipeline_card(
            cid,
            "not_interested",
            revisit_at=d90,
            revisit_note="Updated note",
            move_id=rm03,
        )
        rec_moves.append((apprentice, rm03))
        assert r3.data["card"]["revisit_at"] == d90
        assert r3.data["card"]["revisit_note"] == "Updated note"

        # Identical date + padded identical note -> rejected with 22023
        r_noop = apprentice.move_pipeline_card(
            cid,
            "not_interested",
            revisit_at=d90,
            revisit_note="  Updated note  ",
            raise_for_status=False,
        )
        assert not r_noop.ok
        assert r_noop.status == 400
        assert r_noop.error_code == "22023"

        # Move to active column clears revisit; undo restores prior revisit_at & revisit_note
        rm04 = f"{unique_tag}-rm04"
        r4 = apprentice.move_pipeline_card(
            cid,
            "first_meeting",
            revisit_at=d90,
            revisit_note="Should clear",
            move_id=rm04,
        )
        rec_moves.append((apprentice, rm04))
        assert r4.data["card"]["revisit_at"] is None
        assert r4.data["card"]["revisit_note"] is None

        apprentice.delete("pipeline_moves", filters={"id": f"eq.{rm04}"})
        rec_moves.pop()
        r_restored = apprentice.select(
            "pipeline_cards",
            columns="column_id,revisit_at,revisit_note",
            filters={"person_id": f"eq.{cid}"},
        ).data[0]
        assert r_restored["column_id"] == "not_interested"
        assert r_restored["revisit_at"] == d90
        assert r_restored["revisit_note"] == "Updated note"

        # --- Customer board on referral_source ---
        cm01 = f"{unique_tag}-cm01"
        apprentice.move_customer_card(
            cid,
            "referral_source",
            revisit_at=d60,
            revisit_note="Initial ref",
            move_id=cm01,
        )
        cust_moves.append((apprentice, cm01))

        cm02 = f"{unique_tag}-cm02"
        c2 = apprentice.move_customer_card(
            cid,
            "referral_source",
            revisit_at=d90,
            revisit_note="Initial ref",
            move_id=cm02,
        )
        cust_moves.append((apprentice, cm02))
        assert c2.data["card"]["revisit_at"] == d90

        cm03 = f"{unique_tag}-cm03"
        c3 = apprentice.move_customer_card(
            cid,
            "referral_source",
            revisit_at=d90,
            revisit_note="Updated ref",
            move_id=cm03,
        )
        cust_moves.append((apprentice, cm03))
        assert c3.data["card"]["revisit_note"] == "Updated ref"

        c_noop = apprentice.move_customer_card(
            cid,
            "referral_source",
            revisit_at=d90,
            revisit_note=" Updated ref ",
            raise_for_status=False,
        )
        assert not c_noop.ok
        assert c_noop.status == 400
        assert c_noop.error_code == "22023"

        cm04 = f"{unique_tag}-cm04"
        c4 = apprentice.move_customer_card(
            cid,
            "contact",
            revisit_at=d90,
            revisit_note="Should clear",
            move_id=cm04,
        )
        cust_moves.append((apprentice, cm04))
        assert c4.data["card"]["revisit_at"] is None
        assert c4.data["card"]["revisit_note"] is None

        apprentice.delete("customer_moves", filters={"id": f"eq.{cm04}"})
        cust_moves.pop()
        c_restored = apprentice.select(
            "customer_cards",
            columns="column_id,revisit_at,revisit_note",
            filters={"entry_id": f"eq.{cid}"},
        ).data[0]
        assert c_restored["column_id"] == "referral_source"
        assert c_restored["revisit_at"] == d90
        assert c_restored["revisit_note"] == "Updated ref"
    finally:
        _delete_rows_lifo(cust_moves, "customer_moves")
        _delete_rows_lifo(rec_moves, "pipeline_moves")
        _delete_rows_lifo(created, "people")


@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t1_archiving_contact_preserves_historical_sales_and_monthly_totals(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Archiving a contact leaves historical sales rows and downline_monthly_sales_totals() intact."""
    apprentice = supabase_client.as_persona("apprentice")
    leader = supabase_client.as_persona("leader")
    cid = f"{unique_tag}-archsales"
    sid = f"{unique_tag}-sale1"
    sale_rows: list[tuple[SupabaseSession, str]] = []
    people_rows: list[tuple[SupabaseSession, str]] = []

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Historical Sales Contact {unique_tag}",
                biz_class="customer",
                owner_id="4",
            ),
        )
        people_rows.append((apprentice, cid))

        sale_resp = apprentice.insert(
            "sales",
            {
                "id": sid,
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Wellness Starter Pack {unique_tag}",
                "date": "2025-03-15",
                "amount": 180.00,
                "pv": 60.00,
            },
        )
        sale_rows.append((apprentice, sid))
        # sales_attribute() auto-stamps owner person_id="4"
        assert sale_resp.data[0]["person_id"] == "4"

        before_total = _find_monthly_total(leader.downline_monthly_sales_totals(), "4", "2025-03")
        assert before_total is not None
        assert float(before_total["total_pv"]) >= 60.0
        assert float(before_total["total_amount"]) >= 180.0

        # Archive contact -> sales row and aggregate monthly total remain untouched
        arch_row = apprentice.archive_contact(cid).data[0]
        assert arch_row["archived_at"] is not None

        for viewer in (apprentice, leader):
            s_rows = viewer.select(
                "sales",
                columns="id,customer_id,person_id,amount,pv",
                filters={"id": f"eq.{sid}"},
            ).data
            assert len(s_rows) == 1
            assert s_rows[0]["person_id"] == "4"
            assert float(s_rows[0]["amount"]) == 180.0
            assert float(s_rows[0]["pv"]) == 60.0

        archived_total = _find_monthly_total(leader.downline_monthly_sales_totals(), "4", "2025-03")
        assert archived_total == before_total

        # Restore contact -> sales row and aggregate monthly total stay identical
        rest_row = apprentice.restore_contact(cid).data[0]
        assert rest_row["archived_at"] is None
        restored_total = _find_monthly_total(leader.downline_monthly_sales_totals(), "4", "2025-03")
        assert restored_total == before_total
    finally:
        _delete_rows_lifo(sale_rows, "sales")
        _delete_rows_lifo(people_rows, "people")


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t2_goal_boundary_rejection_valid_edges_and_owner_only_rls(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """All 4 goal columns reject 0/-1/10000 (23514), accept 1 and 9999, and enforce owner-only write RLS."""
    apprentice = supabase_client.as_persona("apprentice")
    leader = supabase_client.as_persona("leader")
    candidate = supabase_client.as_persona("candidate")

    original = _snapshot_team_settings(apprentice, "4")
    try:
        # Out-of-bounds values rejected on all 4 columns
        for col in _GOAL_COLUMNS:
            for invalid_val in (0, -1, 10_000):
                resp = apprentice.update(
                    "pipeline_team_settings",
                    {col: invalid_val},
                    filters={"person_id": "eq.4"},
                    raise_for_status=False,
                )
                assert not resp.ok, f"Expected {col}={invalid_val} to be rejected"
                assert resp.status == 400
                assert resp.error_code == "23514"

        # Valid lower boundary (1)
        min_resp = apprentice.update(
            "pipeline_team_settings",
            {col: 1 for col in _GOAL_COLUMNS},
            filters={"person_id": "eq.4"},
        ).data[0]
        for col in _GOAL_COLUMNS:
            assert min_resp[col] == 1

        # Valid upper boundary (9999)
        max_resp = apprentice.update(
            "pipeline_team_settings",
            {col: 9999 for col in _GOAL_COLUMNS},
            filters={"person_id": "eq.4"},
        ).data[0]
        for col in _GOAL_COLUMNS:
            assert max_resp[col] == 9999

        # Non-owner update (upline leader on apprentice "4") affects 0 rows under RLS
        non_owner = leader.update(
            "pipeline_team_settings",
            {"personal_mg1_goal": 42},
            filters={"person_id": "eq.4"},
            raise_for_status=False,
        )
        assert non_owner.status == 200
        assert non_owner.data == []

        still_max = apprentice.select(
            "pipeline_team_settings",
            columns="personal_mg1_goal",
            filters={"person_id": "eq.4"},
        ).data[0]
        assert still_max["personal_mg1_goal"] == 9999

        # Candidate cannot insert own pipeline_team_settings row
        cand_ins = candidate.insert(
            "pipeline_team_settings",
            {
                "person_id": "20",
                "workspace_id": WORKSPACE_ID,
                "personal_mg1_goal": 5,
            },
            raise_for_status=False,
        )
        assert not cand_ins.ok
        assert cand_ins.status == 403
        assert cand_ins.error_code == "42501"
    finally:
        _restore_team_settings(apprentice, "4", original)


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t2_revisit_note_length_boundary_500_accepted_501_rejected_both_boards(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """revisit_note enforces 500-char max (501 -> 23514) and normalizes whitespace-only notes to NULL on both boards."""
    apprentice = supabase_client.as_persona("apprentice")
    cid = f"{unique_tag}-notelen"
    rec_moves: list[tuple[SupabaseSession, str]] = []
    cust_moves: list[tuple[SupabaseSession, str]] = []
    created: list[tuple[SupabaseSession, str]] = []
    d30 = _iso_days_from_today(30)
    d45 = _iso_days_from_today(45)

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Note Length Boundary {unique_tag}",
                biz_class="contact",
                owner_id="4",
            ),
        )
        created.append((apprentice, cid))

        # --- Recruiting board ---
        r_too_long = apprentice.move_pipeline_card(
            cid,
            "not_now",
            revisit_at=d30,
            revisit_note="x" * 501,
            raise_for_status=False,
        )
        assert not r_too_long.ok
        assert r_too_long.status == 400
        assert r_too_long.error_code == "23514"

        rm01 = f"{unique_tag}-rm01"
        r_exact = apprentice.move_pipeline_card(
            cid,
            "not_now",
            revisit_at=d30,
            revisit_note="x" * 500,
            move_id=rm01,
        )
        rec_moves.append((apprentice, rm01))
        assert len(r_exact.data["card"]["revisit_note"]) == 500

        rm02 = f"{unique_tag}-rm02"
        r_ws = apprentice.move_pipeline_card(
            cid,
            "not_now",
            revisit_at=d45,
            revisit_note="  \t\r\n  ",
            move_id=rm02,
        )
        rec_moves.append((apprentice, rm02))
        assert r_ws.data["card"]["revisit_note"] is None

        # --- Customer board ---
        c_too_long = apprentice.move_customer_card(
            cid,
            "not_now",
            revisit_at=d30,
            revisit_note="y" * 501,
            raise_for_status=False,
        )
        assert not c_too_long.ok
        assert c_too_long.status == 400
        assert c_too_long.error_code == "23514"

        cm01 = f"{unique_tag}-cm01"
        c_exact = apprentice.move_customer_card(
            cid,
            "not_now",
            revisit_at=d30,
            revisit_note="y" * 500,
            move_id=cm01,
        )
        cust_moves.append((apprentice, cm01))
        assert len(c_exact.data["card"]["revisit_note"]) == 500

        cm02 = f"{unique_tag}-cm02"
        c_ws = apprentice.move_customer_card(
            cid,
            "not_now",
            revisit_at=d45,
            revisit_note=" \t\n ",
            move_id=cm02,
        )
        cust_moves.append((apprentice, cm02))
        assert c_ws.data["card"]["revisit_note"] is None
    finally:
        _delete_rows_lifo(cust_moves, "customer_moves")
        _delete_rows_lifo(rec_moves, "pipeline_moves")
        _delete_rows_lifo(created, "people")


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t2_do_not_contact_and_active_columns_always_clear_revisit_and_block_direct_update(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """do_not_contact and active columns always clear revisit fields, and direct card UPDATEs are refused (42501)."""
    apprentice = supabase_client.as_persona("apprentice")
    cid = f"{unique_tag}-dnc"
    rec_moves: list[tuple[SupabaseSession, str]] = []
    cust_moves: list[tuple[SupabaseSession, str]] = []
    created: list[tuple[SupabaseSession, str]] = []
    d30 = _iso_days_from_today(30)
    d60 = _iso_days_from_today(60)
    d90 = _iso_days_from_today(90)

    try:
        apprentice.insert(
            "people",
            _contact_payload(
                cid,
                name=f"DNC Revisit Clear {unique_tag}",
                biz_class="contact",
                owner_id="4",
            ),
        )
        created.append((apprentice, cid))

        # --- Recruiting board ---
        rm01 = f"{unique_tag}-rm01"
        apprentice.move_pipeline_card(
            cid, "not_now", revisit_at=d30, revisit_note="Parked", move_id=rm01
        )
        rec_moves.append((apprentice, rm01))

        rm02 = f"{unique_tag}-rm02"
        r_dnc = apprentice.move_pipeline_card(
            cid,
            "do_not_contact",
            revisit_at=d60,
            revisit_note="Must clear on DNC",
            move_id=rm02,
        )
        rec_moves.append((apprentice, rm02))
        assert r_dnc.data["card"]["revisit_at"] is None
        assert r_dnc.data["card"]["revisit_note"] is None

        r_dnc_row = apprentice.select(
            "pipeline_cards",
            columns="column_id,revisit_at,revisit_note",
            filters={"person_id": f"eq.{cid}"},
        ).data[0]
        assert r_dnc_row["column_id"] == "do_not_contact"
        assert r_dnc_row["revisit_at"] is None
        assert r_dnc_row["revisit_note"] is None

        r_dnc_same = apprentice.move_pipeline_card(
            cid, "do_not_contact", revisit_at=d90, raise_for_status=False
        )
        assert not r_dnc_same.ok
        assert r_dnc_same.status == 400
        assert r_dnc_same.error_code == "22023"

        rm03 = f"{unique_tag}-rm03"
        apprentice.move_pipeline_card(
            cid, "not_now", revisit_at=d60, revisit_note="Again", move_id=rm03
        )
        rec_moves.append((apprentice, rm03))

        rm04 = f"{unique_tag}-rm04"
        r_active = apprentice.move_pipeline_card(
            cid,
            "contact",
            revisit_at=d90,
            revisit_note="Must clear on active",
            move_id=rm04,
        )
        rec_moves.append((apprentice, rm04))
        assert r_active.data["card"]["revisit_at"] is None
        assert r_active.data["card"]["revisit_note"] is None

        r_direct = apprentice.update(
            "pipeline_cards",
            {"revisit_at": d30, "revisit_note": "Bypass attempt"},
            filters={"person_id": f"eq.{cid}"},
            raise_for_status=False,
        )
        assert not r_direct.ok
        assert r_direct.status == 403
        assert r_direct.error_code == "42501"

        # --- Customer board ---
        cm01 = f"{unique_tag}-cm01"
        apprentice.move_customer_card(
            cid, "not_now", revisit_at=d30, revisit_note="Parked", move_id=cm01
        )
        cust_moves.append((apprentice, cm01))

        cm02 = f"{unique_tag}-cm02"
        c_dnc = apprentice.move_customer_card(
            cid,
            "do_not_contact",
            revisit_at=d60,
            revisit_note="Must clear on DNC",
            move_id=cm02,
        )
        cust_moves.append((apprentice, cm02))
        assert c_dnc.data["card"]["revisit_at"] is None
        assert c_dnc.data["card"]["revisit_note"] is None

        c_dnc_row = apprentice.select(
            "customer_cards",
            columns="column_id,revisit_at,revisit_note",
            filters={"entry_id": f"eq.{cid}"},
        ).data[0]
        assert c_dnc_row["column_id"] == "do_not_contact"
        assert c_dnc_row["revisit_at"] is None
        assert c_dnc_row["revisit_note"] is None

        c_dnc_same = apprentice.move_customer_card(
            cid, "do_not_contact", revisit_at=d90, raise_for_status=False
        )
        assert not c_dnc_same.ok
        assert c_dnc_same.status == 400
        assert c_dnc_same.error_code == "22023"

        cm03 = f"{unique_tag}-cm03"
        apprentice.move_customer_card(
            cid, "not_now", revisit_at=d60, revisit_note="Again", move_id=cm03
        )
        cust_moves.append((apprentice, cm03))

        cm04 = f"{unique_tag}-cm04"
        c_active = apprentice.move_customer_card(
            cid,
            "contact",
            revisit_at=d90,
            revisit_note="Must clear on active",
            move_id=cm04,
        )
        cust_moves.append((apprentice, cm04))
        assert c_active.data["card"]["revisit_at"] is None
        assert c_active.data["card"]["revisit_note"] is None

        c_direct = apprentice.update(
            "customer_cards",
            {"revisit_at": d30, "revisit_note": "Bypass attempt"},
            filters={"entry_id": f"eq.{cid}"},
            raise_for_status=False,
        )
        assert not c_direct.ok
        assert c_direct.status == 403
        assert c_direct.error_code == "42501"
    finally:
        _delete_rows_lifo(cust_moves, "customer_moves")
        _delete_rows_lifo(rec_moves, "pipeline_moves")
        _delete_rows_lifo(created, "people")


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t2_candidate_sees_only_self_and_is_isolated_from_pipelines_and_sales(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Candidate ("20") sees strictly himself in people/visible_person_ids and cannot access pipelines or sales totals."""
    candidate = supabase_client.as_persona("candidate")

    people = candidate.select("people", columns="id,name,biz_class").data
    assert len(people) == 1
    assert people[0]["id"] == "20"

    vis = list(candidate.rpc("visible_person_ids", {}).data or [])
    assert vis == ["20"]

    for table in (
        "pipeline_cards",
        "customer_cards",
        "pipeline_moves",
        "customer_moves",
        "pipeline_team_settings",
    ):
        rows = candidate.select(table, columns="*", limit=5).data
        assert rows == [], f"Expected candidate to see 0 rows in {table}, got {rows!r}"

    assert candidate.downline_monthly_sales_totals() == []

    rec_move = candidate.move_pipeline_card("20", "contact", raise_for_status=False)
    assert not rec_move.ok
    assert rec_move.status == 403
    assert rec_move.error_code == "42501"

    cust_move = candidate.move_customer_card("20", "contact", raise_for_status=False)
    assert not cust_move.ok
    assert cust_move.status == 403
    assert cust_move.error_code == "42501"


@pytest.mark.tier2
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
def test_f2_t2_convert_card_followups_rpc_refused_for_authenticated(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Internal convert_card_followups() RPC is strictly revoked from all authenticated roles (403 / 42501)."""
    for persona_key in ("leader", "admin", "ibo", "apprentice", "candidate"):
        sess = supabase_client.as_persona(persona_key)
        resp = sess.rpc("convert_card_followups", {}, raise_for_status=False)
        assert not resp.ok, f"Expected convert_card_followups refused for {persona_key}"
        assert resp.status == 403, f"Expected 403 for {persona_key}, got {resp.status}"
        assert resp.error_code == "42501", (
            f"Expected 42501 for {persona_key}, got {resp.error_code!r}"
        )


# ===========================================================================
# FEATURE F5 — Dual-Mode Data Layer, Remote Sync, Archive & Growth Path
#              Fixes (5 Tier 1 + 5 Tier 2, unmarked — dual-mode supabase+local)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_t1_contact_sale_credits_owner_growth_path_pv_not_contact(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Logging a sale on a Contact credits PV to the owner's Growth Path and never renders Growth Path on the Contact."""
    driver = app_session("new_apprentice")
    product_name = f"Starter Kit {unique_tag}"

    if e2e_config.mode == "supabase":
        tasha_sb = supabase_client.as_persona("new_apprentice")
        cid = f"{unique_tag}-f5pv"
        tasha_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=f"PV Buyer {unique_tag}",
                biz_class="contact",
                owner_id="700",
                list_tier="B",
                rating="warm",
            ),
        )
        # LIFO cleanup: delete sales first, then delete disposable contact
        driver.add_cleanup(
            lambda: tasha_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
        driver.add_cleanup(
            lambda: tasha_sb.delete(
                "sales",
                filters={"customer_id": f"eq.{cid}"},
                raise_for_status=False,
            )
        )
    else:
        cid = "le-700-1"

    driver.open_person("700")
    baseline_pv = _read_growth_path_monthly_pv(driver.page)

    driver.open_person(cid)
    main = driver.page.locator("main#main")
    assert (
        main.get_by_text(re.compile(r"growth\s+path", re.IGNORECASE)).count() == 0
    ), "Tier-2 Contact profile must never display a Growth Path card"

    log_sale_btn = main.get_by_role(
        "button", name=re.compile(r"(?:Log|Add|Record)\s+(?:a\s+)?(?:sale|purchase|order)", re.IGNORECASE)
    )
    if log_sale_btn.count() == 0 or not log_sale_btn.first.is_visible():
        _open_profile_tab(driver.page, _PURCHASES_TAB_RE)
    log_sale_btn.first.wait_for(state="visible")
    log_sale_btn.first.click()

    dlg = driver.dialog().first
    dlg.wait_for(state="visible")
    dlg.get_by_label(re.compile(r"(?:product|item|what)", re.IGNORECASE)).first.fill(product_name)
    dlg.get_by_label(re.compile(r"\bPV\b", re.IGNORECASE)).first.fill("25")
    dlg.get_by_label(re.compile(r"(?:amount|price|total|\$)", re.IGNORECASE)).first.fill("75")

    share_toggle = dlg.get_by_role(
        "switch", name=re.compile(r"Share\s+as\s+a\s+win", re.IGNORECASE)
    ).or_(
        dlg.get_by_role("checkbox", name=re.compile(r"Share\s+as\s+a\s+win", re.IGNORECASE))
    )
    if (
        share_toggle.count() > 0
        and share_toggle.first.is_visible()
        and _is_control_active(share_toggle.first)
    ):
        share_toggle.first.click()
        share_deadline = time.monotonic() + 1.5
        while time.monotonic() < share_deadline and _is_control_active(share_toggle.first):
            driver.page.wait_for_timeout(50)
        assert not _is_control_active(share_toggle.first), (
            "Expected 'Share as a win' toggle to turn off before submitting SaleForm."
        )

    dlg.get_by_role(
        "button",
        name=re.compile(
            r"^(?:Log\s+(?:sale|purchase|order)|Save(?:\s+sale)?|Add\s+sale|Record(?:\s+sale)?)(?:\s+and\s+share)?$",
            re.IGNORECASE,
        ),
    ).last.click()
    dlg.wait_for(state="hidden", timeout=driver.config.default_timeout_ms)

    # Wait for purchase to settle on contact profile (and Postgres in supabase mode) before navigating away
    _wait_for_profile_purchase_text(driver.page, product_name)
    if e2e_config.mode == "supabase":
        tasha_sb = supabase_client.as_persona("new_apprentice")
        db_deadline = time.monotonic() + 8.0
        persisted = False
        while time.monotonic() < db_deadline:
            rows = tasha_sb.select(
                "sales",
                columns="id",
                filters={"customer_id": f"eq.{cid}"},
            ).data
            if len(rows or []) >= 1:
                persisted = True
                break
            driver.page.wait_for_timeout(150)
        assert persisted, (
            f"Sale for contact {cid!r} ({product_name!r}) did not persist to Supabase before timeout."
        )

    # Owner's Growth Path PV increases by exact +25 PV and survives reload
    driver.open_person("700")
    assert _read_growth_path_monthly_pv(driver.page) == baseline_pv + 25
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    assert _read_growth_path_monthly_pv(driver.page) == baseline_pv + 25

    # Contact shows the purchase and $75 LTV (on Overview or Purchases tab), still with no Growth Path card
    driver.open_person(cid)
    contact_text = _wait_for_profile_purchase_text(driver.page, product_name)
    assert "$75" in contact_text
    assert main.get_by_text(re.compile(r"growth\s+path", re.IGNORECASE)).count() == 0

    if e2e_config.mode == "supabase":
        tasha_sb = supabase_client.as_persona("new_apprentice")
        sales = tasha_sb.select(
            "sales",
            columns="id,customer_id,person_id,pv,amount",
            filters={"customer_id": f"eq.{cid}"},
        ).data
        assert len(sales) == 1
        assert sales[0]["person_id"] == "700"
        assert float(sales[0]["pv"]) == 25.0
        assert float(sales[0]["amount"]) == 75.0

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_t1_org_tree_and_business_kids_exclude_tier2_contacts(
    app_session: Callable[..., AppDriver],
) -> None:
    """Team Map org tree (/mindmap) and profile Team card show Tier-1 team legs only and exclude Tier-2 Contacts."""
    driver = app_session("leader")

    # Inspect /mindmap read-only (never click nodes -> zero dependency on F14 radial menu)
    driver.open_mindmap()
    main = driver.page.locator("main#main")
    _wait_for_text_state(main, "Maria Reyes", present=True)
    map_text = main.inner_text()
    for team_name in ("Anita Patel", "David Chen", "Marcus Hill", "Priya Singh"):
        assert team_name in map_text, f"Expected Tier-1 leg {team_name!r} on /mindmap"

    for contact_id, contact_name in (
        ("c1", "Grace Lin"),
        ("c2", "Peter Vargas"),
        ("le-1-1", "Dana Lee"),
        ("le-1-4", "Mia Parker"),
    ):
        assert main.locator(f"[data-node-id='{contact_id}']").count() == 0
        assert contact_name not in map_text, (
            f"Tier-2 Contact {contact_name!r} leaked into /mindmap org tree"
        )

    # Also check leader's profile Team section excludes Tier-2 Contacts
    driver.open_person("1")
    team_heading = main.get_by_role("heading", name=re.compile(r"^Team\b", re.IGNORECASE)).first
    team_heading.wait_for(state="visible")
    sec = team_heading.locator("xpath=ancestor::section[1]")
    if sec.count() > 0:
        team_section = sec.first
    else:
        art = team_heading.locator("xpath=ancestor::article[1]")
        if art.count() > 0:
            team_section = art.first
        else:
            d1 = team_heading.locator("xpath=ancestor::div[1]").first
            team_section = (
                d1
                if d1.locator("a, li").count() > 0
                else team_heading.locator("xpath=ancestor::div[2]").first
            )
    _wait_for_text_state(team_section, "Anita Patel", present=True)
    section_text = team_section.inner_text()
    for team_name in ("Anita Patel", "David Chen", "Marcus Hill", "Priya Singh"):
        assert team_name in section_text
    for contact_name in ("Grace Lin", "Dana Lee", "Mia Parker"):
        assert contact_name not in section_text

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_t1_archive_and_restore_contact_syncs_lists_boards_and_keeps_pv(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Archiving and restoring a contact syncs across /people active/archived views, /pipeline, and preserves owner PV."""
    driver = app_session("new_apprentice")

    sb_sess: SupabaseSession | None = None
    if e2e_config.mode == "supabase":
        tasha_sb = supabase_client.as_persona("new_apprentice")
        sb_sess = tasha_sb
        cid = f"{unique_tag}-f5sync"
        contact_name = f"Sync Contact {unique_tag}"
        sid = f"{unique_tag}-f5s1"
        cm_id = f"{unique_tag}-f5cm01"

        tasha_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=contact_name,
                biz_class="customer",
                owner_id="700",
                list_tier="A",
                rating="hot",
            ),
        )
        # Register LIFO cleanups: people delete runs last, sales second, customer_moves first
        driver.add_cleanup(
            lambda: tasha_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
        tasha_sb.insert(
            "sales",
            {
                "id": sid,
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Monthly Pack {unique_tag}",
                "date": _iso_days_from_today(0),
                "amount": 90.00,
                "pv": 35.00,
            },
        )
        driver.add_cleanup(
            lambda: tasha_sb.delete("sales", filters={"id": f"eq.{sid}"}, raise_for_status=False)
        )
        tasha_sb.move_customer_card(cid, "first_sale", move_id=cm_id)
        driver.add_cleanup(
            lambda: tasha_sb.delete(
                "customer_moves", filters={"id": f"eq.{cm_id}"}, raise_for_status=False
            )
        )
    else:
        cid = "c11"
        contact_name = "Lena Duarte"

    # 1. Baseline PV and active presence on /people and /pipeline?board=customer
    driver.open_person("700")
    baseline_pv = _read_growth_path_monthly_pv(driver.page)

    driver.open_people(seg="contacts")
    main = driver.page.locator("main#main")
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(main, contact_name, present=True)

    driver.open_pipeline(board="customer")
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)

    # 2. Archive contact from its profile and wait for Archived state (and PATCH) to settle
    driver.open_person(cid)
    _trigger_profile_action(driver, _ARCHIVE_ACTION_RE, _ARCHIVE_CONFIRM_RE)
    _wait_for_profile_archived_state(driver, cid, archived=True, sb_session=sb_sess)

    # 3. Disappears from active /people Contacts and active Customer Pipeline; appears in Archived view; PV unchanged
    driver.open_people(seg="contacts")
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=False)

    _set_people_archived_view(driver.page, show_archived=True)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)

    driver.open_pipeline(board="customer")
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=False)

    driver.open_person("700")
    assert _read_growth_path_monthly_pv(driver.page) == baseline_pv

    # 4. Restore contact -> wait for active state (and PATCH) to settle before navigating away
    driver.open_person(cid)
    _trigger_profile_action(driver, _RESTORE_ACTION_RE, _RESTORE_CONFIRM_RE)
    _wait_for_profile_archived_state(driver, cid, archived=False, sb_session=sb_sess)

    driver.open_people(seg="contacts")
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)

    driver.open_pipeline(board="customer")
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)

    driver.open_person("700")
    assert _read_growth_path_monthly_pv(driver.page) == baseline_pv
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_t1_new_apprentice_can_access_people_and_inbox(
    app_session: Callable[..., AppDriver],
) -> None:
    """can.people and can.inbox are unlocked for new_apprentice ("700")."""
    driver = app_session("new_apprentice")
    nav = driver.page.locator("nav[aria-label='Main']:visible").first

    assert nav.get_by_role("link", name=re.compile(r"^People\b", re.IGNORECASE)).first.is_visible()
    assert nav.get_by_role("link", name=re.compile(r"^Inbox\b", re.IGNORECASE)).first.is_visible()

    driver.open_people()
    people_text = driver.page.locator("main#main").inner_text()
    assert not re.search(
        r"unlocks\s+when\s+you\s+sponsor|opens\s+when\s+you\s+register",
        people_text,
        re.IGNORECASE,
    )
    assert "Lena Duarte" in people_text
    assert "Dana Lewis" in people_text

    driver.open_inbox()
    inbox_main = driver.page.locator("main#main")
    inbox_text = inbox_main.inner_text()
    assert not re.search(
        r"unlocks\s+when\s+you\s+sponsor|opens\s+when\s+you\s+register",
        inbox_text,
        re.IGNORECASE,
    )
    assert inbox_main.get_by_role("heading", name=re.compile(r"Inbox", re.IGNORECASE)).first.is_visible()

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F5")
@pytest.mark.visual
def test_f5_t1_shared_contact_and_heat_chips_render_with_css_tokens(
    app_session: Callable[..., AppDriver],
) -> None:
    """Shared contact and heat chips resolve CSS tokens across light, dark, and glass themes with readable contrast."""
    driver = app_session("leader")
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")

    surfaces: dict[str, str] = {}
    foregrounds: dict[str, str] = {}

    for theme, glass in (("light", False), ("dark", False), ("light", True), ("dark", True)):
        driver.set_theme(theme, glass=glass)
        tokens = driver.page.evaluate(
            """() => {
                const cs = getComputedStyle(document.documentElement);
                const keys = [
                    "--surface", "--fg", "--line", "--glass-tint",
                    "--danger-soft", "--amber-soft", "--info-soft", "--primary-soft",
                ];
                const out = {};
                for (const k of keys) out[k] = cs.getPropertyValue(k).trim();
                return out;
            }"""
        )
        for token_name, token_val in tokens.items():
            assert token_val, f"Token {token_name} resolved empty in theme={theme}, glass={glass}"
        if not glass:
            surfaces[theme] = tokens["--surface"]
            foregrounds[theme] = tokens["--fg"]

        chip_check = driver.page.evaluate(
            """() => {
                const main = document.querySelector("main#main");
                if (!main) return { checked: 0, failures: ["main#main missing"] };
                const chipRe = /^(Hot|Warm|Cold|[ABC](?:[- ]list)?|Contact|Customer|Prospect)(?:\\s+\\d+)?$/i;
                const nodes = Array.from(main.querySelectorAll("span, div, button"));
                const checked = [];
                const failures = [];
                for (const el of nodes) {
                    if (el.children.length > 1) continue;
                    const txt = (el.textContent || "").trim();
                    if (!chipRe.test(txt)) continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) continue;
                    const cs = getComputedStyle(el);
                    checked.push(txt);
                    if (cs.color === cs.backgroundColor) {
                        failures.push(`Invisible chip ${JSON.stringify(txt)}: color == bg (${cs.color})`);
                    }
                    if (checked.length >= 8) break;
                }
                return { checked: checked.length, failures };
            }"""
        )
        assert chip_check["checked"] > 0, (
            f"Expected visible contact/heat chips on /people Contacts (theme={theme}, glass={glass})"
        )
        assert not chip_check["failures"], f"Chip styling failures: {chip_check['failures']}"
        driver.assert_healthy(check_overflow=True)

    assert surfaces["light"] != surfaces["dark"]
    assert foregrounds["light"] != foregrounds["dark"]
    assert_page_brand_neutral(driver.page)


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f5_t2_archived_at_filtering_holds_across_reload_without_stale_cache(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """archived_at filtering persists cleanly across hard reloads in both Supabase and local modes."""
    driver = app_session("leader")

    sb_sess: SupabaseSession | None = None
    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")
        sb_sess = leader_sb
        cid = f"{unique_tag}-f5cache"
        contact_name = f"Cache Target {unique_tag}"
        leader_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=contact_name,
                biz_class="contact",
                owner_id="1",
                list_tier="B",
                rating="warm",
            ),
        )
        driver.add_cleanup(
            lambda: leader_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
    else:
        cid = "le-1-1"
        contact_name = "Dana Lee"

    # Archive via UI and wait for Archived state (and PATCH) to settle on profile
    driver.open_person(cid)
    _trigger_profile_action(driver, _ARCHIVE_ACTION_RE, _ARCHIVE_CONFIRM_RE)
    _wait_for_profile_archived_state(driver, cid, archived=True, sb_session=sb_sess)

    # Hard reload /people -> still excluded from active Contacts and present in Archived view
    driver.open_people(seg="contacts")
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _select_people_segment(driver.page, "contacts")
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=False)

    _set_people_archived_view(driver.page, show_archived=True)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)

    if e2e_config.mode == "supabase":
        row = supabase_client.as_persona("leader").select(
            "people",
            columns="archived_at,archived_by",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert row["archived_at"] is not None
        assert row["archived_by"] == "1"

    # Restore via UI -> wait for active state (and PATCH) to settle -> hard reload /people
    driver.open_person(cid)
    _trigger_profile_action(driver, _RESTORE_ACTION_RE, _RESTORE_CONFIRM_RE)
    _wait_for_profile_archived_state(driver, cid, archived=False, sb_session=sb_sess)

    driver.open_people(seg="contacts")
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _select_people_segment(driver.page, "contacts")
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)

    _set_people_archived_view(driver.page, show_archived=True)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=False)

    if e2e_config.mode == "supabase":
        row = supabase_client.as_persona("leader").select(
            "people",
            columns="archived_at,archived_by",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert row["archived_at"] is None
        assert row["archived_by"] is None

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f5_t2_archiving_contact_with_logged_sales_does_not_drop_owner_pv(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Archiving a contact with logged current-month sales never drops the owner's monthly PV after reload."""
    driver = app_session("new_apprentice")
    sale_pv = 60

    sb_sess: SupabaseSession | None = None
    if e2e_config.mode == "supabase":
        tasha_sb = supabase_client.as_persona("new_apprentice")
        sb_sess = tasha_sb
        cid = f"{unique_tag}-f5pvkeep"
        sid = f"{unique_tag}-f5pvs1"
        tasha_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=f"PV Keep {unique_tag}",
                biz_class="customer",
                owner_id="700",
                list_tier="A",
                rating="warm",
            ),
        )
        driver.add_cleanup(
            lambda: tasha_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
        tasha_sb.insert(
            "sales",
            {
                "id": sid,
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": f"Core Bundle {unique_tag}",
                "date": _iso_days_from_today(0),
                "amount": 150.00,
                "pv": float(sale_pv),
            },
        )
        driver.add_cleanup(
            lambda: tasha_sb.delete("sales", filters={"id": f"eq.{sid}"}, raise_for_status=False)
        )
    else:
        cid = "c11"
        sid = "sg1"

    driver.open_person("700")
    baseline_pv = _read_growth_path_monthly_pv(driver.page)
    assert baseline_pv >= sale_pv

    # Archive contact -> wait for settle -> reload owner profile -> PV remains exact baseline (never baseline - 60)
    driver.open_person(cid)
    _trigger_profile_action(driver, _ARCHIVE_ACTION_RE, _ARCHIVE_CONFIRM_RE)
    _wait_for_profile_archived_state(driver, cid, archived=True, sb_session=sb_sess)

    driver.open_person("700")
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    after_archive_pv = _read_growth_path_monthly_pv(driver.page)
    assert after_archive_pv == baseline_pv
    assert after_archive_pv != baseline_pv - sale_pv

    if e2e_config.mode == "supabase":
        tasha_sb = supabase_client.as_persona("new_apprentice")
        sale_rows = tasha_sb.select("sales", columns="id,pv,person_id", filters={"id": f"eq.{sid}"}).data
        assert len(sale_rows) == 1
        assert float(sale_rows[0]["pv"]) == float(sale_pv)
        assert sale_rows[0]["person_id"] == "700"

        leader_totals = supabase_client.as_persona("leader").downline_monthly_sales_totals()
        tasha_month = _find_monthly_total(leader_totals, "700", _current_month_key())
        assert tasha_month is not None
        assert float(tasha_month["total_pv"]) >= float(sale_pv)

    # Restore contact -> wait for settle -> PV stays unchanged
    driver.open_person(cid)
    _trigger_profile_action(driver, _RESTORE_ACTION_RE, _RESTORE_CONFIRM_RE)
    _wait_for_profile_archived_state(driver, cid, archived=False, sb_session=sb_sess)
    driver.open_person("700")
    assert _read_growth_path_monthly_pv(driver.page) == baseline_pv
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f5_t2_crossline_contact_write_refused_gracefully(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Crossline contact access renders safe not-found in UI and RLS refuses mutations without corrupting data."""
    driver = app_session("ibo")
    crossline_ids = SEEDED_FIXTURES["crossline_isolation"]["invisible_to_ibo"]["contact_ids"]
    assert "c7" in crossline_ids and "c1" in crossline_ids

    for target_id, secret_name in (("c7", "Dana Pratt"), ("c1", "Grace Lin")):
        driver.open_person(target_id)
        main = driver.page.locator("main#main")
        body_text = main.inner_text()
        assert re.search(r"person\s+not\s+found|not\s+found", body_text, re.IGNORECASE)
        assert secret_name not in body_text
        assert secret_name not in driver.page.title()
        assert main.get_by_role("button", name=_ARCHIVE_ACTION_RE).count() == 0
        assert main.get_by_role("button", name=re.compile(r"^Edit\b", re.IGNORECASE)).count() == 0

    driver.assert_healthy()

    if e2e_config.mode == "supabase":
        anita_sb = supabase_client.as_persona("ibo")
        leader_sb = supabase_client.as_persona("leader")

        upd = anita_sb.update(
            "people",
            {"name": f"Tamper {unique_tag}"},
            filters={"id": "eq.c7"},
            raise_for_status=False,
        )
        assert (not upd.ok) or upd.data == []

        arch = anita_sb.archive_contact("c7", raise_for_status=False)
        assert (not arch.ok) or arch.data == []

        dele = anita_sb.delete("people", filters={"id": "eq.c7"}, raise_for_status=False)
        assert (not dele.ok) or dele.data == []

        bad_sale = anita_sb.insert(
            "sales",
            {
                "id": f"{unique_tag}-xlinesale",
                "workspace_id": WORKSPACE_ID,
                "customer_id": "c7",
                "product": "Tamper",
                "date": _iso_days_from_today(0),
                "amount": 50.00,
                "pv": 15.00,
            },
            raise_for_status=False,
        )
        assert not bad_sale.ok
        assert bad_sale.status == 403
        assert bad_sale.error_code == "42501"

        intact = leader_sb.select(
            "people",
            columns="id,name,archived_at",
            filters={"id": "eq.c7"},
        ).data[0]
        assert intact["name"] == "Dana Pratt"
        assert intact["archived_at"] is None


@pytest.mark.tier2
@pytest.mark.feature("F5")
def test_f5_t2_candidate_locked_out_of_people_and_inbox(
    app_session: Callable[..., AppDriver],
) -> None:
    """Candidate ("20") has no Inbox nav link, sees locked Inbox, and sees strictly self-only CandidatePeople on /people."""
    driver = app_session("candidate")
    nav = driver.page.locator("nav[aria-label='Main']:visible").first

    assert nav.get_by_role("link", name=re.compile(r"^Inbox\b", re.IGNORECASE)).count() == 0

    driver.open_inbox()
    inbox_text = driver.page.locator("main#main").inner_text()
    assert _LOCKED_PANEL_RE.search(inbox_text), f"Expected locked inbox notice, got: {inbox_text[:300]!r}"
    assert "Mark all read" not in inbox_text

    driver.open_people()
    people_main = driver.page.locator("main#main")
    people_text = people_main.inner_text()
    assert (
        "Just you for now" in people_text
        or "see only your own record" in people_text
    ), f"Expected self-scoped CandidatePeople notice, got: {people_text[:300]!r}"
    assert _people_segment_control(driver.page, "contacts").count() == 0
    assert _people_segment_control(driver.page, "team").count() == 0
    assert (
        people_main.get_by_role("button", name=re.compile(r"^Add\s+(?:person|contact)", re.IGNORECASE)).count()
        == 0
    )
    for leaked_name in ("Maria Reyes", "Anita Patel", "Marcus Hill", "Grace Lin", "Dana Lee"):
        assert leaked_name not in people_text

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F5")
@pytest.mark.visual
@pytest.mark.mobile
def test_f5_t2_theme_switching_with_contact_chips_zero_errors_and_overflow(
    app_session: Callable[..., AppDriver],
) -> None:
    """Switching light/dark/glass themes with contact/heat chips produces zero errors or overflow on desktop and mobile."""
    themes: tuple[tuple[Literal["light", "dark"], bool], ...] = (
        ("light", False),
        ("dark", False),
        ("light", True),
        ("dark", True),
    )

    desktop = app_session("leader", viewport="desktop")
    desktop.open_people(seg="contacts")
    _select_people_segment(desktop.page, "contacts")
    for theme, glass in themes:
        desktop.set_theme(theme, glass=glass)
        desktop.assert_healthy(check_overflow=True)

    desktop.open_person("c1")
    for theme, glass in themes:
        desktop.set_theme(theme, glass=glass)
        desktop.assert_healthy(check_overflow=True)

    mobile = app_session("leader", viewport="mobile")
    mobile.open_people(seg="contacts")
    _select_people_segment(mobile.page, "contacts")
    for theme, glass in themes:
        mobile.set_theme(theme, glass=glass)
        mobile.assert_healthy(check_overflow=True)
