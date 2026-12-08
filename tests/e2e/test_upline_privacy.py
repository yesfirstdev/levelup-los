"""Opaque-box E2E tests for Upline Privacy (F6), Sales Totals RPC (F7), and Settings UI (F8).

Covers Tiers 1 & 2 strictly via Playwright ``AppDriver`` and authenticated demo-user
``SupabaseOpaqueClient`` sessions (zero ``src/`` imports, public anon key only).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Literal

import pytest
from helpers.app_driver import AppDriver
from helpers.brand_guard import assert_page_brand_neutral
from helpers.config import E2EConfig, assert_not_service_role_key
from helpers.personas import (
    SEEDED_FIXTURES,
    SEEDED_SECRET_IDS,
    WORKSPACE_ID,
    get_persona,
)
from helpers.supabase_opaque import (
    SupabaseOpaqueClient,
    SupabaseResponse,
    SupabaseSession,
)
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

PrivacyAxis = Literal["Contacts", "Sales", "Recruiting"]

_TOTALS_EXPECTED_KEYS = frozenset(
    {"person_id", "month", "total_pv", "total_amount", "sale_count"}
)
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_ZERO_SALES_DOWNLINES_OF_APPRENTICE = ("203", "206", "208", "210", "211", "213")
_PRIVACY_CARD_HEADING_RE = re.compile(r"What your upline can see", re.IGNORECASE)
_FORBIDDEN_SCHEMA_JARGON = (
    "upline_privacy",
    "contacts_access",
    "sales_access",
    "recruiting_access",
    "totals_only",
    "row-level security",
    "security definer",
    "postgres",
)
_FORBIDDEN_SCHEMA_TOKEN_RE = re.compile(r"\b(RLS|RPC)\b")


# ---------------------------------------------------------------------------
# Module-local PostgREST & assertion helpers (strictly opaque-box, anon-only)
# ---------------------------------------------------------------------------
def _anon_postgrest(
    config: E2EConfig,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    auth_token: str | None = None,
) -> SupabaseResponse:
    """Send a PostgREST or RPC request using only the public anon key or a test token."""
    assert_not_service_role_key(config.anon_key)
    url = f"{config.supabase_url.rstrip('/')}/rest/v1/{path.lstrip('/')}"
    token = config.anon_key if auth_token is None else auth_token
    assert_not_service_role_key(token)
    headers = {
        "apikey": config.anon_key,
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    data_bytes: bytes | None = None
    if body is not None:
        data_bytes = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url=url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            try:
                parsed = json.loads(raw) if raw.strip() else None
            except json.JSONDecodeError:
                parsed = raw
            return SupabaseResponse(resp.status, parsed, resp_headers, raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        try:
            parsed = json.loads(raw) if raw.strip() else None
        except json.JSONDecodeError:
            parsed = raw
        return SupabaseResponse(exc.code, parsed, resp_headers, raw)


def _assert_rls_write_blocked(resp: SupabaseResponse, *, context: str) -> None:
    """Assert an RLS-blocked UPDATE/DELETE returned either 403/42501 or 200 with 0 rows."""
    blocked_with_error = resp.status == 403 and resp.error_code == "42501"
    blocked_silently = resp.status == 200 and resp.data == []
    assert blocked_with_error or blocked_silently, (
        f"{context}: expected RLS rejection (403/42501 or 200 with []), "
        f"got status={resp.status}, code={resp.error_code!r}, data={resp.data!r}"
    )


def _assert_forbidden_42501(resp: SupabaseResponse, *, context: str) -> None:
    """Assert an INSERT or view-only RPC was refused with HTTP 403 and SQLSTATE 42501."""
    assert not resp.ok, f"{context}: expected failure, got HTTP {resp.status} ({resp.data!r})"
    assert resp.status == 403, f"{context}: expected HTTP 403, got {resp.status} ({resp.data!r})"
    assert resp.error_code == "42501", (
        f"{context}: expected SQLSTATE 42501, got {resp.error_code!r} ({resp.data!r})"
    )


def _assert_rpc_not_found_p0002(resp: SupabaseResponse, *, context: str) -> None:
    """Assert a move RPC on an invisible/crossline target failed with SQLSTATE P0002."""
    assert not resp.ok, f"{context}: expected failure, got HTTP {resp.status} ({resp.data!r})"
    assert resp.error_code == "P0002", (
        f"{context}: expected SQLSTATE P0002, got status={resp.status} "
        f"code={resp.error_code!r} ({resp.data!r})"
    )


def _create_tagged_contact(
    owner: SupabaseSession,
    tag: str,
    *,
    biz_class: Literal["contact", "customer", "prospect"] = "customer",
    suffix: str = "",
) -> str:
    """Insert a fresh tagged contact owned by ``owner`` and return its person id."""
    contact_id = f"e2e-c-{tag}{suffix}"
    owner.insert(
        "people",
        {
            "id": contact_id,
            "workspace_id": WORKSPACE_ID,
            "name": f"Privacy Contact {tag}{suffix}",
            "biz_class": biz_class,
            "owner_id": owner.persona.person_id,
            "sponsor_id": owner.persona.person_id,
            "list_tier": "A",
            "rating": "warm",
        },
    )
    return contact_id


def _cleanup_moves_lifo(moves: list[tuple[SupabaseSession, str, str]]) -> None:
    """Delete recorded pipeline_moves / customer_moves rows in reverse (LIFO) order."""
    for mover_session, table, move_id in reversed(moves):
        mover_session.delete(table, filters={"id": f"eq.{move_id}"}, raise_for_status=False)


def _totals_map(rows: list[dict[str, Any]]) -> dict[tuple[str, str], tuple[float, float, int]]:
    """Index ``downline_monthly_sales_totals()`` rows by ``(person_id, month)``."""
    mapped: dict[tuple[str, str], tuple[float, float, int]] = {}
    for row in rows:
        key = (str(row["person_id"]), str(row["month"]))
        mapped[key] = (
            float(row["total_pv"]),
            float(row["total_amount"]),
            int(row["sale_count"]),
        )
    return mapped


def _totals_for_person(
    rows: list[dict[str, Any]],
    person_id: str,
) -> dict[str, tuple[float, float, int]]:
    """Return ``{month: (total_pv, total_amount, sale_count)}`` for one ``person_id``."""
    return {
        month: vals
        for (pid, month), vals in _totals_map(rows).items()
        if pid == person_id
    }


# ---------------------------------------------------------------------------
# Resilient semantic UI helpers for Growth Path (F7) & UplinePrivacyCard (F8)
# ---------------------------------------------------------------------------
def _privacy_card(page: Page) -> Locator:
    """Locate the ``What your upline can see`` section card on ``/settings``."""
    return (
        page.locator("section")
        .filter(has=page.get_by_role("heading", name=_PRIVACY_CARD_HEADING_RE))
        .first
    )


def _privacy_row(page: Page, axis: PrivacyAxis) -> Locator:
    """Locate the row/control group for a single privacy axis inside UplinePrivacyCard.

    Scoping strictly by axis prevents duplicate-label collisions between ``Contacts``
    and ``Recruiting`` (which both offer ``View & edit``, ``View only``, and ``Private``).
    """
    card = _privacy_card(page)
    card.wait_for(state="visible", timeout=15_000)

    axis_re = re.compile(rf"\b{axis}\b", re.IGNORECASE)
    for role_name in ("radiogroup", "group", "combobox"):
        candidate = card.get_by_role(role_name, name=axis_re)
        if candidate.count() > 0 and candidate.first.is_visible():
            return candidate.first

    other_axes = [other for other in ("Contacts", "Sales", "Recruiting") if other != axis]
    label_selector = "label, legend, h3, h4, dt, p, span"

    def _axis_title_re(name: str) -> re.Pattern[str]:
        return re.compile(
            rf"^\s*{name}(?:\s+(?:&|and)\s+\w+)?(?:\s+(?:pipeline|board|access|orders|visibility))?\s*:?\s*$",
            re.IGNORECASE,
        )

    own_heading = page.locator(label_selector).filter(has_text=_axis_title_re(axis))
    other_headings = [
        page.locator(label_selector).filter(has_text=_axis_title_re(other)) for other in other_axes
    ]
    interactive = page.locator(
        "[role='radiogroup'], [role='group'], [role='radio'], [role='combobox'], button, select"
    )

    rows = (
        card.locator("fieldset, li, div")
        .filter(has=own_heading)
        .filter(has=interactive)
    )
    for other_heading in other_headings:
        rows = rows.filter(has_not=other_heading)

    if rows.count() > 0:
        return rows.last
    raise AssertionError(
        f"Could not locate scoped privacy control group for {axis!r} inside UplinePrivacyCard."
    )


def _is_native_select(locator: Locator) -> bool:
    """Return True when ``locator`` points to a native HTML ``<select>`` element."""
    return bool(locator.evaluate("(el) => el.tagName === 'SELECT'"))


def _row_combobox(row: Locator) -> Locator | None:
    """Return the combobox/select locator if ``row`` is or wraps a Select/combobox."""
    is_self_combo = bool(
        row.evaluate(
            "(el) => el.tagName === 'SELECT' || (el.getAttribute('role') || '').trim().toLowerCase() === 'combobox'"
        )
    )
    if is_self_combo:
        return row
    nested = row.locator("select, [role='combobox']")
    if nested.count() > 0 and nested.first.is_visible():
        return nested.first
    return None


def _privacy_option_locator(row: Locator, option_label: str) -> Locator:
    """Locate a clickable option button/radio matching ``option_label`` within ``row``."""
    exact_re = re.compile(rf"^{re.escape(option_label)}$", re.IGNORECASE)
    return row.get_by_role("radio", name=exact_re).or_(row.get_by_role("button", name=exact_re))


def _assert_privacy_options_available(
    page: Page,
    row: Locator,
    option_labels: tuple[str, ...],
) -> None:
    """Assert every expected option label is exposed by ``row`` (radios, buttons, or combobox)."""
    combo = _row_combobox(row)
    if combo is not None:
        if _is_native_select(combo):
            actual_options: list[str] = combo.evaluate(
                "(el) => Array.from(el.options, (opt) => (opt.textContent || '').trim())"
            )
            actual_lower = {opt.lower() for opt in actual_options}
            for label in option_labels:
                assert label.lower() in actual_lower, (
                    f"Expected native <select> option {label!r}; available options={actual_options!r}"
                )
            return
        combo.click()
        try:
            for label in option_labels:
                exact_re = re.compile(rf"^{re.escape(label)}$", re.IGNORECASE)
                opt = page.get_by_role("option", name=exact_re).first
                opt.wait_for(state="visible", timeout=5_000)
                assert opt.is_visible()
        finally:
            page.keyboard.press("Escape")
        return

    for label in option_labels:
        assert _privacy_option_locator(row, label).first.is_visible()


def _is_privacy_option_selected(row: Locator, option_label: str) -> bool:
    """Return True when ``option_label`` is the currently active option in ``row``."""
    combo = _row_combobox(row)
    if combo is not None:
        if _is_native_select(combo):
            selected_text: str = combo.evaluate(
                "(el) => (el.selectedOptions && el.selectedOptions[0] ? (el.selectedOptions[0].textContent || '').trim() : '')"
            )
            return selected_text.lower() == option_label.strip().lower()
        return option_label.lower() in (combo.inner_text() or "").strip().lower()

    opt = _privacy_option_locator(row, option_label)
    if opt.count() == 0:
        return False
    el = opt.first
    if (el.get_attribute("aria-checked") or "").lower() == "true":
        return True
    if (el.get_attribute("aria-pressed") or "").lower() == "true":
        return True
    if (el.get_attribute("data-state") or "").lower() in {"checked", "on", "active"}:
        return True
    try:
        return bool(
            el.evaluate(
                """(node) => {
                    if (node.tagName === "INPUT" && (node.type === "radio" || node.type === "checkbox")) {
                        return Boolean(node.checked);
                    }
                    const inner = node.querySelector("input[type='radio'], input[type='checkbox']");
                    return inner ? Boolean(inner.checked) : false;
                }"""
            )
        )
    except PlaywrightTimeoutError:
        return False


def _wait_privacy_option_selected(
    page: Page,
    axis: PrivacyAxis,
    option_label: str,
    *,
    timeout_ms: int = 8_000,
) -> None:
    """Wait until ``option_label`` reflects active state for ``axis``."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        row = _privacy_row(page, axis)
        if _is_privacy_option_selected(row, option_label):
            return
        page.wait_for_timeout(120)
    raise AssertionError(
        f"Timed out after {timeout_ms}ms waiting for {axis!r} option {option_label!r} to be active."
    )


def _select_privacy_option(page: Page, axis: PrivacyAxis, option_label: str) -> None:
    """Select ``option_label`` for ``axis`` and wait for the UI state to reflect it."""
    row = _privacy_row(page, axis)
    combo = _row_combobox(row)
    if combo is not None:
        if _is_native_select(combo):
            combo.select_option(label=option_label)
        else:
            combo.click()
            exact_re = re.compile(rf"^{re.escape(option_label)}$", re.IGNORECASE)
            page.get_by_role("option", name=exact_re).first.click()
    else:
        opt = _privacy_option_locator(row, option_label).first
        opt.wait_for(state="visible", timeout=8_000)
        opt.click()
    _wait_privacy_option_selected(page, axis, option_label)


def _restore_privacy_defaults_ui(driver: AppDriver) -> None:
    """Best-effort UI restoration of all three UplinePrivacyCard controls back to open defaults."""
    try:
        driver.open_settings()
    except PlaywrightError:
        return
    for axis, default_label in (
        ("Contacts", "View & edit"),
        ("Sales", "Detailed orders & amounts"),
        ("Recruiting", "View & edit"),
    ):
        try:
            _select_privacy_option(driver.page, axis, default_label)
        except (PlaywrightError, AssertionError):
            pass


def _setup_and_register_privacy_reset(
    driver: AppDriver,
    supabase_client: SupabaseOpaqueClient,
    persona_key: str,
) -> None:
    """Reset ``upline_privacy`` at start (in Supabase mode) and register mode-aware cleanup."""
    if driver.config.mode == "supabase":
        sess = supabase_client.as_persona(persona_key)
        sess.reset_upline_privacy(raise_for_status=False)
        driver.add_cleanup(lambda: sess.reset_upline_privacy(raise_for_status=False))
    else:
        driver.add_cleanup(lambda: _restore_privacy_defaults_ui(driver))


def _wait_privacy_persisted_if_supabase(
    driver: AppDriver,
    supabase_client: SupabaseOpaqueClient,
    persona_key: str,
    *,
    contacts: str = "edit",
    sales: str = "detailed",
    recruiting: str = "edit",
    timeout_s: float = 8.0,
) -> None:
    """In Supabase mode, wait until the optimistic UI toggle commits to ``upline_privacy``."""
    if driver.config.mode == "supabase":
        sess = supabase_client.as_persona(persona_key)
        _wait_for_privacy_db_state(
            sess,
            contacts=contacts,
            sales=sales,
            recruiting=recruiting,
            timeout_s=timeout_s,
        )


def _wait_for_privacy_db_state(
    session: SupabaseSession,
    *,
    contacts: str,
    sales: str,
    recruiting: str,
    timeout_s: float = 8.0,
) -> None:
    """Poll ``public.upline_privacy`` until ``session``'s row matches expected values."""
    is_open = contacts == "edit" and sales == "detailed" and recruiting == "edit"
    deadline = time.monotonic() + timeout_s
    last_rows: Any = None
    while time.monotonic() < deadline:
        resp = session.select(
            "upline_privacy",
            columns="person_id,contacts_access,sales_access,recruiting_access",
            filters={"person_id": f"eq.{session.persona.person_id}"},
        )
        last_rows = resp.data
        if not last_rows and is_open:
            return
        if last_rows:
            row = last_rows[0]
            if (
                row.get("contacts_access") == contacts
                and row.get("sales_access") == sales
                and row.get("recruiting_access") == recruiting
            ):
                return
        time.sleep(0.15)
    raise AssertionError(
        f"Timed out waiting for upline_privacy=({contacts}, {sales}, {recruiting}); "
        f"last DB rows={last_rows!r}"
    )


def _read_growth_path_milestone_pv(page: Page, tab_name: str, row_label: str) -> float:
    """Select a Growth Path milestone tab and parse the leading PV number before ``/``."""
    tablist = page.get_by_role("tablist", name=re.compile(r"Growth path milestones", re.IGNORECASE))
    tablist.first.wait_for(state="visible", timeout=15_000)
    tablist.first.get_by_role("tab", name=re.compile(re.escape(tab_name), re.IGNORECASE)).first.click()

    growth_card = page.locator("section").filter(has=tablist.first).first
    panel = growth_card.get_by_role("tabpanel").first
    panel.wait_for(state="visible", timeout=10_000)
    panel.get_by_text(re.compile(re.escape(row_label), re.IGNORECASE)).first.wait_for(
        state="visible", timeout=10_000
    )

    match: re.Match[str] | None = None
    row_text = ""
    scoped_row = panel.locator("div").filter(
        has=page.get_by_text(re.compile(rf"^{re.escape(row_label)}$", re.IGNORECASE))
    )
    if scoped_row.count() > 0:
        bolds = scoped_row.last.locator("b")
        for idx in range(bolds.count()):
            candidate_text = bolds.nth(idx).inner_text()
            candidate_match = re.search(
                r"([\d,]+(?:\.\d+)?)\s*/\s*[\d,]+(?:\.\d+)?", candidate_text
            )
            if candidate_match is not None:
                row_text = candidate_text
                match = candidate_match
                break
        if match is None:
            row_text = scoped_row.last.inner_text()
            match = re.search(
                rf"{re.escape(row_label)}.*?([\d,]+(?:\.\d+)?)\s*/\s*[\d,]+(?:\.\d+)?",
                row_text,
                flags=re.IGNORECASE | re.DOTALL,
            )
    if match is None:
        row_text = panel.inner_text()
        match = re.search(
            rf"{re.escape(row_label)}.*?([\d,]+(?:\.\d+)?)\s*/\s*[\d,]+(?:\.\d+)?",
            row_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    assert match is not None, f"Could not parse PV value for {row_label!r} in panel text: {row_text!r}"
    return float(match.group(1).replace(",", ""))


def _read_coach_sheet_logged_pv(driver: AppDriver) -> float:
    """Open a downline profile's ``Update`` sheet and read ``Logged from sales`` PV."""
    update_btn = driver.page.locator("main#main").get_by_role(
        "button", name=re.compile(r"^Update$", re.IGNORECASE)
    )
    update_btn.first.wait_for(state="visible", timeout=10_000)
    update_btn.first.click()

    sheet = driver.dialog().first
    sheet.wait_for(state="visible", timeout=10_000)
    monthly_pv_radio = sheet.get_by_role("radio", name=re.compile(r"Monthly PV", re.IGNORECASE))
    if monthly_pv_radio.count() > 0 and monthly_pv_radio.first.is_visible():
        monthly_pv_radio.first.click()

    sheet.get_by_text(re.compile(r"Logged from sales", re.IGNORECASE)).first.wait_for(
        state="visible", timeout=10_000
    )
    match: re.Match[str] | None = None
    target_text = ""
    dt = sheet.locator("dt", has_text=re.compile(r"Logged from sales", re.IGNORECASE))
    if dt.count() > 0:
        dd = dt.first.locator("xpath=following-sibling::dd[1]")
        if dd.count() > 0:
            target_text = dd.first.inner_text()
            match = re.search(r"([\d,]+(?:\.\d+)?)\s*PV", target_text, flags=re.IGNORECASE)
    if match is None:
        target_text = sheet.inner_text()
        match = re.search(
            r"Logged from sales.*?([\d,]+(?:\.\d+)?)\s*PV",
            target_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    driver.page.keyboard.press("Escape")
    sheet.wait_for(state="hidden", timeout=8_000)
    assert match is not None, f"Could not parse 'Logged from sales' PV from sheet: {target_text!r}"
    return float(match.group(1).replace(",", ""))


# ===========================================================================
# F6 — public.upline_privacy RLS Enforcement (6 Tier 1 + 6 Tier 2)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t1_open_defaults_and_privacy_row_lifecycle(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Absent privacy row defaults open; owner writes & resets own row while uplines can read it."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    deputy = supabase_client.as_persona("deputy")

    apprentice.reset_upline_privacy(raise_for_status=False)
    contact_id: str | None = None
    try:
        contact_id = _create_tagged_contact(apprentice, unique_tag, biz_class="contact")
        # Absent row => open defaults across all 3 axes.
        assert (
            apprentice.select(
                "upline_privacy", filters={"person_id": f"eq.{apprentice.persona.person_id}"}
            ).data
            == []
        )
        assert ibo.select("people", columns="id", filters={"id": "eq.c8"}).data
        assert leader.select("people", columns="id", filters={"id": "eq.le-4-9"}).data
        assert ibo.select("sales", columns="id", filters={"person_id": "eq.4"}).data

        # Upline can edit downline contact under open defaults.
        note_value = f"upline-edit-{unique_tag}"
        upd = ibo.update("people", {"how_known": note_value}, filters={"id": f"eq.{contact_id}"})
        assert upd.data and upd.data[0]["how_known"] == note_value

        # Owner creates & updates own upline_privacy row; uplines and deputy can SELECT it.
        apprentice.set_upline_privacy(
            contacts_access="view",
            sales_access="totals_only",
            recruiting_access="view",
        )
        for reader in (apprentice, ibo, leader, deputy):
            rows = reader.select(
                "upline_privacy",
                columns="person_id,contacts_access,sales_access,recruiting_access",
                filters={"person_id": f"eq.{apprentice.persona.person_id}"},
            ).data
            assert len(rows) == 1
            assert rows[0]["contacts_access"] == "view"
            assert rows[0]["sales_access"] == "totals_only"
            assert rows[0]["recruiting_access"] == "view"

        # Reset deletes own row and immediately restores upline edit rights.
        apprentice.reset_upline_privacy()
        assert (
            apprentice.select(
                "upline_privacy", filters={"person_id": f"eq.{apprentice.persona.person_id}"}
            ).data
            == []
        )
        restored_note = f"restored-edit-{unique_tag}"
        upd2 = ibo.update("people", {"how_known": restored_note}, filters={"id": f"eq.{contact_id}"})
        assert upd2.data and upd2.data[0]["how_known"] == restored_note
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        if contact_id:
            apprentice.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t1_contacts_access_view_allows_reads_and_team_checkins(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Under contacts_access='view', upline reads contact tracks & logs team check-ins on member."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    apprentice.reset_upline_privacy(raise_for_status=False)

    contact_id: str | None = None
    move_id = f"e2e-cm-{unique_tag}"
    task_id = f"e2e-ct-{unique_tag}"
    note_id = f"e2e-cn-{unique_tag}"
    checkin_id = f"e2e-ci-{unique_tag}"
    sale_id = f"e2e-s-{unique_tag}"
    team_checkin_id = f"e2e-tci-{unique_tag}"
    moves: list[tuple[SupabaseSession, str, str]] = []
    try:
        contact_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer")
        apprentice.move_customer_card(contact_id, "contact", move_id=move_id)
        moves.append((apprentice, "customer_moves", move_id))
        apprentice.insert(
            "card_tasks",
            {
                "id": task_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": contact_id,
                "title": f"Customer task {unique_tag}",
                "assignee_id": apprentice.persona.person_id,
            },
        )
        apprentice.insert(
            "card_notes",
            {
                "id": note_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": contact_id,
                "author_id": apprentice.persona.person_id,
                "body": f"Customer note {unique_tag}",
            },
        )
        apprentice.insert(
            "contacts",
            {
                "id": checkin_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": contact_id,
                "by_id": apprentice.persona.person_id,
                "date": "2025-05-10",
                "note": f"Customer check-in {unique_tag}",
                "source": "manual",
            },
        )
        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": contact_id,
                "person_id": apprentice.persona.person_id,
                "product": f"View Pack {unique_tag}",
                "date": "2025-05-10",
                "amount": 90,
                "pv": 30,
            },
        )

        apprentice.set_upline_privacy(contacts_access="view")

        # Upline retains read visibility across every contact/customer surface.
        assert ibo.select("people", columns="id", filters={"id": f"eq.{contact_id}"}).data
        assert ibo.select("customer_cards", columns="entry_id", filters={"entry_id": f"eq.{contact_id}"}).data
        assert ibo.select("customer_moves", columns="id", filters={"id": f"eq.{move_id}"}).data
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{task_id}"}).data
        assert ibo.select("card_notes", columns="id", filters={"id": f"eq.{note_id}"}).data
        assert ibo.select("contacts", columns="id", filters={"id": f"eq.{checkin_id}"}).data
        assert ibo.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data

        # Owner still has unrestricted writes.
        own_upd = apprentice.update(
            "people",
            {"how_known": f"owner-ok-{unique_tag}"},
            filters={"id": f"eq.{contact_id}"},
        )
        assert own_upd.data and own_upd.data[0]["how_known"] == f"owner-ok-{unique_tag}"

        # Tier-1 team check-in on the downline member ("4") stays exempt from contacts_access.
        team_ci = ibo.insert(
            "contacts",
            {
                "id": team_checkin_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": apprentice.persona.person_id,
                "by_id": ibo.persona.person_id,
                "date": "2025-05-11",
                "note": f"Coaching check-in {unique_tag}",
                "source": "manual",
            },
        )
        assert team_ci.ok and team_ci.data
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        ibo.delete("contacts", filters={"id": f"eq.{team_checkin_id}"}, raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)
        _cleanup_moves_lifo(moves)
        if contact_id:
            apprentice.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t1_contacts_access_private_hides_contacts_cards_and_customer_sales(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """contacts_access='private' hides contacts, customer tracks & customer sales across uplines."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    deputy = supabase_client.as_persona("deputy")
    apprentice.reset_upline_privacy(raise_for_status=False)

    contact_id: str | None = None
    move_id = f"e2e-cm-{unique_tag}"
    task_id = f"e2e-ct-{unique_tag}"
    note_id = f"e2e-cn-{unique_tag}"
    checkin_id = f"e2e-ci-{unique_tag}"
    sale_id = f"e2e-s-{unique_tag}"
    moves: list[tuple[SupabaseSession, str, str]] = []
    try:
        contact_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer")
        apprentice.move_customer_card(contact_id, "contact", move_id=move_id)
        moves.append((apprentice, "customer_moves", move_id))
        apprentice.insert(
            "card_tasks",
            {
                "id": task_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": contact_id,
                "title": f"Private task {unique_tag}",
                "assignee_id": apprentice.persona.person_id,
            },
        )
        apprentice.insert(
            "card_notes",
            {
                "id": note_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": contact_id,
                "author_id": apprentice.persona.person_id,
                "body": f"Private note {unique_tag}",
            },
        )
        apprentice.insert(
            "contacts",
            {
                "id": checkin_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": contact_id,
                "by_id": apprentice.persona.person_id,
                "date": "2025-05-10",
                "note": f"Private check-in {unique_tag}",
                "source": "manual",
            },
        )
        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": contact_id,
                "person_id": apprentice.persona.person_id,
                "product": f"Private Cust Pack {unique_tag}",
                "date": "2025-05-10",
                "amount": 120,
                "pv": 40,
            },
        )

        # Keep sales_access='detailed' to confirm customer sales are still hidden when contacts are private.
        apprentice.set_upline_privacy(
            contacts_access="private",
            sales_access="detailed",
            recruiting_access="edit",
        )

        for upline in (ibo, leader, deputy):
            assert upline.select("people", columns="id", filters={"id": f"eq.{contact_id}"}).data == []
            assert upline.select("people", columns="id", filters={"id": "eq.c8"}).data == []
            assert upline.select("customer_cards", columns="entry_id", filters={"entry_id": f"eq.{contact_id}"}).data == []
            assert upline.select("customer_moves", columns="id", filters={"id": f"eq.{move_id}"}).data == []
            assert upline.select("card_tasks", columns="id", filters={"id": f"eq.{task_id}"}).data == []
            assert upline.select("card_notes", columns="id", filters={"id": f"eq.{note_id}"}).data == []
            assert upline.select("contacts", columns="id", filters={"id": f"eq.{checkin_id}"}).data == []
            assert upline.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data == []
            # Tier-1 team member ("4") itself and deeper downline ("700")'s contacts stay visible.
            assert upline.select("people", columns="id", filters={"id": "eq.4"}).data
            assert upline.select("people", columns="id", filters={"id": "eq.c11"}).data

        # Personal orders (customer_id == person_id) remain visible while sales_access='detailed'.
        personal_sales = ibo.select(
            "sales",
            columns="id",
            filters={"person_id": "eq.4", "customer_id": "eq.4"},
        ).data
        assert len(personal_sales) >= 1

        # Owner keeps full access to own private contact & sale.
        assert apprentice.select("people", columns="id", filters={"id": f"eq.{contact_id}"}).data
        assert apprentice.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)
        _cleanup_moves_lifo(moves)
        if contact_id:
            apprentice.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t1_recruiting_access_view_private_and_post_reg_exemption(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """recruiting_access isolates recruiting tracks while Tier-1 post-reg cards stay exempt (D-1)."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    apprentice.reset_upline_privacy(raise_for_status=False)

    prospect_id: str | None = None
    reg_id: str | None = None
    move_id = f"e2e-pm-{unique_tag}"
    reg_move_id = f"e2e-pm-reg-{unique_tag}"
    task_id = f"e2e-pt-{unique_tag}"
    note_id = f"e2e-pn-{unique_tag}"
    reg_task_id = f"e2e-pt-reg-{unique_tag}"
    post_step_id = f"e2e-post-{unique_tag}"
    moves: list[tuple[SupabaseSession, str, str]] = []
    try:
        prospect_id = _create_tagged_contact(apprentice, unique_tag, biz_class="prospect")
        reg_id = _create_tagged_contact(apprentice, unique_tag, biz_class="prospect", suffix="-reg")

        apprentice.move_pipeline_card(prospect_id, "contact", move_id=move_id)
        moves.append((apprentice, "pipeline_moves", move_id))
        apprentice.move_pipeline_card(reg_id, "registered", move_id=reg_move_id)
        moves.append((apprentice, "pipeline_moves", reg_move_id))
        apprentice.insert(
            "card_tasks",
            {
                "id": task_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": prospect_id,
                "title": f"Recruiting task {unique_tag}",
                "assignee_id": apprentice.persona.person_id,
            },
        )
        apprentice.insert(
            "card_notes",
            {
                "id": note_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": prospect_id,
                "author_id": apprentice.persona.person_id,
                "body": f"Recruiting note {unique_tag}",
            },
        )

        # Phase A: recruiting_access='view' -> upline reads recruiting board, cannot move.
        apprentice.set_upline_privacy(contacts_access="edit", recruiting_access="view")
        assert ibo.select("pipeline_cards", columns="person_id", filters={"person_id": f"eq.{prospect_id}"}).data
        assert ibo.select("pipeline_moves", columns="id", filters={"id": f"eq.{move_id}"}).data
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{task_id}"}).data
        assert ibo.select("card_notes", columns="id", filters={"id": f"eq.{note_id}"}).data
        move_refused = ibo.move_pipeline_card(prospect_id, "first_meeting", raise_for_status=False)
        _assert_forbidden_42501(move_refused, context="move_pipeline_card under recruiting=view")

        # Phase B: recruiting_access='private' alone hides recruiting rows while people row stays visible.
        apprentice.set_upline_privacy(contacts_access="edit", recruiting_access="private")
        assert ibo.select("people", columns="id", filters={"id": f"eq.{prospect_id}"}).data
        assert ibo.select("pipeline_cards", columns="person_id", filters={"person_id": f"eq.{prospect_id}"}).data == []
        assert ibo.select("pipeline_moves", columns="id", filters={"id": f"eq.{move_id}"}).data == []
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{task_id}"}).data == []
        assert ibo.select("card_notes", columns="id", filters={"id": f"eq.{note_id}"}).data == []
        move_priv = ibo.move_pipeline_card(prospect_id, "first_meeting", raise_for_status=False)
        _assert_forbidden_42501(move_priv, context="move_pipeline_card under recruiting=private, contacts=edit")

        # Phase C: Both contacts_access & recruiting_access private hides prospect from people &
        # pipeline_cards, while newly registered Tier-1 card (reg_id) stays exempt (D-1).
        apprentice.set_upline_privacy(contacts_access="private", recruiting_access="private")
        assert ibo.select("people", columns="id", filters={"id": f"eq.{prospect_id}"}).data == []
        assert ibo.select("pipeline_cards", columns="person_id", filters={"person_id": f"eq.{prospect_id}"}).data == []
        assert apprentice.select("pipeline_cards", columns="person_id", filters={"person_id": f"eq.{prospect_id}"}).data
        for upline in (ibo, leader):
            post_reg = upline.select(
                "pipeline_cards",
                columns="person_id",
                filters={"person_id": f"eq.{reg_id}"},
            ).data
            assert len(post_reg) == 1, (
                f"Post-registration card {reg_id!r} must remain exempt for {upline.persona.key}"
            )
        # Seed a temporary band='registered' step on reg_id's sponsor line so
        # pipeline_registered_in_progress(reg_id) evaluates TRUE under card_tasks_guard().
        ibo.insert(
            "pipeline_steps",
            {
                "id": post_step_id,
                "workspace_id": WORKSPACE_ID,
                "owner_id": ibo.persona.person_id,
                "band": "registered",
                "label": f"Onboard {unique_tag}",
                "position": 0,
            },
        )
        reg_task_ins = ibo.insert(
            "card_tasks",
            {
                "id": reg_task_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": reg_id,
                "title": f"Post-reg onboarding task {unique_tag}",
                "assignee_id": ibo.persona.person_id,
            },
        )
        assert reg_task_ins.ok and reg_task_ins.data
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{reg_task_id}"}).data
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        ibo.delete("card_tasks", filters={"id": f"eq.{reg_task_id}"}, raise_for_status=False)
        ibo.delete("pipeline_steps", filters={"id": f"eq.{post_step_id}"}, raise_for_status=False)
        _cleanup_moves_lifo(moves)
        if reg_id:
            apprentice.delete("people", filters={"id": f"eq.{reg_id}"}, raise_for_status=False)
        if prospect_id:
            apprentice.delete("people", filters={"id": f"eq.{prospect_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t1_sales_access_totals_only_hides_customer_and_personal_sales(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """sales_access='totals_only' hides both customer sales & personal orders while contacts stay open."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    apprentice.reset_upline_privacy(raise_for_status=False)

    try:
        # Baseline: uplines read both customer sales and personal orders of apprentice ("4").
        assert ibo.select("sales", columns="id", filters={"person_id": "eq.4", "customer_id": "eq.c8"}).data
        assert ibo.select("sales", columns="id", filters={"person_id": "eq.4", "customer_id": "eq.4"}).data
        assert leader.select("sales", columns="id", filters={"person_id": "eq.4"}).data

        apprentice.set_upline_privacy(
            contacts_access="edit",
            sales_access="totals_only",
            recruiting_access="edit",
        )

        # Uplines see zero granular sales rows (neither customer nor personal orders).
        assert ibo.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
        assert leader.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []

        # Owner still sees all own sales; contacts axis stays independently open.
        assert len(apprentice.select("sales", columns="id", filters={"person_id": "eq.4"}).data) >= 2
        assert ibo.select("people", columns="id", filters={"id": "eq.c8"}).data
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t1_reset_privacy_restores_open_upline_access(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Deleting a member's upline_privacy row immediately restores full upline visibility."""
    new_apprentice = supabase_client.as_persona("new_apprentice")
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    new_apprentice.reset_upline_privacy(raise_for_status=False)

    try:
        new_apprentice.set_upline_privacy(
            contacts_access="private",
            sales_access="totals_only",
            recruiting_access="private",
        )
        for upline in (apprentice, ibo):
            assert upline.select("people", columns="id", filters={"id": "eq.c11"}).data == []
            assert upline.select("people", columns="id", filters={"id": "eq.le-700-1"}).data == []
            assert upline.select("sales", columns="id", filters={"person_id": "eq.700"}).data == []

        new_apprentice.reset_upline_privacy()
        assert (
            new_apprentice.select(
                "upline_privacy", filters={"person_id": "eq.700"}
            ).data
            == []
        )
        for upline in (apprentice, ibo):
            assert upline.select("people", columns="id", filters={"id": "eq.c11"}).data
            assert upline.select("people", columns="id", filters={"id": "eq.le-700-1"}).data
            assert upline.select("sales", columns="id", filters={"person_id": "eq.700"}).data
    finally:
        new_apprentice.reset_upline_privacy(raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t2_invalid_enum_values_and_unauthorized_privacy_table_access(
    supabase_client: SupabaseOpaqueClient,
    e2e_config: E2EConfig,
) -> None:
    """Invalid enum values fail with 23514; cross-user, candidate & anon privacy table writes fail."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    new_apprentice = supabase_client.as_persona("new_apprentice")
    candidate = supabase_client.as_persona("candidate")
    apprentice.reset_upline_privacy(raise_for_status=False)

    try:
        invalid_payloads = (
            {"contacts_access": "hidden", "sales_access": "detailed", "recruiting_access": "edit"},
            {"contacts_access": "EDIT", "sales_access": "detailed", "recruiting_access": "edit"},
            {"contacts_access": "", "sales_access": "detailed", "recruiting_access": "edit"},
            {"contacts_access": "edit", "sales_access": "private", "recruiting_access": "edit"},
            {"contacts_access": "edit", "sales_access": "detailed", "recruiting_access": "readonly"},
        )
        for bad in invalid_payloads:
            resp = apprentice.upsert(
                "upline_privacy",
                {"person_id": apprentice.persona.person_id, "workspace_id": WORKSPACE_ID, **bad},
                on_conflict="person_id",
                raise_for_status=False,
            )
            assert not resp.ok and resp.status == 400 and resp.error_code == "23514", (
                f"Expected 400/23514 for {bad!r}, got {resp.status}/{resp.error_code!r}"
            )

        apprentice.set_upline_privacy(contacts_access="private", sales_access="totals_only")

        # Uplines cannot INSERT for another person or UPDATE/DELETE downline's privacy row.
        for actor in (ibo, leader):
            ins = actor.insert(
                "upline_privacy",
                {
                    "person_id": "700",
                    "workspace_id": WORKSPACE_ID,
                    "contacts_access": "private",
                    "sales_access": "totals_only",
                    "recruiting_access": "private",
                },
                raise_for_status=False,
            )
            _assert_forbidden_42501(ins, context=f"{actor.persona.key} INSERT upline_privacy for 700")

            upd = actor.update(
                "upline_privacy",
                {"contacts_access": "edit"},
                filters={"person_id": "eq.4"},
                raise_for_status=False,
            )
            _assert_rls_write_blocked(upd, context=f"{actor.persona.key} UPDATE upline_privacy for 4")

            dele = actor.delete(
                "upline_privacy",
                filters={"person_id": "eq.4"},
                raise_for_status=False,
            )
            _assert_rls_write_blocked(dele, context=f"{actor.persona.key} DELETE upline_privacy for 4")

        # Confirm owner's row is untouched.
        owner_row = apprentice.select("upline_privacy", filters={"person_id": "eq.4"}).data
        assert len(owner_row) == 1
        assert owner_row[0]["contacts_access"] == "private"
        assert owner_row[0]["sales_access"] == "totals_only"

        # Downline ("700") and crossline ("2" reading "3"/"8") cannot read others' privacy rows.
        assert new_apprentice.select("upline_privacy", filters={"person_id": "eq.4"}).data == []
        assert ibo.select("upline_privacy", filters={"person_id": "in.(3,8)"}).data == []

        # Candidate cannot insert even their own row.
        cand_ins = candidate.set_upline_privacy(contacts_access="private", raise_for_status=False)
        _assert_forbidden_42501(cand_ins, context="candidate INSERT own upline_privacy")

        # Anon receives 401/42501 on upline_privacy.
        anon_resp = _anon_postgrest(e2e_config, "GET", "upline_privacy?select=person_id")
        assert anon_resp.status == 401 and anon_resp.error_code == "42501", (
            f"Expected anon 401/42501, got {anon_resp.status}/{anon_resp.error_code!r}"
        )
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t2_contacts_view_refuses_writes_moves_tasks_notes_checkins_archive_and_undo(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Under contacts_access='view', all upline contact mutations including move undo (D-11a) fail."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    apprentice.reset_upline_privacy(raise_for_status=False)

    contact_id: str | None = None
    denied_contact_id = f"e2e-deny-{unique_tag}"
    denied_sale_id = f"e2e-ds-{unique_tag}"
    upline_move_id = f"e2e-ucm-{unique_tag}"
    moves: list[tuple[SupabaseSession, str, str]] = []
    try:
        contact_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer")
        # While open, upline ("2") moves the customer card so upline owns the recent move (<1h).
        ibo.move_customer_card(contact_id, "contact", move_id=upline_move_id)
        moves.append((ibo, "customer_moves", upline_move_id))

        # Downline downgrades contacts_access from edit -> view.
        apprentice.set_upline_privacy(contacts_access="view")

        # 1. INSERT new contact for downline -> 403/42501
        ins_contact = ibo.insert(
            "people",
            {
                "id": denied_contact_id,
                "workspace_id": WORKSPACE_ID,
                "name": f"Denied Contact {unique_tag}",
                "biz_class": "contact",
                "owner_id": apprentice.persona.person_id,
                "sponsor_id": apprentice.persona.person_id,
            },
            raise_for_status=False,
        )
        _assert_forbidden_42501(ins_contact, context="upline INSERT contact under contacts=view")

        # 2. UPDATE, archive_contact, DELETE on contact -> RLS blocked; owner verifies untouched.
        upd_resp = ibo.update(
            "people",
            {"how_known": "tampered"},
            filters={"id": f"eq.{contact_id}"},
            raise_for_status=False,
        )
        _assert_rls_write_blocked(upd_resp, context="upline UPDATE contact under contacts=view")

        arch_resp = ibo.archive_contact(contact_id, raise_for_status=False)
        _assert_rls_write_blocked(arch_resp, context="upline archive_contact under contacts=view")

        del_resp = ibo.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)
        _assert_rls_write_blocked(del_resp, context="upline DELETE contact under contacts=view")

        owner_check = apprentice.select(
            "people",
            columns="id,how_known,archived_at",
            filters={"id": f"eq.{contact_id}"},
        ).data
        assert len(owner_check) == 1
        assert owner_check[0]["how_known"] != "tampered"
        assert owner_check[0]["archived_at"] is None

        # 3. move_customer_card -> 403/42501
        move_resp = ibo.move_customer_card(contact_id, "first_meeting", raise_for_status=False)
        _assert_forbidden_42501(move_resp, context="upline move_customer_card under contacts=view")

        # 4. D-11a: upline undoing own recent move after edit->view downgrade is blocked!
        undo_resp = ibo.delete(
            "customer_moves",
            filters={"id": f"eq.{upline_move_id}"},
            raise_for_status=False,
        )
        _assert_rls_write_blocked(undo_resp, context="upline customer_moves undo after edit->view")
        assert apprentice.select("customer_moves", columns="id", filters={"id": f"eq.{upline_move_id}"}).data

        # 5. Customer task, note, check-in, and customer sale INSERTs -> all 403/42501.
        _assert_forbidden_42501(
            ibo.insert(
                "card_tasks",
                {
                    "id": f"e2e-dct-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "entry_id": contact_id,
                    "title": "Blocked task",
                    "assignee_id": apprentice.persona.person_id,
                },
                raise_for_status=False,
            ),
            context="upline INSERT customer card_tasks under contacts=view",
        )
        _assert_forbidden_42501(
            ibo.insert(
                "card_notes",
                {
                    "id": f"e2e-dcn-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "entry_id": contact_id,
                    "author_id": ibo.persona.person_id,
                    "body": "Blocked note",
                },
                raise_for_status=False,
            ),
            context="upline INSERT customer card_notes under contacts=view",
        )
        _assert_forbidden_42501(
            ibo.insert(
                "contacts",
                {
                    "id": f"e2e-dci-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "person_id": contact_id,
                    "by_id": ibo.persona.person_id,
                    "date": "2025-05-10",
                    "note": "Blocked check-in",
                    "source": "manual",
                },
                raise_for_status=False,
            ),
            context="upline INSERT customer check-in under contacts=view",
        )
        _assert_forbidden_42501(
            ibo.insert(
                "sales",
                {
                    "id": denied_sale_id,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": "c8",
                    "person_id": apprentice.persona.person_id,
                    "product": "Blocked sale",
                    "date": "2025-05-10",
                    "amount": 50,
                    "pv": 15,
                },
                raise_for_status=False,
            ),
            context="upline INSERT customer sale under contacts=view",
        )
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{denied_sale_id}"}, raise_for_status=False)
        apprentice.delete("people", filters={"id": f"eq.{denied_contact_id}"}, raise_for_status=False)
        _cleanup_moves_lifo(moves)
        if contact_id:
            apprentice.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t2_dual_board_asymmetric_privacy_both_directions(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Single dual-board contact enforces asymmetric privacy independently in both directions."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    apprentice.reset_upline_privacy(raise_for_status=False)

    dual_id: str | None = None
    cmid_1 = f"e2e-dcm1-{unique_tag}"
    pmid_1 = f"e2e-dpm1-{unique_tag}"
    pmid_2 = f"e2e-dpm2-{unique_tag}"
    cmid_2 = f"e2e-dcm2-{unique_tag}"
    ctask_id = f"e2e-dct-{unique_tag}"
    cnote_id = f"e2e-dcn-{unique_tag}"
    ptask_id = f"e2e-dpt-{unique_tag}"
    pnote_id = f"e2e-dpn-{unique_tag}"
    sale_id = f"e2e-ds-{unique_tag}"
    moves: list[tuple[SupabaseSession, str, str]] = []
    try:
        dual_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer", suffix="-dual")
        # Place the single person on BOTH Customer and Recruiting boards with tasks, notes, and a sale.
        apprentice.move_customer_card(dual_id, "contact", move_id=cmid_1)
        moves.append((apprentice, "customer_moves", cmid_1))
        apprentice.move_pipeline_card(dual_id, "contact", move_id=pmid_1)
        moves.append((apprentice, "pipeline_moves", pmid_1))

        apprentice.insert(
            "card_tasks",
            {
                "id": ctask_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": dual_id,
                "title": f"Dual customer task {unique_tag}",
                "assignee_id": apprentice.persona.person_id,
            },
        )
        apprentice.insert(
            "card_notes",
            {
                "id": cnote_id,
                "workspace_id": WORKSPACE_ID,
                "entry_id": dual_id,
                "author_id": apprentice.persona.person_id,
                "body": f"Dual customer note {unique_tag}",
            },
        )
        apprentice.insert(
            "card_tasks",
            {
                "id": ptask_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": dual_id,
                "title": f"Dual recruiting task {unique_tag}",
                "assignee_id": apprentice.persona.person_id,
            },
        )
        apprentice.insert(
            "card_notes",
            {
                "id": pnote_id,
                "workspace_id": WORKSPACE_ID,
                "person_id": dual_id,
                "author_id": apprentice.persona.person_id,
                "body": f"Dual recruiting note {unique_tag}",
            },
        )
        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": dual_id,
                "person_id": apprentice.persona.person_id,
                "product": f"Dual Pack {unique_tag}",
                "date": "2025-05-10",
                "amount": 100,
                "pv": 35,
            },
        )

        # Direction A: contacts='private', recruiting='edit', sales='detailed'.
        apprentice.set_upline_privacy(
            contacts_access="private",
            sales_access="detailed",
            recruiting_access="edit",
        )
        assert ibo.select("people", columns="id", filters={"id": f"eq.{dual_id}"}).data
        assert ibo.select("customer_cards", columns="entry_id", filters={"entry_id": f"eq.{dual_id}"}).data == []
        assert ibo.select("customer_moves", columns="id", filters={"id": f"eq.{cmid_1}"}).data == []
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{ctask_id}"}).data == []
        assert ibo.select("card_notes", columns="id", filters={"id": f"eq.{cnote_id}"}).data == []
        assert ibo.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data == []
        _assert_forbidden_42501(
            ibo.move_customer_card(dual_id, "first_meeting", raise_for_status=False),
            context="dual-board move_customer_card when contacts=private, recruiting=edit",
        )
        # Recruiting track stays fully visible & editable.
        assert ibo.select("pipeline_cards", columns="person_id", filters={"person_id": f"eq.{dual_id}"}).data
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{ptask_id}"}).data
        assert ibo.select("card_notes", columns="id", filters={"id": f"eq.{pnote_id}"}).data
        ibo.move_pipeline_card(dual_id, "first_meeting", move_id=pmid_2)
        moves.append((ibo, "pipeline_moves", pmid_2))

        # Direction B: contacts='edit', recruiting='private', sales='detailed'.
        apprentice.set_upline_privacy(
            contacts_access="edit",
            sales_access="detailed",
            recruiting_access="private",
        )
        assert ibo.select("people", columns="id", filters={"id": f"eq.{dual_id}"}).data
        assert ibo.select("pipeline_cards", columns="person_id", filters={"person_id": f"eq.{dual_id}"}).data == []
        assert ibo.select("pipeline_moves", columns="id", filters={"id": f"eq.{pmid_1}"}).data == []
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{ptask_id}"}).data == []
        assert ibo.select("card_notes", columns="id", filters={"id": f"eq.{pnote_id}"}).data == []
        _assert_forbidden_42501(
            ibo.move_pipeline_card(dual_id, "s-story", raise_for_status=False),
            context="dual-board move_pipeline_card when contacts=edit, recruiting=private",
        )
        # Customer track & sale stay fully visible & editable.
        assert ibo.select("customer_cards", columns="entry_id", filters={"entry_id": f"eq.{dual_id}"}).data
        assert ibo.select("card_tasks", columns="id", filters={"id": f"eq.{ctask_id}"}).data
        assert ibo.select("card_notes", columns="id", filters={"id": f"eq.{cnote_id}"}).data
        assert ibo.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data
        ibo.move_customer_card(dual_id, "first_meeting", move_id=cmid_2)
        moves.append((ibo, "customer_moves", cmid_2))

        # Direction C: both private hides the base people row too -> move RPCs return P0002.
        apprentice.set_upline_privacy(contacts_access="private", recruiting_access="private")
        assert ibo.select("people", columns="id", filters={"id": f"eq.{dual_id}"}).data == []
        _assert_rpc_not_found_p0002(
            ibo.move_pipeline_card(dual_id, "s-story", raise_for_status=False),
            context="dual-board move_pipeline_card when both tracks private",
        )
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)
        _cleanup_moves_lifo(moves)
        if dual_id:
            apprentice.delete("people", filters={"id": f"eq.{dual_id}"}, raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t2_recruiting_view_refuses_undo_and_d3_pure_customer_hijack(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Enforces recruiting move undo block (D-11a) and pure-customer hijack guard (D-3)."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    apprentice.reset_upline_privacy(raise_for_status=False)

    prospect_id: str | None = None
    pure_cust_id: str | None = None
    upline_move_id = f"e2e-upm-{unique_tag}"
    moves: list[tuple[SupabaseSession, str, str]] = []
    try:
        prospect_id = _create_tagged_contact(apprentice, unique_tag, biz_class="prospect", suffix="-p")
        pure_cust_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer", suffix="-c")
        # While open, upline ("2") places prospect on recruiting board (owns the recent move).
        ibo.move_pipeline_card(prospect_id, "contact", move_id=upline_move_id)
        moves.append((ibo, "pipeline_moves", upline_move_id))

        # Downgrade recruiting_access -> 'view'.
        apprentice.set_upline_privacy(contacts_access="edit", recruiting_access="view")

        _assert_forbidden_42501(
            ibo.move_pipeline_card(prospect_id, "first_meeting", raise_for_status=False),
            context="upline move_pipeline_card under recruiting=view",
        )
        _assert_forbidden_42501(
            ibo.insert(
                "card_tasks",
                {
                    "id": f"e2e-dpt-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "person_id": prospect_id,
                    "title": "Blocked recruiting task",
                    "assignee_id": apprentice.persona.person_id,
                },
                raise_for_status=False,
            ),
            context="upline INSERT recruiting card_tasks under recruiting=view",
        )
        _assert_forbidden_42501(
            ibo.insert(
                "card_notes",
                {
                    "id": f"e2e-dpn-{unique_tag}",
                    "workspace_id": WORKSPACE_ID,
                    "person_id": prospect_id,
                    "author_id": ibo.persona.person_id,
                    "body": "Blocked recruiting note",
                },
                raise_for_status=False,
            ),
            context="upline INSERT recruiting card_notes under recruiting=view",
        )
        # D-11a: upline cannot undo own recruiting move after edit->view downgrade.
        undo_resp = ibo.delete(
            "pipeline_moves",
            filters={"id": f"eq.{upline_move_id}"},
            raise_for_status=False,
        )
        _assert_rls_write_blocked(undo_resp, context="upline pipeline_moves undo after edit->view")
        assert apprentice.select("pipeline_moves", columns="id", filters={"id": f"eq.{upline_move_id}"}).data

        # D-3 Escalation Guard: contacts='view', recruiting='edit' must NOT let upline hijack
        # a pure customer onto the recruiting board or mutate biz_class='prospect'.
        apprentice.set_upline_privacy(contacts_access="view", recruiting_access="edit")
        _assert_forbidden_42501(
            ibo.move_pipeline_card(pure_cust_id, "contact", raise_for_status=False),
            context="D-3 hijack pure customer onto recruiting board under contacts=view",
        )
        cls_upd = ibo.update(
            "people",
            {"biz_class": "prospect"},
            filters={"id": f"eq.{pure_cust_id}"},
            raise_for_status=False,
        )
        _assert_rls_write_blocked(cls_upd, context="D-3 UPDATE pure customer biz_class='prospect'")
        owner_row = apprentice.select("people", columns="biz_class", filters={"id": f"eq.{pure_cust_id}"}).data
        assert owner_row and owner_row[0]["biz_class"] == "customer"
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        _cleanup_moves_lifo(moves)
        if prospect_id:
            apprentice.delete("people", filters={"id": f"eq.{prospect_id}"}, raise_for_status=False)
        if pure_cust_id:
            apprentice.delete("people", filters={"id": f"eq.{pure_cust_id}"}, raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t2_sales_totals_only_blocks_writes_and_deputy_cannot_bypass(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Under sales_access='totals_only', upline & deputy cannot read, insert, edit, or delete sales."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    deputy = supabase_client.as_persona("deputy")
    apprentice.reset_upline_privacy(raise_for_status=False)

    sale_id = f"e2e-ts-{unique_tag}"
    blocked_cust_sale_id = f"e2e-blk-c-{unique_tag}"
    blocked_personal_sale_id = f"e2e-blk-p-{unique_tag}"
    try:
        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": "c8",
                "person_id": apprentice.persona.person_id,
                "product": f"Protected Sale {unique_tag}",
                "date": "2025-05-10",
                "amount": 150,
                "pv": 50,
            },
        )
        # Confirm deputy sees Jamal's contacts & sales before privacy is enabled.
        assert deputy.select("people", columns="id", filters={"id": "eq.c8"}).data
        assert deputy.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data

        apprentice.set_upline_privacy(
            contacts_access="private",
            sales_access="totals_only",
            recruiting_access="private",
        )

        # Upline ("2") cannot insert (customer or personal order), update, or delete downline sales.
        _assert_forbidden_42501(
            ibo.insert(
                "sales",
                {
                    "id": blocked_cust_sale_id,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": "c8",
                    "person_id": apprentice.persona.person_id,
                    "product": "Blocked customer order",
                    "date": "2025-05-11",
                    "amount": 40,
                    "pv": 10,
                },
                raise_for_status=False,
            ),
            context="upline INSERT customer sale under totals_only",
        )
        _assert_forbidden_42501(
            ibo.insert(
                "sales",
                {
                    "id": blocked_personal_sale_id,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": apprentice.persona.person_id,
                    "person_id": apprentice.persona.person_id,
                    "product": "Blocked personal order",
                    "date": "2025-05-11",
                    "amount": 40,
                    "pv": 10,
                },
                raise_for_status=False,
            ),
            context="upline INSERT personal order under totals_only",
        )
        _assert_rls_write_blocked(
            ibo.update("sales", {"amount": 9999}, filters={"id": f"eq.{sale_id}"}, raise_for_status=False),
            context="upline UPDATE sale under totals_only",
        )
        _assert_rls_write_blocked(
            ibo.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False),
            context="upline DELETE sale under totals_only",
        )

        # Deputy ("6") cannot bypass any of the three privacy axes.
        assert deputy.select("people", columns="id", filters={"id": "eq.c8"}).data == []
        assert deputy.select("people", columns="id", filters={"id": "eq.le-4-9"}).data == []
        assert deputy.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
        assert deputy.select("pipeline_cards", columns="person_id", filters={"person_id": "eq.9"}).data == []
        _assert_rls_write_blocked(
            deputy.update("sales", {"amount": 1}, filters={"id": f"eq.{sale_id}"}, raise_for_status=False),
            context="deputy UPDATE sale under totals_only",
        )

        # Owner confirms sale is completely intact.
        own_sale = apprentice.select("sales", columns="id,amount,pv", filters={"id": f"eq.{sale_id}"}).data
        assert len(own_sale) == 1 and float(own_sale[0]["amount"]) == 150.0
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        for sid in (sale_id, blocked_cust_sale_id, blocked_personal_sale_id):
            apprentice.delete("sales", filters={"id": f"eq.{sid}"}, raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F6")
@pytest.mark.mode("supabase")
def test_f6_t2_move_rpcs_p0002_and_multi_hop_and_crossline_isolation(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Invisible/crossline move RPCs return P0002; multi-hop privacy never masks deeper downlines."""
    new_apprentice = supabase_client.as_persona("new_apprentice")
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")

    apprentice.reset_upline_privacy(raise_for_status=False)
    new_apprentice.reset_upline_privacy(raise_for_status=False)
    try:
        # 1. Crossline isolation even with open defaults.
        crossline_contacts = SEEDED_FIXTURES["crossline_isolation"]["invisible_to_ibo"]["contact_ids"]
        assert (
            ibo.select(
                "people",
                columns="id",
                filters={"id": f"in.({','.join(crossline_contacts)})"},
            ).data
            == []
        )
        _assert_rpc_not_found_p0002(
            ibo.move_pipeline_card("10", "contact", raise_for_status=False),
            context="crossline move_pipeline_card on contact 10",
        )

        # 2. Private downline contacts & prospects return P0002 on move RPCs,
        # while deeper downline ("700")'s contacts stay visible to uplines ("2", "1").
        apprentice.set_upline_privacy(contacts_access="private", recruiting_access="private")
        _assert_rpc_not_found_p0002(
            ibo.move_customer_card("c8", "first_meeting", raise_for_status=False),
            context="move_customer_card on private c8",
        )
        _assert_rpc_not_found_p0002(
            ibo.move_pipeline_card("9", "s-story", raise_for_status=False),
            context="move_pipeline_card on fully private prospect 9",
        )
        assert ibo.select("people", columns="id", filters={"id": "eq.c11"}).data
        assert leader.select("people", columns="id", filters={"id": "eq.c11"}).data

        # 3. Flip: apprentice open, new_apprentice private -> c11 hidden from 4/2/1, c8 visible to 2/1.
        apprentice.reset_upline_privacy()
        new_apprentice.set_upline_privacy(contacts_access="private", sales_access="totals_only")
        for upline in (apprentice, ibo, leader):
            assert upline.select("people", columns="id", filters={"id": "eq.c11"}).data == []
            assert upline.select("sales", columns="id", filters={"person_id": "eq.700"}).data == []
        assert ibo.select("people", columns="id", filters={"id": "eq.c8"}).data
        assert leader.select("people", columns="id", filters={"id": "eq.c8"}).data
    finally:
        new_apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.reset_upline_privacy(raise_for_status=False)


# ===========================================================================
# F7 — downline_monthly_sales_totals() RPC & Growth Path PV (6 T1 + 6 T2)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t1_rpc_returns_exact_schema_and_multi_month_aggregates(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """RPC returns exact 5-column YYYY-MM aggregates summing customer & personal sales across months."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    apprentice.reset_upline_privacy(raise_for_status=False)

    contact_id: str | None = None
    sale_id_1 = f"e2e-s1-{unique_tag}"
    sale_id_2 = f"e2e-s2-{unique_tag}"
    sale_id_3 = f"e2e-s3-{unique_tag}"
    personal_sale_id = f"e2e-ps-{unique_tag}"
    try:
        contact_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer")
        base_ibo = _totals_map(ibo.downline_monthly_sales_totals())
        base_leader = _totals_map(leader.downline_monthly_sales_totals())

        # Fixed historical months avoid calendar-month rollover flakiness.
        apprentice.insert(
            "sales",
            [
                {
                    "id": sale_id_1,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": contact_id,
                    "person_id": apprentice.persona.person_id,
                    "product": f"May Pack A {unique_tag}",
                    "date": "2025-05-10",
                    "amount": 150,
                    "pv": 50,
                },
                {
                    "id": sale_id_2,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": contact_id,
                    "person_id": apprentice.persona.person_id,
                    "product": f"May Pack B {unique_tag}",
                    "date": "2025-05-20",
                    "amount": 225,
                    "pv": 75,
                },
                {
                    "id": sale_id_3,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": contact_id,
                    "person_id": apprentice.persona.person_id,
                    "product": f"June Pack {unique_tag}",
                    "date": "2025-06-15",
                    "amount": 120,
                    "pv": 40,
                },
                {
                    "id": personal_sale_id,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": apprentice.persona.person_id,
                    "person_id": apprentice.persona.person_id,
                    "product": f"Personal May Pack {unique_tag}",
                    "date": "2025-05-25",
                    "amount": 90,
                    "pv": 30,
                },
            ],
        )

        for reader, baseline in ((ibo, base_ibo), (leader, base_leader)):
            rows = reader.downline_monthly_sales_totals()
            assert rows
            for row in rows:
                assert set(row.keys()) == _TOTALS_EXPECTED_KEYS
                assert _MONTH_RE.match(str(row["month"]))

            after = _totals_map(rows)
            may_b_pv, may_b_amt, may_b_cnt = baseline.get(("4", "2025-05"), (0.0, 0.0, 0))
            may_a_pv, may_a_amt, may_a_cnt = after[("4", "2025-05")]
            assert abs((may_a_pv - may_b_pv) - 155.0) < 1e-6
            assert abs((may_a_amt - may_b_amt) - 465.0) < 1e-6
            assert may_a_cnt - may_b_cnt == 3

            jun_b_pv, jun_b_amt, jun_b_cnt = baseline.get(("4", "2025-06"), (0.0, 0.0, 0))
            jun_a_pv, jun_a_amt, jun_a_cnt = after[("4", "2025-06")]
            assert abs((jun_a_pv - jun_b_pv) - 40.0) < 1e-6
            assert abs((jun_a_amt - jun_b_amt) - 120.0) < 1e-6
            assert jun_a_cnt - jun_b_cnt == 1
    finally:
        for sid in (sale_id_1, sale_id_2, sale_id_3, personal_sale_id):
            apprentice.delete("sales", filters={"id": f"eq.{sid}"}, raise_for_status=False)
        if contact_id:
            apprentice.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t1_rpc_snapshot_identical_and_live_delta_under_totals_only(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Monthly totals stay 100% identical under totals_only + private contacts and update live."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    apprentice.reset_upline_privacy(raise_for_status=False)

    sale_id = f"e2e-live-{unique_tag}"
    try:
        ibo_before = _totals_for_person(ibo.downline_monthly_sales_totals(), "4")
        leader_before = _totals_for_person(leader.downline_monthly_sales_totals(), "4")
        assert ibo_before == leader_before
        assert len(ibo_before) >= 1

        apprentice.set_upline_privacy(contacts_access="private", sales_access="totals_only")

        assert ibo.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
        assert leader.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
        assert _totals_for_person(ibo.downline_monthly_sales_totals(), "4") == ibo_before
        assert _totals_for_person(leader.downline_monthly_sales_totals(), "4") == leader_before

        # Insert a live sale under totals_only and verify immediate exact delta.
        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": "c8",
                "person_id": apprentice.persona.person_id,
                "product": f"Live Totals Pack {unique_tag}",
                "date": "2025-05-14",
                "amount": 310,
                "pv": 125,
            },
        )
        assert ibo.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data == []

        b_pv, b_amt, b_cnt = ibo_before.get("2025-05", (0.0, 0.0, 0))
        a_pv, a_amt, a_cnt = _totals_for_person(ibo.downline_monthly_sales_totals(), "4")["2025-05"]
        assert abs((a_pv - b_pv) - 125.0) < 1e-6
        assert abs((a_amt - b_amt) - 310.0) < 1e-6
        assert a_cnt - b_cnt == 1
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t1_archived_contact_historical_sales_preserved_in_totals(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Archiving a customer (A5) preserves historical sales in downline_monthly_sales_totals()."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    apprentice.reset_upline_privacy(raise_for_status=False)

    contact_id: str | None = None
    sale_id = f"e2e-arch-s-{unique_tag}"
    try:
        contact_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer")
        base_map = _totals_for_person(ibo.downline_monthly_sales_totals(), "4")
        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": contact_id,
                "person_id": apprentice.persona.person_id,
                "product": f"Archived History Pack {unique_tag}",
                "date": "2025-05-12",
                "amount": 240,
                "pv": 80,
            },
        )

        before_archive = _totals_for_person(ibo.downline_monthly_sales_totals(), "4")
        b_pv, b_amt, b_cnt = base_map.get("2025-05", (0.0, 0.0, 0))
        mid_pv, mid_amt, mid_cnt = before_archive["2025-05"]
        assert abs((mid_pv - b_pv) - 80.0) < 1e-6
        assert abs((mid_amt - b_amt) - 240.0) < 1e-6
        assert mid_cnt - b_cnt == 1

        # Archive contact -> verify archived_at set AND RPC totals 100% identical under detailed.
        arch_resp = apprentice.archive_contact(contact_id)
        assert arch_resp.data and arch_resp.data[0]["archived_at"] is not None
        assert _totals_for_person(ibo.downline_monthly_sales_totals(), "4") == before_archive

        # Also toggle sales_access='totals_only' -> granular sales hidden, archived PV still preserved!
        apprentice.set_upline_privacy(sales_access="totals_only")
        assert ibo.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data == []
        assert _totals_for_person(ibo.downline_monthly_sales_totals(), "4") == before_archive
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)
        if contact_id:
            apprentice.restore_contact(contact_id, raise_for_status=False)
            apprentice.delete("people", filters={"id": f"eq.{contact_id}"}, raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t1_multi_tier_chain_and_deputy_aggregates(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Multi-tier chain (leader/deputy -> ibo -> apprentice -> new_apprentice) scopes totals accurately."""
    new_apprentice = supabase_client.as_persona("new_apprentice")
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    deputy = supabase_client.as_persona("deputy")

    new_apprentice.reset_upline_privacy(raise_for_status=False)
    apprentice.reset_upline_privacy(raise_for_status=False)
    try:
        new_apprentice.set_upline_privacy(sales_access="totals_only")
        apprentice.set_upline_privacy(sales_access="totals_only")

        leader_ids = {str(r["person_id"]) for r in leader.downline_monthly_sales_totals()}
        deputy_ids = {str(r["person_id"]) for r in deputy.downline_monthly_sales_totals()}
        ibo_ids = {str(r["person_id"]) for r in ibo.downline_monthly_sales_totals()}
        appr_ids = {str(r["person_id"]) for r in apprentice.downline_monthly_sales_totals()}
        new_appr_ids = {str(r["person_id"]) for r in new_apprentice.downline_monthly_sales_totals()}

        assert {"1", "2", "4", "700"}.issubset(leader_ids)
        assert {"1", "2", "4", "700"}.issubset(deputy_ids)
        assert {"2", "4", "700"}.issubset(ibo_ids)
        assert {"4", "700"}.issubset(appr_ids)
        assert new_appr_ids == {"700"}

        # Granular sales remain hidden for restricted downlines.
        assert leader.select("sales", columns="id", filters={"person_id": "in.(4,700)"}).data == []
        assert deputy.select("sales", columns="id", filters={"person_id": "in.(4,700)"}).data == []
        assert ibo.select("sales", columns="id", filters={"person_id": "in.(4,700)"}).data == []
    finally:
        new_apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.reset_upline_privacy(raise_for_status=False)


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t1_growth_path_ui_preserves_upline_group_pv_under_totals_only(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Growth Path UI (/people/1 Ruby Group PV & /people/4 CoachSheet PV) preserves PV under totals_only."""
    apprentice = supabase_client.as_persona("apprentice")
    leader_sess = supabase_client.as_persona("leader")
    apprentice.reset_upline_privacy(raise_for_status=False)

    sale_id = f"e2e-ui-pv-{unique_tag}"
    delta_pv = 123
    contact_id_ref: list[str] = []

    # Open browser session and register cleanup BEFORE inserting any DB records.
    leader_driver = app_session("leader")

    def _cleanup() -> None:
        apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)
        if contact_id_ref:
            apprentice.delete("people", filters={"id": f"eq.{contact_id_ref[0]}"}, raise_for_status=False)

    leader_driver.add_cleanup(_cleanup)

    # Derive the 1st of the browser's local current month so sale_date is always inside thisMonth
    # and <= localDate() across every timezone and month-end boundary.
    sale_date: str = leader_driver.page.evaluate(
        "() => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-01`; }"
    )

    # Read baseline current-month Group PV on /people/1 ("Ruby", target=15,000, unclamped & visible
    # on Maria's own profile) and downline sales PV on /people/4 (CoachSheet -> Logged from sales).
    leader_driver.open_person("1")
    baseline_group_pv = _read_growth_path_milestone_pv(
        leader_driver.page, "Ruby", "Group PV this month"
    )
    leader_driver.open_person("4")
    baseline_downline_pv = _read_coach_sheet_logged_pv(leader_driver)

    # Apprentice logs a current-month sale and switches to totals_only + contacts private.
    contact_id = _create_tagged_contact(apprentice, unique_tag, biz_class="customer")
    contact_id_ref.append(contact_id)
    apprentice.insert(
        "sales",
        {
            "id": sale_id,
            "workspace_id": WORKSPACE_ID,
            "customer_id": contact_id,
            "person_id": apprentice.persona.person_id,
            "product": f"UI Growth Pack {unique_tag}",
            "date": sale_date,
            "amount": 369,
            "pv": delta_pv,
        },
    )
    apprentice.set_upline_privacy(contacts_access="private", sales_access="totals_only")

    # Confirm granular sale is invisible via PostgREST.
    assert leader_sess.select("sales", columns="id", filters={"id": f"eq.{sale_id}"}).data == []

    # Reload upline's browser views and verify exact +123 PV delta on both screens.
    leader_driver.open_person("1")
    after_group_pv = _read_growth_path_milestone_pv(
        leader_driver.page, "Ruby", "Group PV this month"
    )
    assert abs((after_group_pv - baseline_group_pv) - delta_pv) < 1e-6, (
        f"Expected Group PV {baseline_group_pv + delta_pv}, got {after_group_pv}"
    )

    leader_driver.open_person("4")
    after_downline_pv = _read_coach_sheet_logged_pv(leader_driver)
    assert abs((after_downline_pv - baseline_downline_pv) - delta_pv) < 1e-6, (
        f"Expected downline logged PV {baseline_downline_pv + delta_pv}, got {after_downline_pv}"
    )

    leader_driver.assert_healthy()
    assert_page_brand_neutral(leader_driver.page)
    leader_driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(
            get_persona("apprentice").name,
            get_persona("leader").name,
            *SEEDED_SECRET_IDS,
        ),
    )


@pytest.mark.tier1
@pytest.mark.feature("F7")
@pytest.mark.visual
def test_f7_t1_growth_path_ui_renders_pv_on_home_and_profile(
    app_session: Callable[..., AppDriver],
) -> None:
    """Home NextMilestoneCard and ProfilePathCard render PV progress cleanly in both modes."""
    driver = app_session("apprentice")
    persona = get_persona("apprentice")

    driver.goto("/")
    home_card = (
        driver.page.locator("section")
        .filter(
            has=driver.page.get_by_role(
                "heading", name=re.compile(r"Your next milestone|Your growth path", re.IGNORECASE)
            )
        )
        .first
    )
    home_card.wait_for(state="visible", timeout=15_000)
    assert re.search(r"\bPV\b", home_card.inner_text()), "Home growth milestone card must show PV"
    driver.assert_healthy()

    driver.open_person(persona.person_id)
    tablist = driver.page.get_by_role(
        "tablist", name=re.compile(r"Growth path milestones", re.IGNORECASE)
    )
    tablist.first.wait_for(state="visible", timeout=15_000)
    growth_card = driver.page.locator("section").filter(has=tablist.first).first
    panel = growth_card.get_by_role("tabpanel").first

    tablist.first.get_by_role("tab", name=re.compile(r"Core 150", re.IGNORECASE)).first.click()
    panel.wait_for(state="visible", timeout=10_000)
    assert re.search(r"\bPV\b", panel.inner_text())

    tablist.first.get_by_role("tab", name=re.compile(r"Bronze foundation", re.IGNORECASE)).first.click()
    panel.get_by_text(re.compile(r"Group PV this month", re.IGNORECASE)).first.wait_for(
        state="visible", timeout=10_000
    )
    assert re.search(
        r"Group PV this month",
        panel.inner_text(),
        flags=re.IGNORECASE,
    )

    driver.assert_healthy()
    assert_page_brand_neutral(driver.page)
    forbidden_values = tuple(
        val
        for val in (
            persona.name,
            persona.email,
            persona.crm_email,
            persona.phone,
            *SEEDED_SECRET_IDS,
        )
        if val
    )
    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=forbidden_values,
    )


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t2_blocks_anon_and_invalid_jwt(e2e_config: E2EConfig) -> None:
    """Unauthenticated anon calls return 401/42501 and malformed JWTs return 401/PGRST301."""
    anon_resp = _anon_postgrest(e2e_config, "POST", "rpc/downline_monthly_sales_totals", {})
    assert anon_resp.status == 401 and anon_resp.error_code == "42501", (
        f"Expected anon 401/42501, got {anon_resp.status}/{anon_resp.error_code!r}"
    )

    bad_jwt_resp = _anon_postgrest(
        e2e_config,
        "POST",
        "rpc/downline_monthly_sales_totals",
        {},
        auth_token="eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmb3JnZWQifQ.invalidsig",
    )
    assert bad_jwt_resp.status == 401 and bad_jwt_resp.error_code == "PGRST301", (
        f"Expected malformed JWT 401/PGRST301, got {bad_jwt_resp.status}/{bad_jwt_resp.error_code!r}"
    )


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t2_candidate_receives_empty_totals(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Candidate ('20') receives HTTP 200 with empty list [] from downline_monthly_sales_totals()."""
    candidate = supabase_client.as_persona("candidate")
    resp = candidate.rpc("downline_monthly_sales_totals", {}, raise_for_status=False)
    assert resp.status == 200 and resp.data == [], (
        f"Expected candidate to get 200/[], got {resp.status}/{resp.data!r}"
    )


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t2_excludes_crossline_and_uplines(
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Totals RPC strictly excludes uplines and crossline team members for ibo, apprentice, leaf."""
    ibo = supabase_client.as_persona("ibo")
    apprentice = supabase_client.as_persona("apprentice")
    new_apprentice = supabase_client.as_persona("new_apprentice")

    ibo_ids = {str(r["person_id"]) for r in ibo.downline_monthly_sales_totals()}
    appr_ids = {str(r["person_id"]) for r in apprentice.downline_monthly_sales_totals()}
    new_appr_ids = {str(r["person_id"]) for r in new_apprentice.downline_monthly_sales_totals()}

    # Positive expected membership prevents vacuous passes if the RPC ever returns [].
    assert {"2", "4"}.issubset(ibo_ids), f"Expected ibo totals to include 2 & 4, got {ibo_ids!r}"
    assert "4" in appr_ids, f"Expected apprentice totals to include 4, got {appr_ids!r}"
    assert "700" in new_appr_ids, f"Expected new_apprentice totals to include 700, got {new_appr_ids!r}"

    ibo_forbidden = set(SEEDED_FIXTURES["crossline_isolation"]["invisible_to_ibo"]["team_ids"])
    appr_forbidden = set(SEEDED_FIXTURES["crossline_isolation"]["invisible_to_apprentice"]["team_ids"])
    new_appr_forbidden = set(
        SEEDED_FIXTURES["crossline_isolation"]["invisible_to_new_apprentice"]["team_ids"]
    )

    assert ibo_ids.isdisjoint(ibo_forbidden), f"ibo leaked forbidden IDs: {ibo_ids & ibo_forbidden}"
    assert appr_ids.isdisjoint(appr_forbidden), (
        f"apprentice leaked forbidden IDs: {appr_ids & appr_forbidden}"
    )
    assert new_appr_ids.isdisjoint(new_appr_forbidden), (
        f"new_apprentice leaked forbidden IDs: {new_appr_ids & new_appr_forbidden}"
    )
    assert new_appr_ids <= {"700"}


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t2_omits_zero_sales_downlines_and_never_leaks_pii(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """0-sales downlines are omitted (not zero-filled) and RPC never leaks customer PII or products."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    leader = supabase_client.as_persona("leader")
    apprentice.reset_upline_privacy(raise_for_status=False)

    sentinel_product = f"SentinelProduct-{unique_tag}"
    sale_id = f"e2e-pii-s-{unique_tag}"
    try:
        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": "c8",
                "person_id": apprentice.persona.person_id,
                "product": sentinel_product,
                "date": "2025-05-15",
                "amount": 95,
                "pv": 32,
            },
        )
        apprentice.set_upline_privacy(contacts_access="private", sales_access="totals_only")

        for reader in (apprentice, ibo, leader):
            rows = reader.downline_monthly_sales_totals()
            returned_ids = {str(r["person_id"]) for r in rows}
            assert "4" in returned_ids, (
                f"Expected active downline '4' in totals for {reader.persona.key}, got {returned_ids!r}"
            )
            for zero_id in _ZERO_SALES_DOWNLINES_OF_APPRENTICE:
                assert zero_id not in returned_ids, (
                    f"0-sales downline {zero_id!r} should be omitted for {reader.persona.key}"
                )
            for row in rows:
                assert set(row.keys()) == _TOTALS_EXPECTED_KEYS

        serialized = json.dumps(ibo.downline_monthly_sales_totals())
        assert sentinel_product not in serialized
        assert "Kofi Mensah" not in serialized
        assert '"c8"' not in serialized
        for secret_id in SEEDED_SECRET_IDS:
            assert secret_id not in serialized
    finally:
        apprentice.reset_upline_privacy(raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t2_zero_pv_and_fractional_amount_boundary_aggregation(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Zero-PV / fractional-amount and fractional-PV / zero-amount sales aggregate without drift."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    apprentice.reset_upline_privacy(raise_for_status=False)

    sale_a = f"e2e-frac-a-{unique_tag}"
    sale_b = f"e2e-frac-b-{unique_tag}"
    try:
        apprentice.set_upline_privacy(sales_access="totals_only")
        base_pv, base_amt, base_cnt = _totals_for_person(
            ibo.downline_monthly_sales_totals(), "4"
        ).get("2025-07", (0.0, 0.0, 0))

        apprentice.insert(
            "sales",
            [
                {
                    "id": sale_a,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": "c8",
                    "person_id": apprentice.persona.person_id,
                    "product": f"Zero PV Pack {unique_tag}",
                    "date": "2025-07-10",
                    "amount": 19.95,
                    "pv": 0,
                },
                {
                    "id": sale_b,
                    "workspace_id": WORKSPACE_ID,
                    "customer_id": "c8",
                    "person_id": apprentice.persona.person_id,
                    "product": f"Zero Amt Pack {unique_tag}",
                    "date": "2025-07-11",
                    "amount": 0,
                    "pv": 12.5,
                },
            ],
        )

        after_pv, after_amt, after_cnt = _totals_for_person(
            ibo.downline_monthly_sales_totals(), "4"
        )["2025-07"]
        assert abs((after_pv - base_pv) - 12.5) < 1e-6
        assert abs((after_amt - base_amt) - 19.95) < 1e-6
        assert after_cnt - base_cnt == 2
    finally:
        apprentice.delete("sales", filters={"id": f"eq.{sale_a}"}, raise_for_status=False)
        apprentice.delete("sales", filters={"id": f"eq.{sale_b}"}, raise_for_status=False)
        apprentice.reset_upline_privacy(raise_for_status=False)


@pytest.mark.tier2
@pytest.mark.feature("F7")
@pytest.mark.mode("supabase")
def test_f7_t2_deleted_sale_immediately_subtracts_from_rpc_totals(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Deleting a sale immediately restores baseline totals with no stale cache or orphan 0-row."""
    apprentice = supabase_client.as_persona("apprentice")
    ibo = supabase_client.as_persona("ibo")
    apprentice.reset_upline_privacy(raise_for_status=False)

    sale_id = f"e2e-del-s-{unique_tag}"
    try:
        apprentice.set_upline_privacy(sales_access="totals_only")
        before_all = _totals_for_person(ibo.downline_monthly_sales_totals(), "4")
        base_pv, base_amt, base_cnt = before_all.get("2025-08", (0.0, 0.0, 0))

        apprentice.insert(
            "sales",
            {
                "id": sale_id,
                "workspace_id": WORKSPACE_ID,
                "customer_id": "c8",
                "person_id": apprentice.persona.person_id,
                "product": f"Temp Sale {unique_tag}",
                "date": "2025-08-12",
                "amount": 500,
                "pv": 250,
            },
        )
        mid_pv, mid_amt, mid_cnt = _totals_for_person(
            ibo.downline_monthly_sales_totals(), "4"
        )["2025-08"]
        assert abs((mid_pv - base_pv) - 250.0) < 1e-6
        assert abs((mid_amt - base_amt) - 500.0) < 1e-6
        assert mid_cnt - base_cnt == 1

        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"})
        after_all = _totals_for_person(ibo.downline_monthly_sales_totals(), "4")
        assert after_all == before_all
    finally:
        apprentice.delete("sales", filters={"id": f"eq.{sale_id}"}, raise_for_status=False)
        apprentice.reset_upline_privacy(raise_for_status=False)


# ===========================================================================
# F8 — Settings UplinePrivacyCard ("What your upline can see") (6 T1 + 6 T2)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.visual
def test_f8_t1_settings_card_open_defaults_plain_labels_and_themes(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """UplinePrivacyCard shows plain labels with open defaults across Light, Dark, and Glass themes."""
    driver = app_session("apprentice")
    _setup_and_register_privacy_reset(driver, supabase_client, "apprentice")
    driver.open_settings()

    contacts_row = _privacy_row(driver.page, "Contacts")
    sales_row = _privacy_row(driver.page, "Sales")
    recruiting_row = _privacy_row(driver.page, "Recruiting")

    _assert_privacy_options_available(
        driver.page, contacts_row, ("View & edit", "View only", "Private")
    )
    _assert_privacy_options_available(
        driver.page, recruiting_row, ("View & edit", "View only", "Private")
    )
    _assert_privacy_options_available(
        driver.page, sales_row, ("Detailed orders & amounts", "Monthly totals only")
    )

    assert _is_privacy_option_selected(contacts_row, "View & edit")
    assert _is_privacy_option_selected(sales_row, "Detailed orders & amounts")
    assert _is_privacy_option_selected(recruiting_row, "View & edit")

    theme_matrix: tuple[tuple[Literal["light", "dark"], bool, Literal["no-preference", "reduce"]], ...] = (
        ("light", False, "no-preference"),
        ("dark", False, "no-preference"),
        ("light", True, "no-preference"),
        ("dark", True, "reduce"),
    )
    for theme, glass, motion in theme_matrix:
        driver.set_theme(theme, glass=glass, reduced_motion=motion)
        assert _privacy_card(driver.page).is_visible()
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)


@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f8_t1_toggle_all_three_controls_independently_and_persist_reload(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Contacts, Sales, and Recruiting toggle independently and persist across full reload."""
    driver = app_session("apprentice")
    _setup_and_register_privacy_reset(driver, supabase_client, "apprentice")

    driver.open_settings()
    _select_privacy_option(driver.page, "Contacts", "View only")
    assert _is_privacy_option_selected(_privacy_row(driver.page, "Recruiting"), "View & edit")

    _select_privacy_option(driver.page, "Sales", "Monthly totals only")
    _select_privacy_option(driver.page, "Recruiting", "Private")
    assert _is_privacy_option_selected(_privacy_row(driver.page, "Contacts"), "View only")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="view",
        sales="totals_only",
        recruiting="private",
    )

    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Contacts", "View only")
    _wait_privacy_option_selected(driver.page, "Sales", "Monthly totals only")
    _wait_privacy_option_selected(driver.page, "Recruiting", "Private")

    # Restore defaults and verify clean persistence after reload.
    _select_privacy_option(driver.page, "Contacts", "View & edit")
    _select_privacy_option(driver.page, "Sales", "Detailed orders & amounts")
    _select_privacy_option(driver.page, "Recruiting", "View & edit")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="edit",
        sales="detailed",
        recruiting="edit",
    )

    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Contacts", "View & edit")
    _wait_privacy_option_selected(driver.page, "Sales", "Detailed orders & amounts")
    _wait_privacy_option_selected(driver.page, "Recruiting", "View & edit")
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.mode("supabase")
def test_f8_t1_multi_session_contacts_private_hides_and_restores_in_upline_ui(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Downline toggling Contacts Private immediately hides Kofi Mensah (c8) in upline's /people UI."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    apprentice_sess.reset_upline_privacy(raise_for_status=False)

    appr_driver = app_session("apprentice")
    ibo_driver = app_session("ibo")
    appr_driver.add_cleanup(lambda: apprentice_sess.reset_upline_privacy(raise_for_status=False))

    kofi_name = SEEDED_FIXTURES["customers"]["c8"]["name"]
    julia_name = SEEDED_FIXTURES["customers"]["c5"]["name"]

    # Baseline: upline sees Kofi Mensah in /people Contacts.
    ibo_driver.open_people(seg="contacts")
    ibo_driver.page.get_by_text(kofi_name, exact=False).first.wait_for(state="visible", timeout=15_000)

    # Downline switches Contacts -> Private via UI.
    appr_driver.open_settings()
    _select_privacy_option(appr_driver.page, "Contacts", "Private")
    _wait_for_privacy_db_state(
        apprentice_sess, contacts="private", sales="detailed", recruiting="edit"
    )

    # Upline reloads /people -> anchor on still-visible Julia Stern (c5) before asserting Kofi hidden!
    ibo_driver.open_people(seg="contacts")
    ibo_driver.page.get_by_text(julia_name, exact=False).first.wait_for(state="visible", timeout=15_000)
    assert ibo_driver.page.get_by_text(kofi_name, exact=False).count() == 0

    # Downline switches Contacts back to View & edit -> Kofi Mensah reappears immediately.
    _select_privacy_option(appr_driver.page, "Contacts", "View & edit")
    _wait_for_privacy_db_state(
        apprentice_sess, contacts="edit", sales="detailed", recruiting="edit"
    )
    ibo_driver.open_people(seg="contacts")
    ibo_driver.page.get_by_text(kofi_name, exact=False).first.wait_for(state="visible", timeout=15_000)

    appr_driver.assert_healthy()
    ibo_driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.mode("supabase")
def test_f8_t1_multi_session_contacts_view_only_disables_upline_edit_on_profile(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Downline toggling Contacts View only removes or disables upline edit controls on /people/c8."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    apprentice_sess.reset_upline_privacy(raise_for_status=False)

    appr_driver = app_session("apprentice")
    ibo_driver = app_session("ibo")
    appr_driver.add_cleanup(lambda: apprentice_sess.reset_upline_privacy(raise_for_status=False))

    kofi_name = SEEDED_FIXTURES["customers"]["c8"]["name"]

    def _open_kofi_details_and_find_edit(driver: AppDriver) -> Locator:
        driver.open_person("c8")
        driver.page.get_by_text(kofi_name, exact=False).first.wait_for(state="visible", timeout=15_000)
        details_tab = driver.page.get_by_role("tab", name=re.compile(r"^Details$", re.IGNORECASE))
        if details_tab.count() > 0 and details_tab.first.is_visible():
            details_tab.first.click()
        main = driver.page.locator("main#main")
        main.get_by_role("heading", name=re.compile(r"^Details$", re.IGNORECASE)).first.wait_for(
            state="visible", timeout=10_000
        )
        return main.get_by_role("button", name=re.compile(r"^Edit$", re.IGNORECASE))

    # Baseline under open defaults: upline can edit Kofi Mensah's profile details.
    edit_before = _open_kofi_details_and_find_edit(ibo_driver)
    edit_before.first.wait_for(state="visible", timeout=10_000)
    assert edit_before.first.is_enabled()

    # Downline switches Contacts -> View only via UI.
    appr_driver.open_settings()
    _select_privacy_option(appr_driver.page, "Contacts", "View only")
    _wait_for_privacy_db_state(
        apprentice_sess, contacts="view", sales="detailed", recruiting="edit"
    )

    # Upline can still view Kofi Mensah, but Edit control is absent or disabled.
    edit_view_only = _open_kofi_details_and_find_edit(ibo_driver)
    assert (
        edit_view_only.count() == 0
        or not edit_view_only.first.is_visible()
        or edit_view_only.first.is_disabled()
    ), "Upline must not have an enabled Edit button on /people/c8 under contacts_access='view'"

    # Restore View & edit -> Edit button becomes enabled again.
    _select_privacy_option(appr_driver.page, "Contacts", "View & edit")
    _wait_for_privacy_db_state(
        apprentice_sess, contacts="edit", sales="detailed", recruiting="edit"
    )
    edit_restored = _open_kofi_details_and_find_edit(ibo_driver)
    edit_restored.first.wait_for(state="visible", timeout=10_000)
    assert edit_restored.first.is_enabled()

    appr_driver.assert_healthy()
    ibo_driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F8")
@pytest.mark.mode("supabase")
def test_f8_t1_sales_monthly_totals_only_ui_syncs_db_and_preserves_rpc(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Sales 'Monthly totals only' UI toggle syncs to DB, enforces RLS, and preserves totals RPC."""
    apprentice_sess = supabase_client.as_persona("apprentice")
    ibo_sess = supabase_client.as_persona("ibo")
    apprentice_sess.reset_upline_privacy(raise_for_status=False)

    baseline_totals = _totals_for_person(ibo_sess.downline_monthly_sales_totals(), "4")
    assert len(baseline_totals) >= 1

    driver = app_session("apprentice")
    driver.add_cleanup(lambda: apprentice_sess.reset_upline_privacy(raise_for_status=False))

    driver.open_settings()
    _select_privacy_option(driver.page, "Sales", "Monthly totals only")
    _wait_for_privacy_db_state(
        apprentice_sess, contacts="edit", sales="totals_only", recruiting="edit"
    )

    # Reload confirms persistence; live RLS hides granular sales while RPC stays exact.
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Sales", "Monthly totals only")
    assert ibo_sess.select("sales", columns="id", filters={"person_id": "eq.4"}).data == []
    assert _totals_for_person(ibo_sess.downline_monthly_sales_totals(), "4") == baseline_totals

    # Restore via UI and verify upline immediately regains granular sales visibility.
    _select_privacy_option(driver.page, "Sales", "Detailed orders & amounts")
    _wait_for_privacy_db_state(
        apprentice_sess, contacts="edit", sales="detailed", recruiting="edit"
    )
    assert len(ibo_sess.select("sales", columns="id", filters={"person_id": "eq.4"}).data) >= 1
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f8_t1_new_apprentice_configures_upline_privacy_in_settings(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Starter-tier new_apprentice ('700') sees and persists UplinePrivacyCard choices."""
    driver = app_session("new_apprentice")
    _setup_and_register_privacy_reset(driver, supabase_client, "new_apprentice")

    driver.open_settings()
    assert _privacy_card(driver.page).is_visible()

    _select_privacy_option(driver.page, "Contacts", "View only")
    _select_privacy_option(driver.page, "Sales", "Monthly totals only")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "new_apprentice",
        contacts="view",
        sales="totals_only",
        recruiting="edit",
    )

    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Contacts", "View only")
    _wait_privacy_option_selected(driver.page, "Sales", "Monthly totals only")

    _select_privacy_option(driver.page, "Contacts", "View & edit")
    _select_privacy_option(driver.page, "Sales", "Detailed orders & amounts")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "new_apprentice",
        contacts="edit",
        sales="detailed",
        recruiting="edit",
    )
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f8_t2_candidate_does_not_see_upline_privacy_card(
    app_session: Callable[..., AppDriver],
) -> None:
    """Candidate ('20') does NOT see UplinePrivacyCard on /settings."""
    driver = app_session("candidate")
    driver.open_settings()

    assert driver.page.get_by_role("heading", name=_PRIVACY_CARD_HEADING_RE).count() == 0
    assert driver.page.get_by_text(_PRIVACY_CARD_HEADING_RE).count() == 0
    driver.assert_healthy(check_overflow=True)
    assert_page_brand_neutral(driver.page)


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.mobile
@pytest.mark.visual
def test_f8_t2_mobile_viewport_no_horizontal_overflow(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """At 375x812 mobile viewport, UplinePrivacyCard wraps cleanly with zero horizontal overflow."""
    driver = app_session("apprentice", viewport="mobile")
    _setup_and_register_privacy_reset(driver, supabase_client, "apprentice")

    driver.open_settings()
    driver.dismiss_apprentice_notice()
    assert _privacy_card(driver.page).is_visible()

    _select_privacy_option(driver.page, "Contacts", "View only")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="view",
        sales="detailed",
        recruiting="edit",
    )
    _select_privacy_option(driver.page, "Contacts", "View & edit")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="edit",
        sales="detailed",
        recruiting="edit",
    )

    for theme, glass in (("light", False), ("dark", False), ("light", True)):
        driver.set_theme(theme, glass=glass)
        driver.assert_healthy(check_overflow=True)


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f8_t2_rapid_sequential_switching_settles_cleanly(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Rapidly cycling Contacts options including idempotent re-click settles cleanly on reload."""
    driver = app_session("apprentice")
    _setup_and_register_privacy_reset(driver, supabase_client, "apprentice")

    driver.open_settings()
    contacts_row = _privacy_row(driver.page, "Contacts")
    for label in ("View only", "Private", "View & edit", "Private", "Private"):
        combo = _row_combobox(contacts_row)
        if combo is not None:
            if _is_native_select(combo):
                combo.select_option(label=label)
            else:
                combo.click()
                exact_re = re.compile(rf"^{re.escape(label)}$", re.IGNORECASE)
                driver.page.get_by_role("option", name=exact_re).first.click()
        else:
            _privacy_option_locator(contacts_row, label).first.click()

    _wait_privacy_option_selected(driver.page, "Contacts", "Private")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="private",
        sales="detailed",
        recruiting="edit",
    )

    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Contacts", "Private")
    driver.assert_healthy()

    # Restore and verify clean reload.
    _select_privacy_option(driver.page, "Contacts", "View & edit")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="edit",
        sales="detailed",
        recruiting="edit",
    )
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Contacts", "View & edit")
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f8_t2_zero_schema_jargon_sensitive_redaction_and_brand_neutrality(
    app_session: Callable[..., AppDriver],
) -> None:
    """UplinePrivacyCard uses plain copy (zero DB/RLS jargon) and /settings passes Sensitive audit."""
    driver = app_session("apprentice")
    persona = get_persona("apprentice")
    driver.open_settings()

    card_text = _privacy_card(driver.page).inner_text()
    lowered = card_text.lower()
    for term in _FORBIDDEN_SCHEMA_JARGON:
        assert term not in lowered, f"Forbidden schema jargon {term!r} found in UplinePrivacyCard"
    assert not _FORBIDDEN_SCHEMA_TOKEN_RE.search(card_text), (
        f"Forbidden technical acronym (RLS/RPC) found in UplinePrivacyCard: {card_text!r}"
    )

    driver.assert_healthy()
    assert_page_brand_neutral(driver.page)
    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(
            persona.name,
            persona.email,
            persona.crm_email,
            *SEEDED_SECRET_IDS,
        ),
    )


@pytest.mark.tier2
@pytest.mark.feature("F8")
def test_f8_t2_keyboard_accessibility_operates_privacy_controls(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Privacy controls operate strictly via genuine keyboard traversal and persist across reload."""
    driver = app_session("apprentice")
    _setup_and_register_privacy_reset(driver, supabase_client, "apprentice")

    driver.open_settings()

    def _activate_via_keyboard(
        axis: PrivacyAxis,
        current_label: str,
        target_label: str,
        direction: Literal["next", "prev"],
    ) -> None:
        row = _privacy_row(driver.page, axis)
        combo = _row_combobox(row)
        if combo is not None:
            combo.wait_for(state="visible", timeout=8_000)
            combo.focus()
            assert combo.evaluate("(el) => el === document.activeElement"), (
                f"{axis!r} combobox is not keyboard-focusable"
            )
            if _is_native_select(combo):
                nav_keys = (
                    ("ArrowDown", "ArrowDown", "ArrowUp", "ArrowUp")
                    if direction == "next"
                    else ("ArrowUp", "ArrowUp", "ArrowDown", "ArrowDown")
                )
                moved = False
                for nav_key in nav_keys:
                    driver.page.keyboard.press(nav_key)
                    if _is_privacy_option_selected(row, target_label):
                        moved = True
                        break
                assert moved, (
                    f"Keyboard traversal (ArrowDown/ArrowUp) never selected {target_label!r} in {axis!r} <select>"
                )
                _wait_privacy_option_selected(driver.page, axis, target_label)
                return

            driver.page.keyboard.press("ArrowDown")
            exact_re = re.compile(rf"^{re.escape(target_label)}$", re.IGNORECASE)
            target_opt = driver.page.get_by_role("option", name=exact_re).first
            target_opt.wait_for(state="visible", timeout=5_000)

            nav_keys = (
                ("ArrowDown", "ArrowDown", "ArrowUp", "ArrowUp")
                if direction == "next"
                else ("ArrowUp", "ArrowUp", "ArrowDown", "ArrowDown")
            )
            moved = False
            for nav_key in nav_keys:
                is_highlighted = bool(
                    target_opt.evaluate(
                        """(el) => el === document.activeElement
                        || el.getAttribute('data-highlighted') !== null
                        || el.getAttribute('aria-selected') === 'true'"""
                    )
                )
                if is_highlighted:
                    moved = True
                    driver.page.keyboard.press("Enter")
                    break
                driver.page.keyboard.press(nav_key)
                if bool(
                    target_opt.evaluate(
                        """(el) => el === document.activeElement
                        || el.getAttribute('data-highlighted') !== null
                        || el.getAttribute('aria-selected') === 'true'"""
                    )
                ):
                    moved = True
                    driver.page.keyboard.press("Enter")
                    break
            assert moved, (
                f"Keyboard traversal (ArrowDown/ArrowUp) never reached {target_label!r} in {axis!r} combobox"
            )
            _wait_privacy_option_selected(driver.page, axis, target_label)
            return

        current_el = _privacy_option_locator(row, current_label).first
        target_el = _privacy_option_locator(row, target_label).first
        current_el.wait_for(state="visible", timeout=8_000)
        target_el.wait_for(state="visible", timeout=8_000)

        # Focus the currently selected control (NEVER target_el) and traverse strictly via keyboard.
        current_el.focus()
        assert current_el.evaluate("(el) => el === document.activeElement"), (
            f"Current {axis!r} control {current_label!r} is not keyboard-focusable"
        )

        arrow_keys = (
            ("ArrowRight", "ArrowRight", "ArrowDown")
            if direction == "next"
            else ("ArrowLeft", "ArrowLeft", "ArrowUp")
        )
        reached_via_keyboard = False
        for key in arrow_keys:
            driver.page.keyboard.press(key)
            if _is_privacy_option_selected(row, target_label):
                reached_via_keyboard = True
                break
            if target_el.evaluate("(el) => el === document.activeElement"):
                reached_via_keyboard = True
                driver.page.keyboard.press("Space")
                break

        if not reached_via_keyboard:
            current_el.focus()
            tab_keys = ("Tab", "Tab") if direction == "next" else ("Shift+Tab", "Shift+Tab")
            for key in tab_keys:
                driver.page.keyboard.press(key)
                if target_el.evaluate("(el) => el === document.activeElement"):
                    reached_via_keyboard = True
                    driver.page.keyboard.press("Space")
                    break

        assert reached_via_keyboard, (
            f"Keyboard navigation from {current_label!r} failed to reach or select {target_label!r} in {axis!r}"
        )
        _wait_privacy_option_selected(driver.page, axis, target_label)

    _activate_via_keyboard("Contacts", "View & edit", "View only", "next")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="view",
        sales="detailed",
        recruiting="edit",
    )
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Contacts", "View only")

    _activate_via_keyboard("Contacts", "View only", "View & edit", "prev")
    _wait_privacy_persisted_if_supabase(
        driver,
        supabase_client,
        "apprentice",
        contacts="edit",
        sales="detailed",
        recruiting="edit",
    )
    driver.page.reload(wait_until="domcontentloaded")
    driver.wait_app_ready()
    _wait_privacy_option_selected(driver.page, "Contacts", "View & edit")
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F8")
@pytest.mark.mode("supabase")
def test_f8_t2_toggle_back_from_full_private_restores_upline_visibility_ui_and_db(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """Mid-tier IBO toggling all 3 settings private then back restores leader visibility in UI & DB."""
    ibo_sess = supabase_client.as_persona("ibo")
    leader_sess = supabase_client.as_persona("leader")
    ibo_sess.reset_upline_privacy(raise_for_status=False)

    ibo_driver = app_session("ibo")
    leader_driver = app_session("leader")
    ibo_driver.add_cleanup(lambda: ibo_sess.reset_upline_privacy(raise_for_status=False))

    julia_name = SEEDED_FIXTURES["customers"]["c5"]["name"]
    grace_name = SEEDED_FIXTURES["customers"]["c1"]["name"]

    ibo_driver.open_settings()
    _select_privacy_option(ibo_driver.page, "Contacts", "Private")
    _select_privacy_option(ibo_driver.page, "Sales", "Monthly totals only")
    _select_privacy_option(ibo_driver.page, "Recruiting", "Private")
    _wait_for_privacy_db_state(
        ibo_sess, contacts="private", sales="totals_only", recruiting="private"
    )

    # Leader loses visibility in DB and in /people UI (anchor on leader's own Grace Lin first).
    assert leader_sess.select("people", columns="id", filters={"id": "eq.c5"}).data == []
    assert leader_sess.select("sales", columns="id", filters={"person_id": "eq.2"}).data == []
    assert leader_sess.select("pipeline_cards", columns="person_id", filters={"person_id": "eq.5"}).data == []
    leader_driver.open_people(seg="contacts")
    leader_driver.page.get_by_text(grace_name, exact=False).first.wait_for(state="visible", timeout=15_000)
    assert leader_driver.page.get_by_text(julia_name, exact=False).count() == 0

    # IBO toggles all three back to open defaults via UI -> leader immediately regains access.
    _select_privacy_option(ibo_driver.page, "Contacts", "View & edit")
    _select_privacy_option(ibo_driver.page, "Sales", "Detailed orders & amounts")
    _select_privacy_option(ibo_driver.page, "Recruiting", "View & edit")
    _wait_for_privacy_db_state(
        ibo_sess, contacts="edit", sales="detailed", recruiting="edit"
    )

    assert leader_sess.select("people", columns="id", filters={"id": "eq.c5"}).data
    assert leader_sess.select("sales", columns="id", filters={"person_id": "eq.2"}).data
    assert leader_sess.select("pipeline_cards", columns="person_id", filters={"person_id": "eq.5"}).data
    leader_driver.open_people(seg="contacts")
    leader_driver.page.get_by_text(julia_name, exact=False).first.wait_for(state="visible", timeout=15_000)

    ibo_driver.assert_healthy()
    leader_driver.assert_healthy()
