"""Opaque-box E2E tests for F3 (Unified People List with LTV, Monthly Avg Spend
& Archived View) and F4 (Unified Person Profile).

All tests run in BOTH ``supabase`` and ``local`` modes (unmarked mode), interact
strictly through real Playwright browser routes and accessible ARIA/text
locators via ``AppDriver``, and use disposable ``unique_tag`` records with
deterministic LIFO cleanup in ``supabase`` mode (never mutating seeded rows
permanently). Zero ``src/`` imports, zero RLS bypasses, and 100%
brand-neutral per ``AGENTS.md``.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import date
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import pytest
from helpers.app_driver import AppDriver
from helpers.brand_guard import assert_page_brand_neutral
from helpers.config import E2EConfig
from helpers.personas import WORKSPACE_ID
from helpers.supabase_opaque import SupabaseOpaqueClient, SupabaseSession

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

# ---------------------------------------------------------------------------
# Shared Semantic Regexes (Strict Opaque-Box Locators)
# ---------------------------------------------------------------------------
_CONTACTS_SEG_RE = re.compile(r"^Contacts\b", re.IGNORECASE)
_CONTACT_KIND_RE = re.compile(r"^Contacts?\b", re.IGNORECASE)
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
_MORE_ACTIONS_RE = re.compile(
    r"^(?:More(?:\s+(?:actions|options|for\b.*))?|Actions)$",
    re.IGNORECASE,
)
_ARCHIVED_BADGE_RE = re.compile(r"\bArchived\b", re.IGNORECASE)
_JOINED_LABEL_RE = re.compile(r"^Joined(?:\s+date)?$", re.IGNORECASE)
_LTV_HEADER_RE = re.compile(r"\b(?:LTV|Lifetime\s+(?:value|revenue))\b", re.IGNORECASE)
_MONTHLY_AVG_HEADER_RE = re.compile(
    r"(?:monthly\s+avg|avg\.?\s*/?\s*mo|monthly\s+spend|avg\.?\s+monthly(?:\s+spend)?)",
    re.IGNORECASE,
)
_HOW_KNOWN_LABEL_RE = re.compile(
    r"(?:how\s+(?:known|(?:do\s+)?you\s+(?:know|met))|where\s+you\s+met)",
    re.IGNORECASE,
)
_A_TIER_DISPLAY_RE = re.compile(
    r"\b(?:A-list|A\s+list|List\s+A|Tier\s+A)\b|(?:list\s+tier|closeness)\s*[:\n]\s*A\b",
    re.IGNORECASE,
)
_A_TIER_BUTTON_RE = re.compile(r"^A(?:\s*[-–—]?\s*list\b|\s*[·\-—–(]|\s*$)", re.IGNORECASE)
_A_TIER_OPTION_RE = re.compile(r"^A(?:\s*[-–—]?\s*list\b|\s*[·\-—–(]|\s+\d+$|$)", re.IGNORECASE)
_POSITIVE_LTV_OPTION_RE = re.compile(
    r"^(?:>\s*\$?\s*\d+|(?:≥|>=)\s*\$?\s*[1-9]\d*|\$[1-9]\d*\+|"
    r"(?:Paying|Has\s+(?:spend|purchased)|With\s+purchases)\b)",
    re.IGNORECASE,
)
_PURCHASES_TAB_RE = re.compile(r"^(?:Purchases|Customer|Orders|Sales)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Disposable Record Helper (Supabase mode only)
# ---------------------------------------------------------------------------
def _contact_payload(
    contact_id: str,
    *,
    name: str,
    owner_id: str,
    biz_class: str = "contact",
    list_tier: str | None = None,
    rating: str | None = None,
    how_known: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": contact_id,
        "workspace_id": WORKSPACE_ID,
        "name": name,
        "biz_class": biz_class,
        "owner_id": owner_id,
        "sponsor_id": owner_id,
    }
    if list_tier is not None:
        payload["list_tier"] = list_tier
    if rating is not None:
        payload["rating"] = rating
    if how_known is not None:
        payload["how_known"] = how_known
    return payload


# ---------------------------------------------------------------------------
# Resilient Semantic UI Helpers (Zero Legacy DOM Coupling)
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


def _select_native_option(select_el: Locator, option_re: re.Pattern[str]) -> None:
    """Select the first <option> in a native <select> whose trimmed label or value matches option_re."""
    opt_val = select_el.evaluate(
        """(sel, pat) => {
            const re = new RegExp(pat, "i");
            for (const o of sel.options) {
                const label = (o.textContent || "").replace(/\\s+/g, " ").trim();
                const val = (o.value || "").trim();
                if (re.test(label) || re.test(val)) return o.value;
            }
            return null;
        }""",
        option_re.pattern,
    )
    assert opt_val is not None, f"Could not find <select> option matching {option_re.pattern!r}"
    select_el.select_option(opt_val)


def _select_filter_option(
    page: Page,
    trigger_re: re.Pattern[str],
    option_re: re.Pattern[str],
    *,
    direct_chip_re: re.Pattern[str] | None = None,
) -> None:
    """Select a filter option via direct toggle chip, native <select>, Radix Select, or DropdownMenu."""
    main = page.locator("main#main")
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
    trigger.wait_for(state="visible")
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
    choice.wait_for(state="visible")
    choice.click()
    if page.locator("[role='menu']:visible").count() > 0:
        page.keyboard.press("Escape")
    page.wait_for_timeout(150)


def _set_people_archived_view(page: Page, *, show_archived: bool) -> None:
    """Switch /people Contacts between default active view and Archived view."""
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
    choice.wait_for(state="visible")
    choice.click()
    if page.locator("[role='menu']:visible").count() > 0:
        page.keyboard.press("Escape")
    page.wait_for_timeout(200)


def _confirm_optional_dialog(driver: AppDriver, confirm_re: re.Pattern[str]) -> None:
    """Confirm an optional AlertDialog/Dialog if one appears within 1.5s."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    page = driver.page
    confirm_box = page.get_by_role("alertdialog").or_(page.get_by_role("dialog"))
    try:
        confirm_box.first.wait_for(state="visible", timeout=1_500)
    except PlaywrightTimeoutError:
        return
    confirm_btn = confirm_box.first.get_by_role("button", name=confirm_re).first
    confirm_btn.wait_for(state="visible")
    confirm_btn.click()
    confirm_box.first.wait_for(state="hidden", timeout=driver.config.default_timeout_ms)


def _trigger_profile_action(
    driver: AppDriver,
    action_re: re.Pattern[str],
    confirm_re: re.Pattern[str],
) -> None:
    """Trigger a direct or overflow-menu profile action and confirm any dialog."""
    page = driver.page
    main = page.locator("main#main")
    direct = main.get_by_role("button", name=action_re)
    if direct.count() > 0 and direct.first.is_visible():
        direct.first.click()
    else:
        more = main.get_by_role("button", name=_MORE_ACTIONS_RE).first
        more.wait_for(state="visible")
        more.click()
        item = page.get_by_role("menuitem", name=action_re).first
        item.wait_for(state="visible")
        item.click()

    _confirm_optional_dialog(driver, confirm_re)


def _open_profile_tab(page: Page, tab_name_re: re.Pattern[str]) -> bool:
    """Click a profile tab if present and not already active; return True when present."""
    tab = page.locator("main#main").get_by_role("tab", name=tab_name_re)
    if tab.count() > 0 and tab.first.is_visible():
        if not _is_control_active(tab.first):
            tab.first.click()
            page.wait_for_timeout(150)
        return True
    return False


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


def _inspect_profile_archive_ui(page: Page) -> dict[str, bool]:
    """Inspect hero/banner archived state while ignoring lower Activity/History/Events logs."""
    return dict(
        page.evaluate(
            """(archivedPattern) => {
                const main = document.querySelector("main#main");
                if (!main) return { heroArchived: false, bannerArchived: false };
                const archivedRe = new RegExp(archivedPattern, "i");
                const excludedHeadingRe = /\\b(?:activity|history|timeline|notes|log|events|tasks|check-?ins?|purchases|sales|referrals)\\b/i;
                const hiddenTags = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE"]);
                const isVisible = (el) => {
                    if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
                    if (hiddenTags.has(el.tagName)) return false;
                    const rect = el.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) return false;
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
                const h1 = main.querySelector("h1");
                const isExcludedSection = (el) => {
                    const sec = el.closest("section, article");
                    if (sec && (!h1 || !sec.contains(h1))) {
                        const h = sec.querySelector("h2, h3, h4, h5, h6");
                        if (h && excludedHeadingRe.test(h.textContent || "")) return true;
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
                const hasVisibleArchivedText = (root) => {
                    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
                    let tNode = walker.nextNode();
                    while (tNode) {
                        const parent = tNode.parentElement;
                        if (
                            parent
                            && isVisible(parent)
                            && !parent.closest("h1 [data-sensitive='name']")
                            && !isExcludedSection(parent)
                        ) {
                            if (archivedRe.test(tNode.nodeValue || "")) return true;
                        }
                        tNode = walker.nextNode();
                    }
                    return false;
                };
                let heroArchived = false;
                if (h1 && isVisible(h1)) {
                    if (hasVisibleArchivedText(h1)) heroArchived = true;
                    let cur = h1.parentElement;
                    for (let i = 0; i < 3 && cur && cur !== main && !heroArchived; i++) {
                        if (cur.querySelector("section, [role='tablist'], [role='tabpanel']")) break;
                        if (isVisible(cur) && hasVisibleArchivedText(cur)) {
                            heroArchived = true;
                            break;
                        }
                        cur = cur.parentElement;
                    }
                }
                let bannerArchived = false;
                const statusNodes = main.querySelectorAll(
                    "[role='alert'], [role='status'], [role='note'], [data-archived], [data-slot='badge'], header"
                );
                for (const node of statusNodes) {
                    if (isExcludedSection(node) || !isVisible(node)) continue;
                    if (hasVisibleArchivedText(node)) {
                        bannerArchived = true;
                        break;
                    }
                }
                if (!heroArchived && !bannerArchived) {
                    const stopEl =
                        Array.from(main.querySelectorAll("[role='tablist'], section"))
                            .find((el) => !h1 || !el.contains(h1)) || null;
                    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
                    let tNode = walker.nextNode();
                    while (tNode) {
                        const parent = tNode.parentElement;
                        if (parent) {
                            if (
                                stopEl
                                && (
                                    stopEl.contains(parent)
                                    || (stopEl.compareDocumentPosition(parent) & Node.DOCUMENT_POSITION_FOLLOWING)
                                )
                            ) {
                                break;
                            }
                            if (
                                isVisible(parent)
                                && !parent.closest("h1 [data-sensitive='name']")
                                && !isExcludedSection(parent)
                                && archivedRe.test(tNode.nodeValue || "")
                            ) {
                                bannerArchived = true;
                                break;
                            }
                        }
                        tNode = walker.nextNode();
                    }
                }
                return { heroArchived, bannerArchived };
            }""",
            _ARCHIVED_BADGE_RE.pattern,
        )
    )


def _profile_has_action(page: Page, action_re: re.Pattern[str]) -> bool:
    """Return True if action_re is available directly on main#main or inside overflow menu."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    main = page.locator("main#main")
    direct = main.get_by_role("button", name=action_re)
    if direct.count() > 0 and direct.first.is_visible():
        return True
    more = main.get_by_role("button", name=_MORE_ACTIONS_RE)
    if more.count() > 0 and more.first.is_visible():
        more.first.click()
        try:
            page.locator("[role='menu']:visible").first.wait_for(state="visible", timeout=2_000)
            return page.get_by_role("menuitem", name=action_re).count() > 0
        except PlaywrightTimeoutError:
            return False
        finally:
            page.keyboard.press("Escape")
            page.wait_for_timeout(100)
    return False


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


def _wait_for_archive_mutation_settled(
    driver: AppDriver,
    cid: str,
    *,
    archived: bool,
    timeout_ms: int = 8_000,
    sb_session: SupabaseSession | None = None,
) -> None:
    """Wait for Archive/Restore mutation on /people/{cid} to settle before navigating away."""
    page = driver.page
    main = page.locator("main#main")
    expected_path = f"/people/{cid}"
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        cur_path = urlsplit(page.url).path.rstrip("/")
        if archived and cur_path != expected_path:
            # Profile redirected (e.g. back to /people) after async archive completed
            if sb_session is not None and not _wait_for_db_archived_state(
                sb_session, cid, archived=True, deadline=deadline, page=page
            ):
                raise AssertionError(
                    f"Redirected after archiving {cid!r}, but people.archived_at did not settle."
                )
            main.wait_for(state="visible", timeout=driver.config.default_timeout_ms)
            return
        state = _inspect_profile_archive_ui(page)
        marked = bool(state["heroArchived"] or state["bannerArchived"])
        restore_btn = main.get_by_role("button", name=_RESTORE_ACTION_RE)
        restore_visible = restore_btn.count() > 0 and restore_btn.first.is_visible()
        ui_ok = (marked or restore_visible) if archived else (not marked and not restore_visible)
        if ui_ok:
            if sb_session is not None:
                if _wait_for_db_archived_state(
                    sb_session, cid, archived=archived, deadline=deadline, page=page
                ):
                    return
                raise AssertionError(
                    f"UI settled archived={archived!r} for {cid!r}, "
                    "but Supabase people.archived_at did not commit before timeout."
                )
            page.wait_for_timeout(150)
            return
        page.wait_for_timeout(150)
    raise AssertionError(
        f"Timed out waiting for archive state={archived!r} to settle on /people/{cid} (url={page.url!r})."
    )


def _assert_profile_archived_state(
    page: Page,
    *,
    archived: bool,
    timeout_ms: int = 8_000,
) -> None:
    """Assert hero/banner archived indicator AND Restore vs Archive action availability."""
    main = page.locator("main#main")
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    last_state: dict[str, bool] = {}
    while time.monotonic() < deadline:
        last_state = _inspect_profile_archive_ui(page)
        marked = bool(last_state["heroArchived"] or last_state["bannerArchived"])
        if marked == archived:
            break
        page.wait_for_timeout(150)
    else:
        raise AssertionError(
            f"Expected hero/banner archived indicator={archived!r}, got state={last_state!r}"
        )

    if archived:
        assert _profile_has_action(page, _RESTORE_ACTION_RE), (
            "Expected Restore action (button or overflow menuitem) on archived contact profile"
        )
        assert main.get_by_role("button", name=_ARCHIVE_ACTION_RE).count() == 0, (
            "Archived contact profile should not expose a direct Archive button"
        )
    else:
        assert main.get_by_role("button", name=_RESTORE_ACTION_RE).count() == 0, (
            "Restored contact profile should not expose a direct Restore button"
        )
        assert _profile_has_action(page, _ARCHIVE_ACTION_RE), (
            "Expected Archive action to return on restored contact profile"
        )


def _wait_for_profile_product(page: Page, product_name: str) -> str:
    """Verify product_name appears on Overview or an optional Purchases/Customer/Orders/Sales tab."""
    main = page.locator("main#main")
    if product_name in main.inner_text():
        return main.inner_text()
    if _open_profile_tab(page, _PURCHASES_TAB_RE):
        _wait_for_text_state(main, product_name, present=True)
        return main.inner_text()
    _wait_for_text_state(main, product_name, present=True)
    return main.inner_text()


def _select_form_choice(
    container: Locator,
    page: Page,
    *,
    button_re: re.Pattern[str],
    field_re: re.Pattern[str],
    option_re: re.Pattern[str],
) -> bool:
    """Pick a tier/heat value via toggle button/radio or combobox/select inside a form container."""
    direct = (
        container.get_by_role("button", name=button_re)
        .or_(container.get_by_role("radio", name=button_re))
    )
    if direct.count() > 0 and direct.first.is_visible():
        direct.first.click()
        return True

    field = container.get_by_label(field_re).or_(container.get_by_role("combobox", name=field_re))
    if field.count() > 0 and field.first.is_visible():
        tag = str(field.first.evaluate("el => el.tagName.toLowerCase()"))
        if tag == "select":
            _select_native_option(field.first, option_re)
            return True
        field.first.click()
        opt = page.get_by_role("option", name=option_re).first
        opt.wait_for(state="visible")
        opt.click()
        return True
    return False


def _find_how_known_input(container: Locator) -> Locator:
    """Locate the How known text input without ever matching a <select> or combobox."""
    textbox = container.get_by_role("textbox", name=_HOW_KNOWN_LABEL_RE)
    if textbox.count() > 0 and textbox.first.is_visible():
        return textbox.first
    by_placeholder = container.locator(
        "input:not([type='hidden']):not([type='checkbox']):not([type='radio']), textarea"
    ).and_(container.get_by_placeholder(_HOW_KNOWN_LABEL_RE))
    if by_placeholder.count() > 0 and by_placeholder.first.is_visible():
        return by_placeholder.first
    return textbox.or_(by_placeholder).first


def _find_person_row(page: Page, person_name: str) -> Locator:
    main = page.locator("main#main")
    row = main.locator("tr").filter(has_text=person_name)
    if row.count() > 0 and row.first.is_visible():
        return row.first
    item = main.locator("[role='row'], li, article").filter(has_text=person_name)
    if item.count() > 0 and item.first.is_visible():
        return item.first
    anchor = main.get_by_text(person_name).first
    semantic = anchor.locator(
        "xpath=ancestor::*[@role='row' or @role='listitem' or self::tr or self::li or self::article][1]"
    )
    if semantic.count() > 0 and semantic.first.is_visible():
        return semantic.first
    best_cand: Locator | None = None
    best_score = -1
    best_text_len = -1
    for depth in (1, 2, 3, 4):
        cand = anchor.locator(f"xpath=ancestor::div[{depth}]")
        if cand.count() == 0:
            break
        info = cand.first.evaluate(
            """(el, name) => {
                const main = document.querySelector("main#main");
                if (!el || !main || el === main || el.closest("main#main") !== main) {
                    return { valid: false, stop: true, score: -1, textLen: 0 };
                }
                if (
                    el.querySelector(
                        "h1, nav, [role='tablist'], [role='search'], input:not([type='checkbox']), select"
                    )
                ) {
                    return { valid: false, stop: true, score: -1, textLen: 0 };
                }
                const personHrefs = new Set(
                    Array.from(el.querySelectorAll("a[href^='/people/']"))
                        .map((a) => (a.getAttribute("href") || "").split(/[?#]/)[0])
                        .filter(Boolean)
                );
                if (personHrefs.size > 1) {
                    return { valid: false, stop: true, score: -1, textLen: 0 };
                }
                if (personHrefs.size === 0) {
                    const cardLikeChildren = Array.from(el.children).filter((ch) => {
                        const ct = (ch.innerText || "").trim();
                        if (!ct) return false;
                        const chAction = Boolean(ch.querySelector("button, [role='button']"));
                        const chDollar = /\\$[\\d,]+/.test(ct);
                        const chBadge = /\\b(?:Hot|Warm|Cold|Archived|IBO|Apprentice)\\b/i.test(ct);
                        return (chAction && (chDollar || chBadge)) || (chDollar && chBadge);
                    });
                    if (cardLikeChildren.length > 1) {
                        return { valid: false, stop: true, score: -1, textLen: 0 };
                    }
                }
                const txt = (el.innerText || "").trim();
                const hasDollar = /\\$[\\d,]+/.test(txt);
                const hasAction = Boolean(el.querySelector("button, [role='button']"));
                const hasBadge = /\\b(?:Hot|Warm|Cold|Archived|IBO|Apprentice)\\b/i.test(txt);
                const valid = txt.length > name.length && (hasDollar || hasAction || hasBadge);
                const score = (hasDollar ? 4 : 0) + (hasAction ? 4 : 0) + (hasBadge ? 1 : 0);
                return { valid, stop: false, score, textLen: txt.length };
            }""",
            person_name,
        )
        if info["stop"]:
            break
        if info["valid"] and (
            info["score"] > best_score
            or (info["score"] == best_score and best_score < 4 and info["textLen"] > best_text_len)
        ):
            best_cand = cand.first
            best_score = int(info["score"])
            best_text_len = int(info["textLen"])
    if best_cand is not None:
        return best_cand
    return anchor.locator("xpath=ancestor::div[1]")


# ===========================================================================
# FEATURE F3 — Unified People List (/people) with LTV, Monthly Avg Spend &
#              Archived View (5 Tier 1 + 6 Tier 2, dual-mode supabase+local)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F3")
@pytest.mark.visual
def test_f3_t1_people_switches_contacts_and_team_healthy_and_sensitive(
    app_session: Callable[..., AppDriver],
) -> None:
    """Two-tier /people switches cleanly between Contacts and Team (IBOs) with <Sensitive> markers and zero errors."""
    driver = app_session("leader")
    driver.open_people()
    main = driver.page.locator("main#main")

    _select_people_segment(driver.page, "contacts")
    _wait_for_text_state(main, "Grace Lin", present=True)
    contacts_text = main.inner_text()
    assert "Dana Lee" in contacts_text
    assert "Anita Patel" not in contacts_text
    assert "product status" not in contacts_text.lower()
    driver.assert_healthy()
    driver.assert_sensitive(("name",), forbidden_raw_values=("Grace Lin", "Dana Lee"))

    _select_people_segment(driver.page, "team")
    _wait_for_text_state(main, "Anita Patel", present=True)
    team_text = main.inner_text()
    assert "Maria Reyes" in team_text
    assert "Jamal Brown" in team_text
    assert "Grace Lin" not in team_text
    assert "Dana Lee" not in team_text
    driver.assert_healthy()
    driver.assert_sensitive(("name",), forbidden_raw_values=("Maria Reyes", "Anita Patel"))
    assert_page_brand_neutral(driver.page)


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_t1_contacts_filters_and_url_sync(
    app_session: Callable[..., AppDriver],
) -> None:
    """Contacts exposes A/B/C tier, Hot/Warm/Cold heat, Customer status, and Recruiting status filters synced to URL."""
    driver = app_session("leader")
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    main = driver.page.locator("main#main")

    initial_text = main.inner_text()
    assert re.search(r"customer\s+status", initial_text, re.IGNORECASE), (
        "Expected 'Customer status' column/filter on /people Contacts"
    )
    assert re.search(r"recruiting\s+status", initial_text, re.IGNORECASE), (
        "Expected 'Recruiting status' column/filter on /people Contacts"
    )
    assert "product status" not in initial_text.lower(), (
        "Legacy 'product status' label must not appear on unified /people Contacts"
    )

    # Filter by A-list tier + Hot rating -> Mia Parker (A, hot) stays, Gabe Santos (B, cold) excluded
    _select_filter_option(
        driver.page,
        re.compile(r"(?:list|tier|closeness)", re.IGNORECASE),
        _A_TIER_OPTION_RE,
        direct_chip_re=re.compile(r"^A(?:\s*[-–]?\s*list)?(?:\s*\(\d+\)|\s+\d+)?$", re.IGNORECASE),
    )
    _select_filter_option(
        driver.page,
        re.compile(r"(?:heat|rating|warmth)", re.IGNORECASE),
        re.compile(r"^Hot(?:\s*\(\d+\)|\s+\d+)?$", re.IGNORECASE),
        direct_chip_re=re.compile(r"^Hot(?:\s*\(\d+\)|\s+\d+)?$", re.IGNORECASE),
    )

    _wait_for_text_state(main, "Gabe Santos", present=False)
    assert "Mia Parker" in main.inner_text()
    filtered_query = urlsplit(driver.page.url).query
    assert filtered_query != "", "Expected active tier/heat filters to sync into URL query params"

    # Reload preserves URL-synced filters and identical narrowed results
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    assert urlsplit(driver.page.url).query != ""
    _wait_for_text_state(driver.page.locator("main#main"), "Mia Parker", present=True)
    assert "Gabe Santos" not in driver.page.locator("main#main").inner_text()

    # Reset and verify Customer status filter updates URL and narrows to active customers
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    before_cust_url = driver.page.url
    _select_filter_option(
        driver.page,
        re.compile(r"customer\s+status", re.IGNORECASE),
        re.compile(
            r"^(?:First\s+sale|On\s+Ditto|Active\s+customer|Has\s+purchased|Paying)(?:\s*\(\d+\)|\s+\d+)?$",
            re.IGNORECASE,
        ),
    )
    _wait_for_text_state(driver.page.locator("main#main"), "Dana Lee", present=False)
    cust_text = driver.page.locator("main#main").inner_text()
    assert driver.page.url != before_cust_url
    assert ("Grace Lin" in cust_text) or ("Peter Vargas" in cust_text)

    # Reset and verify Recruiting status filter updates URL and narrows results
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    before_rec_url = driver.page.url
    _select_filter_option(
        driver.page,
        re.compile(r"recruiting\s+status", re.IGNORECASE),
        re.compile(
            r"^(?:Contact\s+made|First\s+meeting(?:\s*\(MG1\))?|First\s+plan(?:\s*\(Info\s+1\))?|"
            r"Not\s+now|Referral\s+source|In\s+pipeline)(?:\s*\(\d+\)|\s+\d+)?$",
            re.IGNORECASE,
        ),
    )
    _wait_for_text_state(driver.page.locator("main#main"), "Dana Lee", present=False)
    assert driver.page.url != before_rec_url

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_t1_contacts_ltv_and_monthly_avg_spend_columns_and_filter(
    app_session: Callable[..., AppDriver],
) -> None:
    """Contacts table displays accurate LTV & Monthly Avg Spend columns and filters paying vs zero-spend contacts."""
    driver = app_session("leader", viewport="desktop")
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    main = driver.page.locator("main#main")

    header_text = main.inner_text()
    assert _LTV_HEADER_RE.search(header_text), "Expected LTV / Lifetime value header on /people Contacts"
    assert _MONTHLY_AVG_HEADER_RE.search(header_text), (
        "Expected Monthly Avg Spend header on /people Contacts"
    )

    # Grace Lin (c1) has $89 + $42 = $131 exact LTV and a valid $-formatted monthly average
    search = _people_search_input(driver.page)
    search.fill("Grace Lin")
    _wait_for_text_state(main, "Grace Lin", present=True)
    grace_row_text = _find_person_row(driver.page, "Grace Lin").inner_text()
    assert "$131" in grace_row_text, f"Expected $131 LTV in Grace Lin row, got: {grace_row_text!r}"
    assert len(re.findall(r"\$[\d,]+(?:\.\d{2})?", grace_row_text)) >= 2, (
        f"Expected both LTV and Monthly Avg Spend dollar values in row: {grace_row_text!r}"
    )
    for bad_token in ("NaN", "undefined", "Infinity"):
        assert bad_token not in grace_row_text

    # Dana Lee (le-1-1) has zero sales -> clean $0 / dash without NaN/undefined
    search.fill("Dana Lee")
    _wait_for_text_state(main, "Dana Lee", present=True)
    dana_row_text = _find_person_row(driver.page, "Dana Lee").inner_text()
    assert ("$0" in dana_row_text) or ("—" in dana_row_text) or ("-" in dana_row_text)
    for bad_token in ("NaN", "undefined", "Infinity"):
        assert bad_token not in dana_row_text

    # Clear search and exercise LTV / spend filter so paying contacts remain and zero-spend Dana Lee is excluded
    search.fill("")
    _wait_for_text_state(main, "Grace Lin", present=True)

    ltv_input = main.get_by_label(re.compile(r"(?:min(?:imum)?\s+)?(?:LTV|lifetime|spend)", re.IGNORECASE))
    if ltv_input.count() > 0 and ltv_input.first.is_visible():
        tag = str(ltv_input.first.evaluate("el => el.tagName.toLowerCase()"))
        if tag == "input":
            ltv_input.first.fill("50")
            driver.page.wait_for_timeout(200)
        else:
            _select_filter_option(
                driver.page,
                re.compile(r"(?:LTV|lifetime|spend|avg)", re.IGNORECASE),
                _POSITIVE_LTV_OPTION_RE,
            )
    else:
        _select_filter_option(
            driver.page,
            re.compile(r"(?:LTV|lifetime|spend|avg)", re.IGNORECASE),
            _POSITIVE_LTV_OPTION_RE,
            direct_chip_re=re.compile(
                r"^(?:Has\s+(?:spend|purchased)|Paying|LTV\s*>\s*\$?0)(?:\s*\(\d+\)|\s+\d+)?$",
                re.IGNORECASE,
            ),
        )

    _wait_for_text_state(main, "Dana Lee", present=False)
    after_ltv_text = main.inner_text()
    assert ("Grace Lin" in after_ltv_text) or ("Omar Haddad" in after_ltv_text)
    assert urlsplit(driver.page.url).query != ""
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_t1_quick_add_contact_persists_without_joined_date(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Quick Add Contact creates a unified contact (A/B/C + heat + how_known, no Joined date) that survives reload."""
    driver = app_session("leader")
    contact_name = f"Quick Contact {unique_tag}"
    contact_email = f"{unique_tag}@example.com"

    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")

        def _cleanup_created_contact() -> None:
            rows = leader_sb.select(
                "people",
                columns="id",
                filters={"name": f"eq.{contact_name}"},
                raise_for_status=False,
            ).data
            for row in rows or []:
                leader_sb.delete(
                    "people",
                    filters={"id": f"eq.{row['id']}"},
                    raise_for_status=False,
                )

        driver.add_cleanup(_cleanup_created_contact)

    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    main = driver.page.locator("main#main")

    add_btn = main.get_by_role(
        "button",
        name=re.compile(r"(?:Add|New)\s+(?:contact|person)", re.IGNORECASE),
    ).first
    add_btn.wait_for(state="visible")
    add_btn.click()

    dlg = driver.dialog().first
    dlg.wait_for(state="visible")

    # If dialog has a Contact vs Team selector, ensure Contact is chosen
    contact_kind = dlg.get_by_role("radio", name=_CONTACT_KIND_RE).or_(
        dlg.get_by_role("button", name=_CONTACT_KIND_RE)
    )
    if contact_kind.count() > 0 and contact_kind.first.is_visible():
        contact_kind.first.click()

    # Manual "Joined" date field must be absent
    assert dlg.get_by_label(_JOINED_LABEL_RE).count() == 0, (
        "Add Contact dialog must not show a manual Joined date input"
    )

    dlg.get_by_label(re.compile(r"^Name\b", re.IGNORECASE)).first.fill(contact_name)
    email_input = dlg.get_by_label(re.compile(r"^Email\b", re.IGNORECASE))
    if email_input.count() > 0 and email_input.first.is_visible():
        email_input.first.fill(contact_email)

    how_known_input = _find_how_known_input(dlg)
    how_known_input.wait_for(state="visible")
    how_known_input.fill("Coffee shop")

    tier_ok = _select_form_choice(
        dlg,
        driver.page,
        button_re=_A_TIER_BUTTON_RE,
        field_re=re.compile(r"(?:list|tier|closeness)", re.IGNORECASE),
        option_re=_A_TIER_OPTION_RE,
    )
    heat_ok = _select_form_choice(
        dlg,
        driver.page,
        button_re=re.compile(r"^Hot(?:\b|$)", re.IGNORECASE),
        field_re=re.compile(r"(?:heat|rating|warmth)", re.IGNORECASE),
        option_re=re.compile(r"^Hot\b", re.IGNORECASE),
    )
    assert tier_ok, "Expected A/B/C list tier selector in Quick Add Contact dialog"
    assert heat_ok, "Expected Hot/Warm/Cold heat selector in Quick Add Contact dialog"

    dlg.get_by_role(
        "button",
        name=re.compile(r"^(?:Add(?:\s+(?:contact|person))?|Save|Create)$", re.IGNORECASE),
    ).last.click()
    dlg.wait_for(state="hidden", timeout=driver.config.default_timeout_ms)

    # Confirm visible immediately and wait for async Supabase write-through before reloading
    _people_search_input(driver.page).fill(unique_tag)
    _wait_for_text_state(main, contact_name, present=True)
    row_text = _find_person_row(driver.page, contact_name).inner_text()
    assert re.search(r"\bHot\b", row_text, re.IGNORECASE)

    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")
        db_deadline = time.monotonic() + 8.0
        committed_rows: list[dict[str, Any]] = []
        while time.monotonic() < db_deadline:
            resp = leader_sb.select(
                "people",
                columns="id,list_tier,rating,how_known",
                filters={"name": f"eq.{contact_name}"},
            )
            committed_rows = resp.data or []
            if (
                len(committed_rows) == 1
                and committed_rows[0].get("list_tier") == "A"
                and committed_rows[0].get("rating") == "hot"
                and committed_rows[0].get("how_known") == "Coffee shop"
            ):
                break
            driver.page.wait_for_timeout(150)
        assert (
            len(committed_rows) == 1
            and committed_rows[0].get("list_tier") == "A"
            and committed_rows[0].get("rating") == "hot"
            and committed_rows[0].get("how_known") == "Coffee shop"
        ), (
            f"Quick Add Contact {contact_name!r} did not commit expected fields to Supabase before reload; "
            f"got {committed_rows!r}"
        )

    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _select_people_segment(driver.page, "contacts")
    _people_search_input(driver.page).fill(unique_tag)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)

    # Open the created contact profile to confirm A-list, Hot, and how_known persisted cleanly
    contact_link = driver.page.locator("main#main").get_by_role(
        "link", name=re.compile(re.escape(contact_name))
    ).first
    contact_link.wait_for(state="visible")
    contact_link.click()
    driver.wait_app_ready()
    profile_main = driver.page.locator("main#main")
    profile_main.get_by_role("heading", level=1).first.wait_for(state="visible")
    assert contact_name in profile_main.get_by_role("heading", level=1).first.inner_text()
    profile_parts = [profile_main.inner_text()]
    if _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE)):
        profile_parts.append(profile_main.inner_text())
    profile_combined = "\n".join(profile_parts)
    assert _A_TIER_DISPLAY_RE.search(profile_combined), (
        f"Expected A-list tier to persist on created contact profile: {profile_combined[:400]!r}"
    )
    assert re.search(r"\bHot\b", profile_combined, re.IGNORECASE), (
        f"Expected Hot heat rating to persist on created contact profile: {profile_combined[:400]!r}"
    )
    assert "Coffee shop" in profile_combined, (
        f"Expected how_known='Coffee shop' to persist on created contact profile: {profile_combined[:400]!r}"
    )

    if e2e_config.mode == "supabase":
        rows = supabase_client.as_persona("leader").select(
            "people",
            columns="list_tier,rating,how_known",
            filters={"name": f"eq.{contact_name}"},
        ).data
        assert len(rows or []) == 1, f"Expected 1 created contact row, got: {rows!r}"
        assert rows[0]["list_tier"] == "A"
        assert rows[0]["rating"] == "hot"
        assert rows[0]["how_known"] == "Coffee shop"

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_t1_archived_filter_hides_from_active_and_restores_contact(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Archived contacts are hidden from active Contacts by default and restorable from the Archived view (A5)."""
    driver = app_session("leader")

    sb_sess: SupabaseSession | None = None
    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")
        sb_sess = leader_sb
        cid = f"{unique_tag}-f3arch"
        contact_name = f"Filter Target {unique_tag}"
        leader_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=contact_name,
                owner_id="1",
                biz_class="contact",
                list_tier="B",
                rating="warm",
                how_known="Book club",
            ),
        )
        driver.add_cleanup(
            lambda: leader_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
    else:
        cid = "le-1-1"
        contact_name = "Dana Lee"

    # 1. Confirm contact appears in default active Contacts
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    main = driver.page.locator("main#main")
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(main, contact_name, present=True)

    # 2. Archive contact via row action if available, otherwise via its profile
    row = _find_person_row(driver.page, contact_name)
    row_archive_btn = row.get_by_role("button", name=_ARCHIVE_ACTION_RE)
    if row_archive_btn.count() > 0 and row_archive_btn.first.is_visible():
        row_archive_btn.first.click()
        _confirm_optional_dialog(driver, _ARCHIVE_CONFIRM_RE)
    else:
        driver.open_person(cid)
        _trigger_profile_action(driver, _ARCHIVE_ACTION_RE, _ARCHIVE_CONFIRM_RE)
        _wait_for_archive_mutation_settled(driver, cid, archived=True, sb_session=sb_sess)
        driver.open_people(seg="contacts")
        _select_people_segment(driver.page, "contacts")

    # 3. Excluded from active Contacts by default
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=False)

    # 4. Visible in Archived view with Restore control
    _set_people_archived_view(driver.page, show_archived=True)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)
    archived_row = _find_person_row(driver.page, contact_name)

    restore_btn = archived_row.get_by_role("button", name=_RESTORE_ACTION_RE)
    if restore_btn.count() > 0 and restore_btn.first.is_visible():
        restore_btn.first.click()
    else:
        row_menu = archived_row.get_by_role(
            "button", name=re.compile(r"(?:More|Actions|\.\.\.)", re.IGNORECASE)
        ).first
        row_menu.wait_for(state="visible")
        row_menu.click()
        restore_item = driver.page.get_by_role("menuitem", name=_RESTORE_ACTION_RE).first
        restore_item.wait_for(state="visible")
        restore_item.click()

    _confirm_optional_dialog(driver, _RESTORE_CONFIRM_RE)

    # Wait for async Restore mutation to settle before switching views
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        body_now = driver.page.locator("main#main").inner_text()
        if contact_name not in body_now:
            break
        cur_row = _find_person_row(driver.page, contact_name)
        if cur_row.get_by_role("button", name=_RESTORE_ACTION_RE).count() == 0:
            break
        driver.page.wait_for_timeout(150)
    if sb_sess is not None:
        assert _wait_for_db_archived_state(
            sb_sess, cid, archived=False, deadline=time.monotonic() + 8.0, page=driver.page
        ), (
            f"Restored contact {cid!r} did not clear people.archived_at in Supabase before timeout."
        )

    # 5. Switch back to active Contacts -> restored contact appears again
    _set_people_archived_view(driver.page, show_archived=False)
    _people_search_input(driver.page).fill(contact_name)
    _wait_for_text_state(driver.page.locator("main#main"), contact_name, present=True)
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f3_t2_empty_state_search_and_clear_filters(
    app_session: Callable[..., AppDriver],
    unique_tag: str,
) -> None:
    """Zero-match search on /people renders a clean empty state and Clear/Reset restores contacts."""
    driver = app_session("leader")
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    main = driver.page.locator("main#main")

    search = _people_search_input(driver.page)
    search.fill(f"zzz-no-match-{unique_tag}")
    _wait_for_text_state(main, "Grace Lin", present=False)

    empty_text = main.inner_text()
    assert re.search(
        r"no\s+(?:one|contacts?|people|results?)\s+(?:match|found)|nothing\s+matches",
        empty_text,
        re.IGNORECASE,
    ), f"Expected empty state copy on /people, got: {empty_text[:300]!r}"

    clear_btn = main.get_by_role(
        "button", name=re.compile(r"^(?:Clear|Reset)(?:\s+(?:all|filters?|search))?$", re.IGNORECASE)
    )
    if clear_btn.count() > 0 and clear_btn.first.is_visible():
        clear_btn.first.click()
    else:
        search.fill("")

    _wait_for_text_state(main, "Grace Lin", present=True)
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f3_t2_malformed_url_query_params_normalize_safely(
    app_session: Callable[..., AppDriver],
) -> None:
    """Malformed /people URL query params normalize safely with zero crash, console error, or overflow."""
    driver = app_session("leader")
    # Navigate directly via page.goto because AppDriver.url() strips empty-string values.
    malformed_url = (
        f"{driver.config.base_url}/people"
        "?seg=invalid_seg&tier=Z,99&rating=boiling&stage=bogus"
        "&sort=nonexistent&archived=maybe&ltv=NaN&minLtv=-999&empty=&extra=junk"
    )
    driver.page.goto(malformed_url, wait_until="domcontentloaded")
    driver.wait_app_ready()

    main = driver.page.locator("main#main")
    body = main.inner_text()
    assert "Something went wrong" not in body
    assert "Unexpected Application Error" not in body
    assert "NaN" not in body

    # Switching segments works normally after landing on malformed params
    _select_people_segment(driver.page, "contacts")
    _wait_for_text_state(main, "Grace Lin", present=True)
    _select_people_segment(driver.page, "team")
    _wait_for_text_state(main, "Anita Patel", present=True)
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f3_t2_new_apprentice_sees_contacts_only_without_team_tab(
    app_session: Callable[..., AppDriver],
) -> None:
    """new_apprentice ("700") gets Contacts-only /people without the Team (IBOs) tab unlocked."""
    driver = app_session("new_apprentice")
    driver.open_people()
    main = driver.page.locator("main#main")
    body = main.inner_text()

    assert not re.search(
        r"unlocks\s+when\s+you\s+sponsor|opens\s+when\s+you\s+register", body, re.IGNORECASE
    )
    assert _people_segment_control(driver.page, "team").count() == 0, (
        "new_apprentice must not see the Team (IBOs) tab on /people"
    )
    assert "Lena Duarte" in body
    assert "Dana Lewis" in body
    for team_name in ("Maria Reyes", "Anita Patel", "Jamal Brown"):
        assert team_name not in body

    driver.assert_healthy()
    driver.assert_sensitive(("name",), forbidden_raw_values=("Lena Duarte", "Dana Lewis"))


@pytest.mark.tier2
@pytest.mark.feature("F3")
def test_f3_t2_own_tags_never_visible_on_own_row(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """A viewer's own tags are never shown on their own row, search matches, or profile (visibleTags rule)."""
    driver = app_session("leader")
    secret_tag = f"own-row-tag-{unique_tag}"

    if e2e_config.mode == "supabase":
        deputy_sb = supabase_client.as_persona("deputy")
        orig_rows = deputy_sb.select("people", columns="tags", filters={"id": "eq.1"}).data
        orig_tags = list((orig_rows[0].get("tags") if orig_rows else None) or [])
        driver.add_cleanup(
            lambda: deputy_sb.update(
                "people",
                {"tags": orig_tags},
                filters={"id": "eq.1"},
                raise_for_status=False,
            )
        )
        upd = deputy_sb.update(
            "people",
            {"tags": [*orig_tags, secret_tag]},
            filters={"id": "eq.1"},
        )
        assert len(upd.data or []) == 1, (
            f"Expected deputy tag update on Maria ('1') to affect 1 row, got: {upd.data!r}"
        )

    driver.open_people(seg="team")
    _select_people_segment(driver.page, "team")
    main = driver.page.locator("main#main")

    search = _people_search_input(driver.page)
    search.fill("Maria Reyes")
    _wait_for_text_state(main, "Maria Reyes", present=True)
    maria_row = _find_person_row(driver.page, "Maria Reyes")
    maria_row_text = maria_row.inner_text()
    assert maria_row.locator("[data-tag]").count() == 0, (
        "Own row on /people Team must never render tag chips"
    )
    assert re.search(r"\bleader\b", maria_row_text, re.IGNORECASE) is None, (
        f"Own seeded tag 'leader' leaked onto Maria's row: {maria_row_text!r}"
    )

    if e2e_config.mode == "supabase":
        assert secret_tag not in maria_row_text
        assert secret_tag not in main.inner_text()

        search.fill(secret_tag)
        _wait_for_text_state(main, "Maria Reyes", present=False)
    else:
        # In local mode, Maria's seeded tags=["leader"] must NOT match Team search
        search.fill("leader")
        _wait_for_text_state(main, "Maria Reyes", present=False)

    # Also verify /people/1 never renders a Tags section, tag chips, input, or own tag values
    driver.open_person("1")
    profile_main = driver.page.locator("main#main")
    profile_text = profile_main.inner_text()
    assert profile_main.get_by_role("heading", name=re.compile(r"^Tags$", re.IGNORECASE)).count() == 0
    assert profile_main.get_by_label(re.compile(r"^Tags?$", re.IGNORECASE)).count() == 0
    assert profile_main.locator("[data-tag]").count() == 0
    # Word-boundary \bleader\b avoids false-matching "Fall Leadership Weekend" in EventsCard
    assert re.search(r"\bleader\b", profile_text, re.IGNORECASE) is None, (
        f"Own seeded tag 'leader' leaked onto /people/1: {profile_text[:400]!r}"
    )
    if e2e_config.mode == "supabase":
        assert secret_tag not in profile_text

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F3")
@pytest.mark.mobile
@pytest.mark.visual
def test_f3_t2_mobile_card_view_zero_overflow_and_sensitive(
    app_session: Callable[..., AppDriver],
) -> None:
    """Mobile 375x812 /people card view has zero horizontal overflow, zero console errors, and intact <Sensitive>."""
    driver = app_session("leader", viewport="mobile")
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")
    _wait_for_text_state(driver.page.locator("main#main"), "Grace Lin", present=True)
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(("name",), forbidden_raw_values=("Grace Lin", "Dana Lee"))

    _select_people_segment(driver.page, "team")
    _wait_for_text_state(driver.page.locator("main#main"), "Anita Patel", present=True)
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(("name",), forbidden_raw_values=("Maria Reyes", "Anita Patel"))


@pytest.mark.tier2
@pytest.mark.feature("F3")
@pytest.mark.visual
def test_f3_t2_light_dark_glass_themes_use_css_tokens(
    app_session: Callable[..., AppDriver],
) -> None:
    """Light, dark, and glass themes on /people resolve CSS custom properties cleanly with zero overflow."""
    driver = app_session("leader")
    driver.open_people(seg="contacts")
    _select_people_segment(driver.page, "contacts")

    surfaces: dict[str, str] = {}
    for theme, glass in (("light", False), ("dark", False), ("light", True), ("dark", True)):
        driver.set_theme(theme, glass=glass)
        state = driver.page.evaluate(
            """() => {
                const root = document.documentElement;
                const cs = getComputedStyle(root);
                return {
                    glass: root.dataset.glass,
                    surface: cs.getPropertyValue("--surface").trim(),
                    fg: cs.getPropertyValue("--fg").trim(),
                    line: cs.getPropertyValue("--line").trim(),
                    glassTint: cs.getPropertyValue("--glass-tint").trim(),
                };
            }"""
        )
        assert state["glass"] == ("on" if glass else "off")
        assert state["surface"]
        assert state["fg"]
        assert state["line"]
        assert state["glassTint"]
        if not glass:
            surfaces[theme] = state["surface"]
        driver.assert_healthy(check_overflow=True)

    assert surfaces["light"] != surfaces["dark"]


# ===========================================================================
# FEATURE F4 — Unified Person Profile (/people/$id)
#              (5 Tier 1 + 5 Tier 2, dual-mode supabase+local)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_t1_unified_contact_profile_merges_customer_and_recruiting_without_joined_date(
    app_session: Callable[..., AppDriver],
) -> None:
    """Contact profile /people/c1 unifies Customer (purchases/LTV/avg spend) and Recruiting data with no Joined date."""
    driver = app_session("leader")
    driver.open_person("c1")
    main = driver.page.locator("main#main")

    heading = main.get_by_role("heading", level=1).first
    heading.wait_for(state="visible")
    assert "Grace Lin" in heading.inner_text()

    # Breadcrumb points to /people (not legacy /customers)
    people_link = main.locator("a[href^='/people']").first
    assert people_link.is_visible()
    assert main.locator("a[href='/customers']").count() == 0

    overview_text = main.inner_text()
    assert "product status" not in overview_text.lower()

    # Collect text across Overview + any Customer/Purchases/Pipeline/Tasks/Activity/Events/Details tabs
    combined_parts: list[str] = [overview_text]
    for tab_pat in (
        _PURCHASES_TAB_RE,
        re.compile(r"^(?:Pipeline|Recruiting)$", re.IGNORECASE),
        re.compile(r"^(?:Tasks|Notes)$", re.IGNORECASE),
        re.compile(r"^Activity$", re.IGNORECASE),
        re.compile(r"^Events$", re.IGNORECASE),
        re.compile(r"^Details$", re.IGNORECASE),
    ):
        if _open_profile_tab(driver.page, tab_pat):
            combined_parts.append(main.inner_text())

    combined = "\n".join(combined_parts)
    assert "product status" not in combined.lower()
    assert "Nutrilite Double X" in combined
    assert "XS Energy" in combined
    # (a) LTV ($131) AND Monthly Avg Spend metric independently
    assert "$131" in combined, f"Expected $131 LTV on /people/c1, got: {combined[:400]!r}"
    assert _MONTHLY_AVG_HEADER_RE.search(combined) or re.search(
        r"\$[\d,]+(?:\.\d{2})?\s*/\s*mo(?:nth)?\b", combined, re.IGNORECASE
    ), f"Expected Monthly Avg Spend metric on /people/c1, got: {combined[:400]!r}"
    # (b) A-list tier without matching arbitrary standalone "A"
    assert _A_TIER_DISPLAY_RE.search(combined), (
        f"Expected A-list tier on /people/c1, got: {combined[:400]!r}"
    )
    # (c) Customer status AND Recruiting status independently (never OR'd with Notes/Events)
    assert re.search(
        r"\b(?:First\s+sale|Customer\s+status|Customer\s+pipeline)\b", combined, re.IGNORECASE
    ), f"Expected Customer status on /people/c1, got: {combined[:400]!r}"
    assert re.search(
        r"\b(?:Recruiting\s+status|Recruiting\s+pipeline|Recruiting)\b", combined, re.IGNORECASE
    ), f"Expected Recruiting status/section on /people/c1, got: {combined[:400]!r}"
    # (d) Dual-board tasks/notes, referrals, check-ins/activity, and events independently
    assert re.search(r"\b(?:Tasks?|Notes?|Offer\s+Ditto)\b", combined, re.IGNORECASE), (
        "Expected tasks/notes section on unified Contact profile"
    )
    assert re.search(r"\bReferrals?\b|Referred\s+by\b", combined, re.IGNORECASE), (
        "Expected Referrals section on unified Contact profile"
    )
    assert re.search(r"\b(?:Check[- ]?ins?|Last\s+contact|Activity)\b", combined, re.IGNORECASE), (
        "Expected Check-ins/Activity section on unified Contact profile"
    )
    assert re.search(r"\bEvents?\b", combined, re.IGNORECASE), (
        "Expected Events section on unified Contact profile"
    )

    # Details edit mode must NOT show a manual Joined date input
    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    edit_btn = main.get_by_role("button", name=re.compile(r"^Edit(?:\s+details)?$", re.IGNORECASE))
    if edit_btn.count() > 0 and edit_btn.first.is_visible():
        edit_btn.first.click()
        driver.page.wait_for_timeout(150)
        assert main.get_by_label(_JOINED_LABEL_RE).count() == 0, (
            "Details edit form must not show a manual Joined date input"
        )
        cancel_btn = main.get_by_role("button", name=re.compile(r"^Cancel$", re.IGNORECASE))
        if cancel_btn.count() > 0 and cancel_btn.first.is_visible():
            cancel_btn.first.click()
    else:
        assert main.get_by_label(_JOINED_LABEL_RE).count() == 0

    # (e) Verify concrete Heat rating on a rated seeded contact (/people/le-1-4 Mia Parker: A + Hot + Church)
    driver.open_person("le-1-4")
    mia_main = driver.page.locator("main#main")
    mia_main.get_by_role("heading", level=1).first.wait_for(state="visible")
    assert "Mia Parker" in mia_main.get_by_role("heading", level=1).first.inner_text()
    mia_parts = [mia_main.inner_text()]
    hot_ctrl = mia_main.get_by_role("button", name=re.compile(r"^Hot$", re.IGNORECASE)).or_(
        mia_main.get_by_role("radio", name=re.compile(r"^Hot$", re.IGNORECASE))
    )
    cold_ctrl = mia_main.get_by_role("button", name=re.compile(r"^Cold$", re.IGNORECASE)).or_(
        mia_main.get_by_role("radio", name=re.compile(r"^Cold$", re.IGNORECASE))
    )
    if hot_ctrl.count() > 0 and cold_ctrl.count() > 0 and hot_ctrl.first.is_visible():
        assert _is_control_active(hot_ctrl.first), (
            "Expected 'Hot' heat control to be active on Mia Parker's profile"
        )
    if _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE)):
        mia_parts.append(mia_main.inner_text())
    mia_combined = "\n".join(mia_parts)
    assert _A_TIER_DISPLAY_RE.search(mia_combined), (
        f"Expected A-list tier on Mia Parker profile: {mia_combined[:400]!r}"
    )
    assert re.search(r"\bHot\b", mia_combined, re.IGNORECASE), (
        f"Expected Hot heat rating on Mia Parker profile: {mia_combined[:400]!r}"
    )
    assert "Church" in mia_combined, (
        f"Expected how_known='Church' on Mia Parker profile: {mia_combined[:400]!r}"
    )

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_t1_edit_tier_heat_and_how_known_persists_across_reload(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Editing A/B/C tier, heat rating, and how_known on a Contact profile persists across hard reload."""
    driver = app_session("leader")
    updated_how_known = f"Neighborhood event {unique_tag}"

    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")
        cid = f"{unique_tag}-f4edit"
        leader_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Editable Contact {unique_tag}",
                owner_id="1",
                biz_class="contact",
                list_tier="C",
                rating="cold",
                how_known="Gym",
            ),
        )
        driver.add_cleanup(
            lambda: leader_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
    else:
        cid = "le-1-1"

    driver.open_person(cid)
    main = driver.page.locator("main#main")

    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    edit_btn = main.get_by_role("button", name=re.compile(r"^Edit(?:\s+details)?$", re.IGNORECASE))
    if edit_btn.count() > 0 and edit_btn.first.is_visible():
        edit_btn.first.click()
        driver.page.wait_for_timeout(150)

    tier_set = _select_form_choice(
        main,
        driver.page,
        button_re=_A_TIER_BUTTON_RE,
        field_re=re.compile(r"(?:list|tier|closeness)", re.IGNORECASE),
        option_re=_A_TIER_OPTION_RE,
    )
    heat_set = _select_form_choice(
        main,
        driver.page,
        button_re=re.compile(r"^Hot(?:\b|$)", re.IGNORECASE),
        field_re=re.compile(r"(?:heat|rating|warmth)", re.IGNORECASE),
        option_re=re.compile(r"^Hot\b", re.IGNORECASE),
    )

    how_known_input = _find_how_known_input(main)
    how_known_input.wait_for(state="visible")
    how_known_input.fill(updated_how_known)

    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    save_btn = main.get_by_role("button", name=re.compile(r"^Save(?:\s+changes)?$", re.IGNORECASE)).first
    save_btn.wait_for(state="visible")
    save_btn.click()
    try:
        save_btn.wait_for(state="hidden", timeout=5_000)
    except PlaywrightTimeoutError:
        driver.page.wait_for_timeout(400)

    # If tier or heat is edited inline on Overview instead of inside Details form, set them there
    if not tier_set or not heat_set:
        _open_profile_tab(driver.page, re.compile(r"^Overview$", re.IGNORECASE))
        if not tier_set:
            tier_set = _select_form_choice(
                main,
                driver.page,
                button_re=_A_TIER_BUTTON_RE,
                field_re=re.compile(r"(?:list|tier|closeness)", re.IGNORECASE),
                option_re=_A_TIER_OPTION_RE,
            )
        if not heat_set:
            heat_set = _select_form_choice(
                main,
                driver.page,
                button_re=re.compile(r"^Hot(?:\b|$)", re.IGNORECASE),
                field_re=re.compile(r"(?:heat|rating|warmth)", re.IGNORECASE),
                option_re=re.compile(r"^Hot\b", re.IGNORECASE),
            )
        driver.page.wait_for_timeout(400)

    assert tier_set, "Expected editable A/B/C list tier control on Contact profile"
    assert heat_set, "Expected editable Hot/Warm/Cold rating control on Contact profile"

    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")
        db_deadline = time.monotonic() + 8.0
        committed_row: dict[str, Any] = {}
        while time.monotonic() < db_deadline:
            resp = leader_sb.select(
                "people",
                columns="list_tier,rating,how_known",
                filters={"id": f"eq.{cid}"},
            )
            rows = resp.data or []
            if rows:
                committed_row = rows[0]
                if (
                    committed_row.get("list_tier") == "A"
                    and committed_row.get("rating") == "hot"
                    and committed_row.get("how_known") == updated_how_known
                ):
                    break
            driver.page.wait_for_timeout(150)
        assert (
            committed_row.get("list_tier") == "A"
            and committed_row.get("rating") == "hot"
            and committed_row.get("how_known") == updated_how_known
        ), (
            f"Edited contact fields for {cid!r} did not commit to Supabase before reload; "
            f"last row={committed_row!r}"
        )

    # Hard reload and confirm all 3 edited fields persist
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    after_parts: list[str] = [driver.page.locator("main#main").inner_text()]
    if _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE)):
        after_parts.append(driver.page.locator("main#main").inner_text())
    after_combined = "\n".join(after_parts)

    assert updated_how_known in after_combined
    assert re.search(r"\bHot\b", after_combined, re.IGNORECASE)
    assert _A_TIER_DISPLAY_RE.search(after_combined), (
        f"Expected A-list tier to persist after reload: {after_combined[:400]!r}"
    )

    if e2e_config.mode == "supabase":
        row = supabase_client.as_persona("leader").select(
            "people",
            columns="list_tier,rating,how_known",
            filters={"id": f"eq.{cid}"},
        ).data[0]
        assert row["list_tier"] == "A"
        assert row["rating"] == "hot"
        assert row["how_known"] == updated_how_known

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_t1_archive_and_restore_on_contact_profile_preserves_sales_and_pv(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Archiving and restoring directly on /people/$id preserves historical sales and owner Growth Path PV."""
    # In local mode, use new_apprentice ("700") + c11 ("Lena Duarte", sg1 = 60 PV via thisMonthAgo(7)
    # clamped to day 1 of the current month) so PV preservation is non-vacuous even on calendar days 1-5.
    sb_sess: SupabaseSession | None = None
    if e2e_config.mode == "supabase":
        driver = app_session("leader")
        owner_id = "1"
        leader_sb = supabase_client.as_persona("leader")
        sb_sess = leader_sb
        cid = f"{unique_tag}-f4arch"
        sid = f"{unique_tag}-f4sale"
        expected_product = f"Vitality Pack {unique_tag}"
        leader_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=f"Profile Target {unique_tag}",
                owner_id=owner_id,
                biz_class="customer",
                list_tier="A",
                rating="warm",
            ),
        )
        # LIFO cleanup: sales deletes first, then people deletes last
        driver.add_cleanup(
            lambda: leader_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
        leader_sb.insert(
            "sales",
            {
                "id": sid,
                "workspace_id": WORKSPACE_ID,
                "customer_id": cid,
                "product": expected_product,
                "date": date.today().isoformat(),
                "amount": 125.00,
                "pv": 45.00,
            },
        )
        driver.add_cleanup(
            lambda: leader_sb.delete("sales", filters={"id": f"eq.{sid}"}, raise_for_status=False)
        )
    else:
        driver = app_session("new_apprentice")
        owner_id = "700"
        cid = "c11"
        sid = "sg1"
        expected_product = "Nutrilite Double X"

    driver.open_person(owner_id)
    baseline_pv = _read_growth_path_monthly_pv(driver.page)
    assert baseline_pv >= 45, (
        f"Expected non-zero monthly PV (>= 45) for owner {owner_id!r}, got {baseline_pv}"
    )

    driver.open_person(cid)
    _wait_for_profile_product(driver.page, expected_product)
    _trigger_profile_action(driver, _ARCHIVE_ACTION_RE, _ARCHIVE_CONFIRM_RE)
    _wait_for_archive_mutation_settled(driver, cid, archived=True, sb_session=sb_sess)

    # Re-open archived contact profile: Archived badge/banner + Restore available + historical purchase intact
    driver.open_person(cid)
    _assert_profile_archived_state(driver.page, archived=True)
    _wait_for_profile_product(driver.page, expected_product)

    # Owner's monthly Growth Path PV is unchanged
    driver.open_person(owner_id)
    assert _read_growth_path_monthly_pv(driver.page) == baseline_pv

    # Restore directly on profile -> Archived indicator clears (scoped away from activity log)
    driver.open_person(cid)
    _trigger_profile_action(driver, _RESTORE_ACTION_RE, _RESTORE_CONFIRM_RE)
    _wait_for_archive_mutation_settled(driver, cid, archived=False, sb_session=sb_sess)
    driver.open_person(cid)
    _assert_profile_archived_state(driver.page, archived=False)

    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")
        p_row = leader_sb.select(
            "people", columns="archived_at,archived_by", filters={"id": f"eq.{cid}"}
        ).data[0]
        assert p_row["archived_at"] is None
        assert p_row["archived_by"] is None
        s_row = leader_sb.select("sales", columns="id,pv", filters={"id": f"eq.{sid}"}).data[0]
        assert float(s_row["pv"]) == 45.0

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_t1_team_ibo_profile_retains_growth_signin_stats_without_archive(
    app_session: Callable[..., AppDriver],
) -> None:
    """Tier-1 Team IBO profiles keep Growth Path, Sign-in card, and Stats access, with zero Archive action."""
    driver = app_session("leader")

    # Downline Team IBO without a seeded login (/people/3 David Chen -> SignInCard renders after invite hydration)
    driver.open_person("3")
    main = driver.page.locator("main#main")
    sign_in_heading = main.get_by_role("heading", name=re.compile(r"^Sign-in$", re.IGNORECASE)).first
    sign_in_heading.wait_for(state="visible")
    david_text = main.inner_text()
    assert re.search(r"growth\s+path", david_text, re.IGNORECASE)
    assert re.search(r"no\s+sign-in\s+yet|invite|app\s+access", david_text, re.IGNORECASE)
    assert main.get_by_role("button", name=_ARCHIVE_ACTION_RE).count() == 0

    more_btn = main.get_by_role("button", name=_MORE_ACTIONS_RE)
    if more_btn.count() > 0 and more_btn.first.is_visible():
        more_btn.first.click()
        assert driver.page.get_by_role("menuitem", name=_ARCHIVE_ACTION_RE).count() == 0
        driver.page.keyboard.press("Escape")

    # Own Team IBO profile (/people/1 Maria Reyes)
    driver.open_person("1")
    own_text = main.inner_text()
    assert re.search(r"your\s+growth\s+path|growth\s+path", own_text, re.IGNORECASE)
    assert main.get_by_role("button", name=_ARCHIVE_ACTION_RE).count() == 0

    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    details_text = main.inner_text()
    assert re.search(r"stats|sharing|pipeline\s+numbers", details_text, re.IGNORECASE)

    more_own = main.get_by_role("button", name=_MORE_ACTIONS_RE)
    if more_own.count() > 0 and more_own.first.is_visible():
        more_own.first.click()
        assert driver.page.get_by_role("menuitem", name=_ARCHIVE_ACTION_RE).count() == 0
        driver.page.keyboard.press("Escape")

    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F4")
@pytest.mark.visual
def test_f4_t1_profile_sensitive_pii_markers_cover_all_fields(
    app_session: Callable[..., AppDriver],
) -> None:
    """Profile pages wrap name, phone, email, address, note, and ID numbers in valid [data-sensitive] markers."""
    driver = app_session("leader")

    # 1. Contact profile /people/c1 (Grace Lin)
    grace_pii = ("Grace Lin", "grace@example.com", "Dallas, TX")
    driver.open_person("c1")
    driver.assert_sensitive(("name",), forbidden_raw_values=grace_pii)
    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    driver.assert_sensitive(("name", "email", "address"), forbidden_raw_values=grace_pii)

    # 2. Team IBO profile /people/2 (Anita Patel — check BOTH raw and displayPhone() formatted phone)
    anita_pii = (
        "Anita Patel",
        "512-555-0102",
        "(512) 555-0102",
        "anita@example.com",
        "Austin, TX",
        "IBO-1002",
        "LTD-501",
    )
    driver.open_person("2")
    driver.assert_sensitive(("name",), forbidden_raw_values=anita_pii)
    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    driver.assert_sensitive(
        ("name", "phone", "address", "id-number"),
        forbidden_raw_values=anita_pii,
    )

    # 3. Admin Tester /people/800 (contains seeded note + IBO#)
    admin_pii = (
        "Admin Tester",
        "Test account for trying features",
        "IBO-1800",
    )
    driver.open_person("800")
    driver.assert_sensitive(("name",), forbidden_raw_values=admin_pii)
    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    driver.assert_sensitive(
        ("name", "note", "id-number"),
        forbidden_raw_values=admin_pii,
    )

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f4_t2_nonexistent_and_crossline_profile_safe_not_found(
    app_session: Callable[..., AppDriver],
) -> None:
    """Non-existent and crossline /people/$id routes render safe not-found UI with zero leaked data."""
    driver = app_session("ibo")
    main = driver.page.locator("main#main")

    # Non-existent ID
    driver.open_person("nonexistent-e2e-person-999999")
    not_found_text = main.inner_text()
    assert re.search(r"person\s+not\s+found|not\s+found", not_found_text, re.IGNORECASE)
    assert main.get_by_role("link", name=re.compile(r"Back\s+to\s+People|People", re.IGNORECASE)).first.is_visible()

    # Crossline Team IBO ("3" David Chen)
    driver.open_person("3")
    cross_team_text = main.inner_text()
    assert re.search(r"person\s+not\s+found|not\s+found", cross_team_text, re.IGNORECASE)
    for secret in ("David Chen", "Houston, TX", "IBO-1003"):
        assert secret not in cross_team_text
        assert secret not in driver.page.title()

    # Crossline Contact ("c7" Dana Pratt)
    driver.open_person("c7")
    cross_contact_text = main.inner_text()
    assert re.search(r"person\s+not\s+found|not\s+found", cross_contact_text, re.IGNORECASE)
    for secret in ("Dana Pratt", "Houston, TX"):
        assert secret not in cross_contact_text
        assert secret not in driver.page.title()

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f4_t2_own_profile_hides_own_tags(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Viewing one's own profile (/people/1) never displays a Tags section, tag input, or own tag values."""
    driver = app_session("leader")
    secret_tag = f"own-profile-tag-{unique_tag}"

    if e2e_config.mode == "supabase":
        deputy_sb = supabase_client.as_persona("deputy")
        orig_rows = deputy_sb.select("people", columns="tags", filters={"id": "eq.1"}).data
        orig_tags = list((orig_rows[0].get("tags") if orig_rows else None) or [])
        driver.add_cleanup(
            lambda: deputy_sb.update(
                "people",
                {"tags": orig_tags},
                filters={"id": "eq.1"},
                raise_for_status=False,
            )
        )
        upd = deputy_sb.update(
            "people",
            {"tags": [*orig_tags, secret_tag]},
            filters={"id": "eq.1"},
        )
        assert len(upd.data or []) == 1, (
            f"Expected deputy tag update on Maria ('1') to affect 1 row, got: {upd.data!r}"
        )

    driver.open_person("1")
    main = driver.page.locator("main#main")

    # Overview: no Tags heading, tag chips, or own tag values (word-boundary avoids "Fall Leadership Weekend")
    overview_text = main.inner_text()
    assert main.get_by_role("heading", name=re.compile(r"^Tags$", re.IGNORECASE)).count() == 0
    assert main.locator("[data-tag]").count() == 0
    assert re.search(r"\bleader\b", overview_text, re.IGNORECASE) is None, (
        f"Own seeded tag 'leader' leaked on /people/1 Overview: {overview_text[:400]!r}"
    )
    if e2e_config.mode == "supabase":
        assert secret_tag not in overview_text

    # Details tab (view + edit): no Tags heading, tag chips, input, or own tag values
    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    details_text = main.inner_text()
    assert main.get_by_role("heading", name=re.compile(r"^Tags$", re.IGNORECASE)).count() == 0
    assert main.get_by_label(re.compile(r"^Tags?$", re.IGNORECASE)).count() == 0
    assert main.locator("[data-tag]").count() == 0
    assert re.search(r"\bleader\b", details_text, re.IGNORECASE) is None, (
        f"Own seeded tag 'leader' leaked on /people/1 Details: {details_text[:400]!r}"
    )
    if e2e_config.mode == "supabase":
        assert secret_tag not in details_text

    edit_btn = main.get_by_role("button", name=re.compile(r"^Edit(?:\s+details)?$", re.IGNORECASE))
    if edit_btn.count() > 0 and edit_btn.first.is_visible():
        edit_btn.first.click()
        driver.page.wait_for_timeout(150)
        edit_text = main.inner_text()
        assert main.get_by_label(re.compile(r"^Tags?$", re.IGNORECASE)).count() == 0
        assert re.search(r"\bleader\b", edit_text, re.IGNORECASE) is None, (
            f"Own seeded tag 'leader' leaked on /people/1 Details edit: {edit_text[:400]!r}"
        )
        if e2e_config.mode == "supabase":
            assert secret_tag not in edit_text
        cancel_btn = main.get_by_role("button", name=re.compile(r"^Cancel$", re.IGNORECASE))
        if cancel_btn.count() > 0 and cancel_btn.first.is_visible():
            cancel_btn.first.click()

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F4")
def test_f4_t2_archived_contact_direct_url_shows_status_and_restore(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
    unique_tag: str,
) -> None:
    """Opening an archived contact's direct /people/$id URL displays Archived status and Restore control cleanly."""
    driver = app_session("leader")

    sb_sess: SupabaseSession | None = None
    if e2e_config.mode == "supabase":
        leader_sb = supabase_client.as_persona("leader")
        sb_sess = leader_sb
        cid = f"{unique_tag}-f4dir"
        contact_name = f"Direct Target {unique_tag}"
        leader_sb.insert(
            "people",
            _contact_payload(
                cid,
                name=contact_name,
                owner_id="1",
                biz_class="contact",
                list_tier="B",
                rating="warm",
            ),
        )
        driver.add_cleanup(
            lambda: leader_sb.delete("people", filters={"id": f"eq.{cid}"}, raise_for_status=False)
        )
        leader_sb.archive_contact(cid)
    else:
        cid = "le-1-1"
        contact_name = "Dana Lee"
        driver.open_person(cid)
        _trigger_profile_action(driver, _ARCHIVE_ACTION_RE, _ARCHIVE_CONFIRM_RE)
        _wait_for_archive_mutation_settled(driver, cid, archived=True, sb_session=sb_sess)

    driver.open_person(cid)
    main = driver.page.locator("main#main")
    body = main.inner_text()
    assert not re.search(r"person\s+not\s+found", body, re.IGNORECASE)
    assert contact_name in main.get_by_role("heading", level=1).first.inner_text()
    _assert_profile_archived_state(driver.page, archived=True)

    _trigger_profile_action(driver, _RESTORE_ACTION_RE, _RESTORE_CONFIRM_RE)
    _wait_for_archive_mutation_settled(driver, cid, archived=False, sb_session=sb_sess)
    driver.open_person(cid)
    _assert_profile_archived_state(driver.page, archived=False)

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
@pytest.mark.feature("F4")
def test_f4_t2_zero_sales_contact_shows_clean_zero_ltv_and_empty_purchases(
    app_session: Callable[..., AppDriver],
) -> None:
    """A zero-sales Contact (/people/le-1-1 Dana Lee) renders clean $0 / empty purchase metrics without NaN."""
    driver = app_session("leader")
    driver.open_person("le-1-1")
    main = driver.page.locator("main#main")

    assert "Dana Lee" in main.get_by_role("heading", level=1).first.inner_text()
    parts: list[str] = [main.inner_text()]
    if _open_profile_tab(driver.page, _PURCHASES_TAB_RE):
        parts.append(main.inner_text())
    combined = "\n".join(parts)

    for bad_token in ("NaN", "Infinity", "undefined"):
        assert bad_token not in combined, f"Found invalid numeric token {bad_token!r} on zero-sales profile"

    assert ("$0" in combined) or ("—" in combined)
    assert re.search(
        r"no\s+(?:purchases|orders|sales)(?:\s+yet)?|\b0\s+(?:purchases|orders|sales)\b",
        combined,
        re.IGNORECASE,
    ), f"Expected clean empty purchase state on zero-sales profile: {combined[:400]!r}"
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F4")
@pytest.mark.mobile
@pytest.mark.visual
def test_f4_t2_mobile_profile_layout_zero_overflow_and_sensitive(
    app_session: Callable[..., AppDriver],
) -> None:
    """Mobile 375x812 Contact and Team IBO profiles have zero overflow, zero errors, and intact <Sensitive> markers."""
    driver = app_session("leader", viewport="mobile")

    # Contact profile (/people/c1 Grace Lin)
    grace_pii = ("Grace Lin", "grace@example.com", "Dallas, TX")
    driver.open_person("c1")
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(("name",), forbidden_raw_values=grace_pii)
    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(("name", "email", "address"), forbidden_raw_values=grace_pii)

    # Team IBO profile (/people/2 Anita Patel — check BOTH raw and displayPhone() formatted phone)
    anita_pii = (
        "Anita Patel",
        "512-555-0102",
        "(512) 555-0102",
        "anita@example.com",
        "Austin, TX",
        "IBO-1002",
        "LTD-501",
    )
    driver.open_person("2")
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(("name",), forbidden_raw_values=anita_pii)
    _open_profile_tab(driver.page, re.compile(r"^Details$", re.IGNORECASE))
    driver.assert_healthy(check_overflow=True)
    driver.assert_sensitive(("name", "phone", "address", "id-number"), forbidden_raw_values=anita_pii)
