"""Opaque-box E2E tests for Admin-Only Feedback + Inbox Reply Thread (F15) and Navigation Cleanups (F16).

Covers Tiers 1 & 2 strictly via Playwright ``AppDriver`` and authenticated demo-user
``SupabaseOpaqueClient`` sessions (zero ``src/`` imports, public anon key only).
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers.app_driver import AppDriver
from helpers.brand_guard import assert_page_brand_neutral
from helpers.personas import SEEDED_FIXTURES, SEEDED_SECRET_IDS, get_persona
from helpers.supabase_opaque import (
    SupabaseOpaqueClient,
    SupabaseResponse,
    SupabaseSession,
)
from playwright.sync_api import Locator, Page

_REASSURANCE_EXACT = "Sent to the app team — if we reply, it'll appear in your Inbox."
_REASSURANCE_RE = re.compile(
    r"Sent to the app team\s+[—-]\s+if we reply,\s+it['’]ll appear in your Inbox\.",
    re.IGNORECASE,
)
_CUSTOMIZE_HELPER_EXACT = "People below you see your stage names unless they set their own."
_REMOVED_CUSTOMIZE_SENTENCES = (
    "Click a stage name to rename it.",
    "Stages keep their order and meaning",
    "Steps between them are yours",
    "Hide your upline's steps",
)
_LEGACY_JOINED_LABEL_RE = re.compile(r"^(Joined(\s+date)?|Customer since)$", re.IGNORECASE)
_LOCKED_PANEL_SELECTOR = "section[aria-labelledby='locked-title']"
_ACCESS_DENIED_COPY_RE = re.compile(
    r"only admins|app admins only|admin[- ]only|restricted|locked|not allowed|"
    r"don['’]t have access|permission denied",
    re.IGNORECASE,
)
_EXPLICIT_ACCESS_DENIED_RE = re.compile(
    r"don['’]t have access|permission denied|access denied|only app admins can",
    re.IGNORECASE,
)
_ADMIN_TOOLS_RE = re.compile(r"\bAdmin\s+tools\b", re.IGNORECASE)
_ADMIN_DEBUG_SWITCHES_RE = re.compile(r"\bFeature\s+switches\s*\(team\)", re.IGNORECASE)
_ADMIN_DEBUG_UNLOCKED_RE = re.compile(r"\bUnlocked\s+for\s+this\s+login\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Module-local PostgREST, cleanup, and semantic UI helpers
# ---------------------------------------------------------------------------
def _url_parts(url: str) -> tuple[str, dict[str, list[str]]]:
    """Return normalized URL path (without trailing slash except root) and parsed query dict."""
    split = urlsplit(url)
    path = split.path.rstrip("/") or "/"
    return path, parse_qs(split.query)


def _assert_forbidden_42501(resp: SupabaseResponse, *, context: str) -> None:
    """Assert PostgREST refused an unauthorized write with HTTP 403 / SQLSTATE 42501."""
    assert not resp.ok, f"{context}: expected failure, got HTTP {resp.status} ({resp.data!r})"
    assert resp.status == 403, f"{context}: expected HTTP 403, got {resp.status} ({resp.data!r})"
    assert resp.error_code == "42501", (
        f"{context}: expected SQLSTATE 42501, got {resp.error_code!r} ({resp.data!r})"
    )


def _assert_check_violation_23514(resp: SupabaseResponse, *, context: str) -> None:
    """Assert PostgREST refused an out-of-range value with HTTP 400 / SQLSTATE 23514."""
    assert not resp.ok, f"{context}: expected failure, got HTTP {resp.status} ({resp.data!r})"
    assert resp.status == 400, f"{context}: expected HTTP 400, got {resp.status} ({resp.data!r})"
    assert resp.error_code == "23514", (
        f"{context}: expected SQLSTATE 23514, got {resp.error_code!r} ({resp.data!r})"
    )


def _create_feedback_row(
    sender: SupabaseSession,
    message: str,
    *,
    feedback_id: str | None = None,
    context: dict[str, Any] | None = None,
) -> str:
    """Insert a feedback report as ``sender`` and return its UUID string."""
    fb_id = feedback_id or str(uuid.uuid4())
    resp = sender.insert(
        "feedback",
        {
            "id": fb_id,
            "message": message,
            "context": {} if context is None else context,
        },
    )
    assert resp.ok and resp.data
    return str(resp.data[0]["id"])


def _cleanup_feedback(
    admin_sess: SupabaseSession,
    sender_sess: SupabaseSession,
    feedback_id: str,
    *,
    mark_done: bool = True,
) -> None:
    """Clean up append-only feedback artifacts without calling forbidden DELETE on feedback.

    Marks the report ``done`` first (suppressing open admin triage noise), then deletes
    all generated notifications referencing ``feedback_id`` for both sender and admin.
    """
    if mark_done:
        admin_sess.update(
            "feedback",
            {"status": "done"},
            filters={"id": f"eq.{feedback_id}"},
            raise_for_status=False,
        )
    sender_sess.delete(
        "notifications",
        filters={"ref_id": f"eq.{feedback_id}"},
        raise_for_status=False,
    )
    admin_sess.delete(
        "notifications",
        filters={"ref_id": f"eq.{feedback_id}"},
        raise_for_status=False,
    )


def _open_feedback_dialog(
    driver: AppDriver,
    *,
    mobile: bool = False,
    timeout_ms: int = 15_000,
) -> Locator:
    """Open ``FeedbackDialog`` via desktop sidebar or mobile More/Me sheet (waits for snapshot)."""
    if mobile:
        more_btn = driver.page.get_by_role(
            "button", name=re.compile(r"^(More: your profile.*|Me)$", re.IGNORECASE)
        ).first
        more_btn.wait_for(state="visible", timeout=10_000)
        more_btn.click()
        sheet = driver.dialog().first
        sheet.wait_for(state="visible", timeout=10_000)
        sheet.get_by_role("button", name=re.compile(r"^Feedback$", re.IGNORECASE)).first.click()
    else:
        nav = driver.page.locator("nav[aria-label='Main']:visible").first
        nav.wait_for(state="visible", timeout=10_000)
        nav.get_by_role("button", name="Feedback", exact=True).first.click()

    dlg = driver.dialog(name=re.compile(r"Send feedback", re.IGNORECASE)).first
    dlg.wait_for(state="visible", timeout=timeout_ms)
    return dlg


def _wait_for_reassurance_copy(driver: AppDriver, *, timeout_ms: int = 12_000) -> str:
    """Wait for the exact post-send reassurance message in a toast or visible page text."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        for toast_text in driver.toasts():
            if _REASSURANCE_RE.search(toast_text):
                return toast_text
        body_text = driver.page.locator("body").inner_text()
        if _REASSURANCE_RE.search(body_text):
            return _REASSURANCE_EXACT
        driver.page.wait_for_timeout(150)
    raise AssertionError(
        f"Timed out after {timeout_ms}ms waiting for reassurance copy {_REASSURANCE_EXACT!r}. "
        f"Toasts={driver.toasts()!r}"
    )


def _click_notification_item(notif_list: Locator, text: str) -> None:
    """Click the interactive button/link inside a notification row matching ``text``."""
    row = notif_list.locator("li").filter(has_text=text).first
    row.wait_for(state="visible", timeout=10_000)
    row_control = row.locator("a, button").filter(has_text=text)
    if row_control.count() > 0 and row_control.first.is_visible():
        row_control.first.click()
        return
    control = row.locator("a, button").first
    control.wait_for(state="visible", timeout=10_000)
    control.click()


def _locate_inbox_feedback_thread(page: Page, expected_text: str) -> Locator:
    """Wait for and return the visible feedback thread landmark/container inside ``/inbox``.

    Never falls back to bare ``main#main``, because ``ul[aria-label='Notifications']`` lives
    inside ``main#main`` and already displays reply previews before any thread panel opens.
    """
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
    raise AssertionError(
        f"Timed out waiting for feedback thread containing {expected_text!r} inside /inbox."
    )


def _assert_non_admin_blocked_from_settings_feedback(
    driver: AppDriver,
    *,
    foreign_secret: str | None = None,
    timeout_ms: int = 8_000,
) -> None:
    """Assert non-admin is redirected or shown an access block with zero admin triage or leaks."""
    page = driver.page
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    blocked = False
    body_text = ""

    while time.monotonic() < deadline:
        path, _ = _url_parts(page.url)
        body_text = page.locator("body").inner_text()
        redirected_away = path != "/settings/feedback"
        locked_notice = (
            page.locator(_LOCKED_PANEL_SELECTOR).count() > 0
            or bool(_ACCESS_DENIED_COPY_RE.search(body_text))
        )
        if redirected_away or locked_notice:
            blocked = True
            break
        page.wait_for_timeout(150)

    assert blocked, (
        f"Non-admin on /settings/feedback was neither redirected nor shown an access notice "
        f"within {timeout_ms}ms (url={page.url!r})."
    )
    assert page.locator("ul[aria-label='Feedback inbox']").count() == 0
    assert (
        page.get_by_role("radiogroup", name=re.compile(r"Feedback outcome", re.IGNORECASE)).count()
        == 0
    )
    assert page.get_by_role("button", name=re.compile(r"^Save outcome$", re.IGNORECASE)).count() == 0

    if foreign_secret:
        body_text = page.locator("body").inner_text()
        assert foreign_secret not in body_text, (
            f"Non-admin page leaked foreign feedback secret {foreign_secret!r}!"
        )


def _assert_no_legacy_nav_items(nav: Locator) -> None:
    """Assert legacy 'Personal growth', 'Your list', and standalone '/customers' nav links are absent."""
    nav_text = nav.inner_text()
    assert not re.search(r"\bPersonal growth\b", nav_text, flags=re.IGNORECASE), (
        f"Legacy 'Personal growth' label still present in nav: {nav_text!r}"
    )
    assert not re.search(r"\bYour list\b", nav_text, flags=re.IGNORECASE), (
        f"Legacy 'Your list' item still present in nav: {nav_text!r}"
    )
    assert nav.locator("a[href='/customers'], a[href^='/customers?']").count() == 0, (
        "Legacy '/customers' link still present in nav."
    )
    exact_customers = nav.get_by_role("link", name=re.compile(r"^Customers$", re.IGNORECASE)).or_(
        nav.get_by_role("button", name=re.compile(r"^Customers$", re.IGNORECASE))
    )
    assert exact_customers.count() == 0, "Legacy standalone 'Customers' nav item still present."


def _assert_locked_panel(page: Page, expected_pattern: str) -> None:
    """Assert RouteGuard rendered LockedPanel with heading matching ``expected_pattern``."""
    panel = page.locator(_LOCKED_PANEL_SELECTOR).first
    panel.wait_for(state="visible", timeout=15_000)
    heading = panel.locator("#locked-title").inner_text()
    assert re.search(expected_pattern, heading, flags=re.IGNORECASE), (
        f"Expected LockedPanel heading matching {expected_pattern!r}, got {heading!r}"
    )


def _assert_settings_omits_admin_tools(page: Page, *, persona_label: str) -> None:
    """Wait for /settings cards to finish mounting and assert no 'Admin tools' section exists."""
    main = page.locator("main#main")
    main.get_by_role("heading", name=re.compile(r"^Settings$", re.IGNORECASE)).first.wait_for(
        state="visible", timeout=15_000
    )
    # Wait for both top ('Account') and bottom ('Data') cards so all middle sections have mounted.
    main.get_by_role("heading", name=re.compile(r"^Account$", re.IGNORECASE)).first.wait_for(
        state="visible", timeout=15_000
    )
    main.get_by_role("heading", name=re.compile(r"^Data$", re.IGNORECASE)).first.wait_for(
        state="visible", timeout=15_000
    )

    assert main.get_by_role("heading", name=_ADMIN_TOOLS_RE).count() == 0, (
        f"{persona_label}: /settings must not render an 'Admin tools' heading."
    )
    assert main.get_by_role("region", name=_ADMIN_TOOLS_RE).count() == 0, (
        f"{persona_label}: /settings must not expose an 'Admin tools' landmark region."
    )
    assert (
        main.locator("section, article, [role='region']").filter(has_text=_ADMIN_TOOLS_RE).count()
        == 0
    ), f"{persona_label}: /settings must not render an 'Admin tools' section or card."
    body_text = page.locator("body").inner_text()
    assert not _ADMIN_TOOLS_RE.search(body_text), (
        f"{persona_label}: /settings unexpectedly rendered 'Admin tools' text."
    )
    for legacy_heading_re, label in (
        (_ADMIN_DEBUG_SWITCHES_RE, "Feature switches (team)"),
        (_ADMIN_DEBUG_UNLOCKED_RE, "Unlocked for this login"),
    ):
        assert main.get_by_role("heading", name=legacy_heading_re).count() == 0, (
            f"{persona_label}: /settings must not render removed Admin tools sub-heading {label!r}."
        )


# ===========================================================================
# F15 — Admin-Only Feedback Inbox + Regular Inbox Reply Thread (6 T1 + 6 T2)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_t1_non_admins_hide_feedback_inbox_and_my_feedback_links(
    app_session: Callable[..., AppDriver],
) -> None:
    """Non-admins (leader Maria, ibo Anita, new_apprentice Tasha) never see FeedbackInboxCard or My feedback."""
    for persona_key in ("leader", "ibo", "new_apprentice"):
        driver = app_session(persona_key)
        driver.open_settings()

        page = driver.page
        assert page.locator("a[href*='/settings/feedback']").count() == 0, (
            f"{persona_key} must not see /settings/feedback links on /settings"
        )
        assert page.get_by_text(re.compile(r"\bFeedback inbox\b", re.IGNORECASE)).count() == 0
        assert page.get_by_text(re.compile(r"\bMy feedback\b", re.IGNORECASE)).count() == 0
        assert (
            page.locator("main#main")
            .get_by_role("heading", name=re.compile(r"^Feedback$", re.IGNORECASE))
            .count()
            == 0
        )

        # Open FeedbackDialog and verify no "My feedback" link is offered inside it either.
        dlg = _open_feedback_dialog(driver)
        assert dlg.locator("a[href*='/settings/feedback']").count() == 0
        assert dlg.get_by_text(re.compile(r"\bMy feedback\b", re.IGNORECASE)).count() == 0
        page.keyboard.press("Escape")
        dlg.wait_for(state="hidden", timeout=8_000)
        driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t1_member_submits_feedback_and_sees_reassurance_copy(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Submitting FeedbackDialog saves to DB and displays the exact Inbox reassurance message."""
    ibo_sess = supabase_client.as_persona("ibo")
    admin_sess = supabase_client.as_persona("admin")
    driver = app_session("ibo")

    fb_msg = f"Improve contact filter layout {unique_tag}"
    created_id: list[str] = []

    def _cleanup() -> None:
        target_id = created_id[0] if created_id else None
        if not target_id:
            found = ibo_sess.select(
                "feedback",
                columns="id",
                filters={"message": f"eq.{fb_msg}"},
                raise_for_status=False,
            )
            if (
                found.ok
                and isinstance(found.data, list)
                and found.data
                and isinstance(found.data[0], dict)
                and "id" in found.data[0]
            ):
                target_id = str(found.data[0]["id"])
        if target_id:
            _cleanup_feedback(admin_sess, ibo_sess, target_id)

    driver.add_cleanup(_cleanup)

    driver.goto("/")
    dlg = _open_feedback_dialog(driver)
    assert dlg.get_by_text(re.compile(r"\bMy feedback\b", re.IGNORECASE)).count() == 0

    remove_btn = dlg.get_by_role("button", name=re.compile(r"Remove screenshot", re.IGNORECASE))
    if remove_btn.count() > 0 and remove_btn.first.is_visible():
        remove_btn.first.click()

    dlg.get_by_label(re.compile(r"What would you like changed", re.IGNORECASE)).fill(fb_msg)
    dlg.get_by_role("button", name="Send", exact=True).click()

    _wait_for_reassurance_copy(driver)

    # Confirm persisted row via PostgREST as sender.
    deadline = time.monotonic() + 10.0
    rows: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        rows = ibo_sess.select(
            "feedback",
            columns="id,person_id,message,status",
            filters={"message": f"eq.{fb_msg}"},
        ).data
        if rows:
            break
        time.sleep(0.2)
    assert len(rows) == 1
    assert rows[0]["person_id"] == get_persona("ibo").person_id
    assert rows[0]["status"] == "new"
    created_id.append(str(rows[0]["id"]))
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t1_admin_triages_feedback_sets_outcome_and_replies(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Admin ('800') opens FeedbackInboxCard -> /settings/feedback, sets outcome, and posts reply."""
    sender_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_msg = f"Need faster search shortcut {unique_tag}"
    outcome_reason = f"Queued for upcoming sprint {unique_tag}"
    admin_reply = f"Thanks Jamal, we have this planned {unique_tag}"
    admin_driver = app_session("admin")
    fb_id = str(uuid.uuid4())
    admin_driver.add_cleanup(lambda: _cleanup_feedback(admin_sess, sender_sess, fb_id))
    _create_feedback_row(sender_sess, fb_msg, feedback_id=fb_id)

    # Admin sees FeedbackInboxCard on /settings.
    admin_driver.open_settings()
    feedback_link = admin_driver.page.locator("a[href='/settings/feedback'], a[href^='/settings/feedback?']")
    feedback_link.first.wait_for(state="visible", timeout=15_000)

    # Open the specific report directly in /settings/feedback?id=<id>.
    admin_driver.open_settings_feedback(feedback_id=fb_id)
    thread = admin_driver.page.locator("section[aria-label='Feedback thread']").first
    thread.wait_for(state="visible", timeout=15_000)
    thread.get_by_text(fb_msg, exact=False).first.wait_for(state="visible", timeout=10_000)

    # Set outcome = Planned with reason and save.
    outcome_group = thread.get_by_role("radiogroup", name=re.compile(r"Feedback outcome", re.IGNORECASE))
    outcome_group.get_by_role("radio", name=re.compile(r"^Planned$", re.IGNORECASE)).first.click()
    thread.get_by_label(re.compile(r"Reason for the sender", re.IGNORECASE)).fill(outcome_reason)
    thread.get_by_role("button", name="Save outcome", exact=True).click()
    admin_driver.wait_for_toast(r"Outcome saved")

    # Post an admin reply.
    thread.get_by_label(re.compile(r"Write a reply", re.IGNORECASE)).fill(admin_reply)
    thread.get_by_role("button", name="Send reply", exact=True).click()
    thread.locator("ol[aria-label='Replies']").get_by_text(admin_reply, exact=False).first.wait_for(
        state="visible", timeout=10_000
    )

    # Verify DB trigger stamping (outcome_by, is_admin, author_name, needs_admin_reply).
    fb_rows = admin_sess.select(
        "feedback",
        columns="id,status,outcome_reason,outcome_by,needs_admin_reply",
        filters={"id": f"eq.{fb_id}"},
    ).data
    assert len(fb_rows) == 1
    assert fb_rows[0]["status"] == "planned"
    assert fb_rows[0]["outcome_reason"] == outcome_reason
    assert fb_rows[0]["outcome_by"] == get_persona("admin").person_id
    assert fb_rows[0]["needs_admin_reply"] is False

    reply_rows = admin_sess.select(
        "feedback_replies",
        columns="id,author_id,author_name,is_admin,body",
        filters={"feedback_id": f"eq.{fb_id}"},
    ).data
    assert len(reply_rows) == 1
    assert reply_rows[0]["is_admin"] is True
    assert reply_rows[0]["author_name"] == get_persona("admin").name
    assert reply_rows[0]["body"] == admin_reply

    admin_driver.assert_healthy()
    assert_page_brand_neutral(admin_driver.page)
    admin_driver.assert_sensitive(
        ("name", "message"),
        forbidden_raw_values=(
            get_persona("apprentice").name,
            get_persona("admin").name,
            fb_msg,
            outcome_reason,
            admin_reply,
            *SEEDED_SECRET_IDS,
        ),
    )


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t1_member_opens_reply_and_outcome_inline_in_inbox_and_replies(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Member reads outcome + admin reply directly inside /inbox (never leaving) and posts follow-up."""
    ibo_sess = supabase_client.as_persona("ibo")
    admin_sess = supabase_client.as_persona("admin")
    fb_msg = f"Inbox inline thread request {unique_tag}"
    outcome_reason = f"We will add this soon {unique_tag}"
    admin_reply = f"Can you share one more detail {unique_tag}"
    member_followup = f"Sure, happy to clarify {unique_tag}"

    ibo_driver = app_session("ibo")
    fb_id = str(uuid.uuid4())
    ibo_driver.add_cleanup(lambda: _cleanup_feedback(admin_sess, ibo_sess, fb_id))
    _create_feedback_row(ibo_sess, fb_msg, feedback_id=fb_id)

    # Admin sets outcome & posts reply via PostgREST, triggering member's Inbox notifications.
    admin_sess.update(
        "feedback",
        {"status": "planned", "outcome_reason": outcome_reason},
        filters={"id": f"eq.{fb_id}"},
    )
    admin_sess.insert("feedback_replies", {"feedback_id": fb_id, "body": admin_reply})

    ibo_driver.open_inbox()
    notif_list = ibo_driver.page.locator("ul[aria-label='Notifications']").first
    notif_list.wait_for(state="visible", timeout=15_000)

    notif_list.get_by_text("We replied to your feedback", exact=False).first.wait_for(
        state="visible", timeout=10_000
    )
    notif_list.get_by_text(
        "We responded to your feedback and decided to implement it", exact=False
    ).first.wait_for(state="visible", timeout=10_000)

    # Click the reply notification and assert the open thread is genuinely hosted on /inbox.
    _click_notification_item(notif_list, admin_reply)

    thread = _locate_inbox_feedback_thread(ibo_driver.page, fb_msg)
    path, _ = _url_parts(ibo_driver.page.url)
    assert path == "/inbox", f"Member must stay on /inbox, navigated to {ibo_driver.page.url!r}"
    assert outcome_reason in thread.inner_text()
    assert admin_reply in thread.inner_text()
    assert re.search(r"\bAdmin\b", thread.inner_text())

    # Member must NOT see admin outcome controls.
    assert (
        thread.get_by_role("radiogroup", name=re.compile(r"Feedback outcome", re.IGNORECASE)).count()
        == 0
    )
    assert thread.get_by_role("button", name=re.compile(r"^Save outcome$", re.IGNORECASE)).count() == 0

    # Member sends a follow-up reply directly inside /inbox.
    composer = thread.get_by_label(re.compile(r"Write a reply|Reply", re.IGNORECASE)).or_(
        thread.locator("textarea")
    ).first
    composer.wait_for(state="visible", timeout=10_000)
    composer.fill(member_followup)
    thread.get_by_role("button", name=re.compile(r"^(Send reply|Reply)$", re.IGNORECASE)).first.click()
    thread.get_by_text(member_followup, exact=False).first.wait_for(state="visible", timeout=10_000)

    # Confirm DB state: member reply stored (is_admin=False), needs_admin_reply=True, admin notified.
    replies = ibo_sess.select(
        "feedback_replies",
        columns="author_id,is_admin,body",
        filters={"feedback_id": f"eq.{fb_id}"},
        order="created_at.asc",
    ).data
    assert any(r["body"] == member_followup and r["is_admin"] is False for r in replies)

    fb_after = admin_sess.select(
        "feedback", columns="needs_admin_reply", filters={"id": f"eq.{fb_id}"}
    ).data
    assert fb_after and fb_after[0]["needs_admin_reply"] is True

    admin_notifs = admin_sess.select(
        "notifications",
        columns="id,type,ref_id",
        filters={"ref_id": f"eq.{fb_id}", "type": "eq.feedback_reply"},
    ).data
    assert len(admin_notifs) >= 1

    ibo_driver.assert_healthy()
    ibo_driver.assert_sensitive(
        ("name", "message"),
        forbidden_raw_values=(
            get_persona("ibo").name,
            get_persona("admin").name,
            fb_msg,
            outcome_reason,
            admin_reply,
            member_followup,
            *SEEDED_SECRET_IDS,
        ),
    )


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t1_home_inbox_card_routes_non_admin_to_inbox_and_admin_to_settings_feedback(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Home InboxCard routes non-admin to /inbox?feedback=<id> and admin to /settings/feedback?id=<id>."""
    appr_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_msg = f"Home inbox routing check {unique_tag}"
    admin_reply = f"Admin response for home card {unique_tag}"
    member_reply = f"Member reply for admin home card {unique_tag}"

    appr_driver = app_session("apprentice")
    admin_driver = app_session("admin")
    fb_id = str(uuid.uuid4())
    appr_driver.add_cleanup(lambda: _cleanup_feedback(admin_sess, appr_sess, fb_id))
    _create_feedback_row(appr_sess, fb_msg, feedback_id=fb_id)

    # Part A: Admin replies -> non-admin clicks unread notification on Home InboxCard.
    admin_sess.insert("feedback_replies", {"feedback_id": fb_id, "body": admin_reply})

    appr_driver.goto("/")
    home_inbox_list = appr_driver.page.locator("ul[aria-label='Latest unread notifications']").first
    home_inbox_list.wait_for(state="visible", timeout=15_000)
    _click_notification_item(home_inbox_list, admin_reply)

    appr_driver.page.wait_for_url(re.compile(r"/inbox\b"), timeout=15_000)
    path_member, query_member = _url_parts(appr_driver.page.url)
    assert path_member == "/inbox"
    assert query_member.get("feedback") == [fb_id]
    home_thread = _locate_inbox_feedback_thread(appr_driver.page, fb_msg)
    assert admin_reply in home_thread.inner_text()

    # Also verify direct /inbox?feedback=<id> deep-link opens the thread cleanly (keyed by fb_msg).
    appr_driver.open_inbox(feedback_id=fb_id)
    direct_thread = _locate_inbox_feedback_thread(appr_driver.page, fb_msg)
    assert admin_reply in direct_thread.inner_text()

    # Part B: Member replies -> admin clicks unread notification on Home InboxCard -> /settings/feedback?id=<id>.
    appr_sess.insert("feedback_replies", {"feedback_id": fb_id, "body": member_reply})

    admin_driver.goto("/")
    admin_home_list = admin_driver.page.locator("ul[aria-label='Latest unread notifications']").first
    admin_home_list.wait_for(state="visible", timeout=15_000)
    _click_notification_item(admin_home_list, member_reply)

    admin_driver.page.wait_for_url(re.compile(r"/settings/feedback\b"), timeout=15_000)
    path_admin, query_admin = _url_parts(admin_driver.page.url)
    assert path_admin == "/settings/feedback"
    assert query_admin.get("id") == [fb_id]
    admin_driver.page.locator("section[aria-label='Feedback thread']").get_by_text(
        member_reply, exact=False
    ).first.wait_for(state="visible", timeout=10_000)

    appr_driver.assert_healthy()
    admin_driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t1_new_apprentice_receives_outcome_in_unlocked_inbox(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """new_apprentice ('700') accesses unlocked /inbox and views feedback outcome inline."""
    tasha_sess = supabase_client.as_persona("new_apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_msg = f"Starter apprentice request {unique_tag}"
    outcome_reason = f"Shipped in latest release {unique_tag}"

    tasha_driver = app_session("new_apprentice")
    fb_id = str(uuid.uuid4())
    tasha_driver.add_cleanup(lambda: _cleanup_feedback(admin_sess, tasha_sess, fb_id))
    _create_feedback_row(tasha_sess, fb_msg, feedback_id=fb_id)

    admin_sess.update(
        "feedback",
        {"status": "implemented", "outcome_reason": outcome_reason},
        filters={"id": f"eq.{fb_id}"},
    )

    tasha_driver.open_inbox()
    assert tasha_driver.page.locator(_LOCKED_PANEL_SELECTOR).count() == 0, (
        "/inbox must be unlocked for new_apprentice ('700')"
    )
    notif_list = tasha_driver.page.locator("ul[aria-label='Notifications']").first
    notif_list.wait_for(state="visible", timeout=15_000)
    notif_list.get_by_text("Your feedback was implemented", exact=False).first.wait_for(
        state="visible", timeout=10_000
    )

    _click_notification_item(notif_list, outcome_reason)
    thread = _locate_inbox_feedback_thread(tasha_driver.page, fb_msg)
    path, _ = _url_parts(tasha_driver.page.url)
    assert path == "/inbox", (
        f"new_apprentice must stay on /inbox, navigated to {tasha_driver.page.url!r}"
    )
    assert outcome_reason in thread.inner_text()

    tasha_driver.assert_healthy()
    tasha_driver.assert_sensitive(
        ("name", "message"),
        forbidden_raw_values=(
            get_persona("new_apprentice").name,
            fb_msg,
            outcome_reason,
            *SEEDED_SECRET_IDS,
        ),
    )


@pytest.mark.tier2
@pytest.mark.feature("F15")
def test_f15_t2_non_admins_blocked_from_settings_feedback_route(
    app_session: Callable[..., AppDriver],
) -> None:
    """Direct navigation to /settings/feedback is blocked/redirected for leader, ibo, deputy, new_apprentice."""
    for persona_key in ("leader", "ibo", "deputy", "new_apprentice"):
        driver = app_session(persona_key)
        driver.open_settings_feedback()
        _assert_non_admin_blocked_from_settings_feedback(driver)
        driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t2_rls_isolates_feedback_replies_and_blocks_tampering(
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """RLS isolates feedback strictly to sender + admin ('800') and enforces immutability & anti-spoofing."""
    leader = supabase_client.as_persona("leader")
    admin = supabase_client.as_persona("admin")
    ibo = supabase_client.as_persona("ibo")
    deputy = supabase_client.as_persona("deputy")
    apprentice = supabase_client.as_persona("apprentice")
    new_apprentice = supabase_client.as_persona("new_apprentice")
    candidate = supabase_client.as_persona("candidate")

    # 1. Only admin ("800") is app admin (workspace leader Maria is NOT!).
    assert admin.is_app_admin() is True
    for non_admin in (leader, ibo, deputy, apprentice, new_apprentice, candidate):
        assert non_admin.is_app_admin() is False, (
            f"{non_admin.persona.key} must not have is_app_admin() == True"
        )

    fb_id = str(uuid.uuid4())
    try:
        _create_feedback_row(apprentice, f"Confidential report {unique_tag}", feedback_id=fb_id)
        reply_resp = admin.insert(
            "feedback_replies",
            {"feedback_id": fb_id, "body": f"Admin confidential reply {unique_tag}"},
        )
        reply_id = str(reply_resp.data[0]["id"])

        # 2. can_access_feedback & SELECT isolation.
        assert apprentice.rpc("can_access_feedback", {"p_feedback_id": fb_id}).data is True
        assert admin.rpc("can_access_feedback", {"p_feedback_id": fb_id}).data is True
        for outsider in (leader, ibo, deputy, new_apprentice, candidate):
            assert outsider.rpc("can_access_feedback", {"p_feedback_id": fb_id}).data is False
            assert outsider.select("feedback", columns="id", filters={"id": f"eq.{fb_id}"}).data == []
            assert (
                outsider.select(
                    "feedback_replies", columns="id", filters={"feedback_id": f"eq.{fb_id}"}
                ).data
                == []
            )

        # 3. Non-admins cannot insert replies into someone else's feedback (403/42501).
        for outsider in (leader, ibo, deputy):
            _assert_forbidden_42501(
                outsider.insert(
                    "feedback_replies",
                    {"feedback_id": fb_id, "body": "Unauthorized intrusion"},
                    raise_for_status=False,
                ),
                context=f"{outsider.persona.key} INSERT foreign feedback_replies",
            )

        # 4. Non-admin (including sender and leader) cannot update feedback status -> 200/[] (0 rows).
        for non_admin in (apprentice, leader):
            upd = non_admin.update(
                "feedback",
                {"status": "done"},
                filters={"id": f"eq.{fb_id}"},
                raise_for_status=False,
            )
            assert (upd.ok and upd.data == []) or (not upd.ok and upd.error_code == "42501")
        assert admin.select("feedback", columns="status", filters={"id": f"eq.{fb_id}"}).data[0]["status"] == "new"

        # 5. Spoofing person_id, workspace_id, restricted columns, or cross-workspace screenshot_path.
        _assert_forbidden_42501(
            apprentice.insert(
                "feedback",
                {"person_id": "2", "message": f"Spoof person {unique_tag}"},
                raise_for_status=False,
            ),
            context="INSERT feedback spoofing person_id",
        )
        _assert_forbidden_42501(
            apprentice.insert(
                "feedback",
                {"workspace_id": "w2", "message": f"Spoof workspace {unique_tag}"},
                raise_for_status=False,
            ),
            context="INSERT feedback spoofing workspace_id",
        )
        _assert_forbidden_42501(
            apprentice.insert(
                "feedback",
                {"message": f"Spoof status {unique_tag}", "status": "done"},
                raise_for_status=False,
            ),
            context="INSERT feedback setting ungranted status",
        )
        _assert_check_violation_23514(
            apprentice.insert(
                "feedback",
                {"message": f"Bad screenshot path {unique_tag}", "screenshot_path": "w2/evil.jpg"},
                raise_for_status=False,
            ),
            context="INSERT feedback with cross-workspace screenshot_path",
        )
        _assert_forbidden_42501(
            apprentice.insert(
                "feedback_replies",
                {"feedback_id": fb_id, "author_id": "800", "body": "Spoof author"},
                raise_for_status=False,
            ),
            context="INSERT feedback_replies spoofing author_id",
        )
        _assert_forbidden_42501(
            apprentice.insert(
                "feedback_replies",
                {"feedback_id": fb_id, "is_admin": True, "body": "Spoof is_admin"},
                raise_for_status=False,
            ),
            context="INSERT feedback_replies passing ungranted is_admin",
        )

        # 6. Append-only immutability: DELETE & ungranted UPDATE refused even for admin!
        for actor in (apprentice, admin):
            _assert_forbidden_42501(
                actor.delete("feedback", filters={"id": f"eq.{fb_id}"}, raise_for_status=False),
                context=f"{actor.persona.key} DELETE feedback",
            )
            _assert_forbidden_42501(
                actor.delete(
                    "feedback_replies", filters={"id": f"eq.{reply_id}"}, raise_for_status=False
                ),
                context=f"{actor.persona.key} DELETE feedback_replies",
            )
            _assert_forbidden_42501(
                actor.update(
                    "feedback",
                    {"message": "Rewritten history"},
                    filters={"id": f"eq.{fb_id}"},
                    raise_for_status=False,
                ),
                context=f"{actor.persona.key} UPDATE feedback.message",
            )
            _assert_forbidden_42501(
                actor.update(
                    "feedback_replies",
                    {"body": "Rewritten reply"},
                    filters={"id": f"eq.{reply_id}"},
                    raise_for_status=False,
                ),
                context=f"{actor.persona.key} UPDATE feedback_replies.body",
            )
    finally:
        _cleanup_feedback(admin, apprentice, fb_id)


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t2_length_and_status_boundaries_db_and_ui(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Enforces exact DB check constraints (1..2000, 1..1000, valid statuses) and FeedbackDialog validation."""
    apprentice = supabase_client.as_persona("apprentice")
    admin = supabase_client.as_persona("admin")

    # 1. Feedback message length boundaries (empty, ASCII spaces, 2001 -> 23514; exact 2000 -> 201).
    for bad_msg in ("", "   ", "x" * 2001):
        _assert_check_violation_23514(
            apprentice.insert("feedback", {"message": bad_msg}, raise_for_status=False),
            context=f"INSERT feedback len={len(bad_msg)}",
        )

    exact_2000_prefix = f"{unique_tag} "
    exact_2000_msg = exact_2000_prefix + ("m" * (2000 - len(exact_2000_prefix)))
    assert len(exact_2000_msg) == 2000
    fb_id = str(uuid.uuid4())
    try:
        _create_feedback_row(apprentice, exact_2000_msg, feedback_id=fb_id)
        # 2. Reply body length boundaries (empty, whitespace, 2001 -> 23514; exact 2000 -> 201).
        for bad_body in ("", "   ", "r" * 2001):
            _assert_check_violation_23514(
                admin.insert(
                    "feedback_replies",
                    {"feedback_id": fb_id, "body": bad_body},
                    raise_for_status=False,
                ),
                context=f"INSERT feedback_replies len={len(bad_body)}",
            )
        exact_2000_reply = exact_2000_prefix + ("r" * (2000 - len(exact_2000_prefix)))
        reply_ok = admin.insert("feedback_replies", {"feedback_id": fb_id, "body": exact_2000_reply})
        assert reply_ok.ok

        # 3. Invalid status and >1000 outcome_reason -> 23514; exact 1000 -> 200.
        _assert_check_violation_23514(
            admin.update(
                "feedback",
                {"status": "later"},
                filters={"id": f"eq.{fb_id}"},
                raise_for_status=False,
            ),
            context="UPDATE feedback invalid status 'later'",
        )
        _assert_check_violation_23514(
            admin.update(
                "feedback",
                {"status": "planned", "outcome_reason": "o" * 1001},
                filters={"id": f"eq.{fb_id}"},
                raise_for_status=False,
            ),
            context="UPDATE feedback outcome_reason len=1001",
        )

        exact_1000_reason = exact_2000_prefix + ("o" * (1000 - len(exact_2000_prefix)))
        assert len(exact_1000_reason) == 1000
        ok_outcome = admin.update(
            "feedback",
            {"status": "done", "outcome_reason": exact_1000_reason},
            filters={"id": f"eq.{fb_id}"},
        )
        assert ok_outcome.ok and ok_outcome.data[0]["status"] == "done"

        # 4. Reopening to 'new' clears outcome metadata and emits ZERO extra outcome notifications.
        notifs_before = apprentice.select(
            "notifications",
            columns="id",
            filters={"ref_id": f"eq.{fb_id}", "type": "eq.feedback_outcome"},
        ).data
        reopened = admin.update("feedback", {"status": "new"}, filters={"id": f"eq.{fb_id}"})
        assert reopened.ok
        assert reopened.data[0]["outcome_reason"] is None
        assert reopened.data[0]["outcome_by"] is None
        assert reopened.data[0]["outcome_at"] is None
        notifs_after = apprentice.select(
            "notifications",
            columns="id",
            filters={"ref_id": f"eq.{fb_id}", "type": "eq.feedback_outcome"},
        ).data
        assert len(notifs_after) == len(notifs_before)

        # 5. Client-side FeedbackDialog validation rejects empty and >2000 char submissions.
        driver = app_session("apprentice")
        driver.goto("/")
        dlg = _open_feedback_dialog(driver)
        textarea = dlg.get_by_label(re.compile(r"What would you like changed", re.IGNORECASE))
        send_btn = dlg.get_by_role("button", name="Send", exact=True)

        textarea.fill("   ")
        textarea.blur()
        if send_btn.is_enabled():
            send_btn.click()
        dlg.get_by_text("Write what you would like changed.", exact=False).first.wait_for(
            state="visible", timeout=5_000
        )
        assert send_btn.is_disabled(), "Send button must be disabled for whitespace-only feedback"
        assert dlg.is_visible(), "FeedbackDialog must remain open when rejecting whitespace feedback"

        textarea.fill("z" * 2001)
        dlg.get_by_text("Keep it to 2000 characters or fewer.", exact=False).first.wait_for(
            state="visible", timeout=5_000
        )
        assert send_btn.is_disabled(), "Send button must be disabled for >2000-character feedback"
        assert dlg.is_visible(), "FeedbackDialog must remain open when rejecting >2000-char feedback"

        driver.page.keyboard.press("Escape")
        dlg.wait_for(state="hidden", timeout=8_000)
        driver.assert_healthy()
    finally:
        _cleanup_feedback(admin, apprentice, fb_id)


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t2_unreplied_feedback_creates_zero_inbox_notification(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Submitting feedback without an admin reply/outcome produces zero spurious Inbox notifications."""
    appr_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_msg = f"Unreplied quiet report {unique_tag}"
    driver = app_session("apprentice")
    fb_id = str(uuid.uuid4())
    driver.add_cleanup(lambda: _cleanup_feedback(admin_sess, appr_sess, fb_id))
    _create_feedback_row(appr_sess, fb_msg, feedback_id=fb_id)

    assert appr_sess.select("notifications", columns="id", filters={"ref_id": f"eq.{fb_id}"}).data == []

    driver.open_inbox()
    assert unique_tag not in driver.page.locator("main#main").inner_text()
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
def test_f15_t2_foreign_or_unknown_inbox_feedback_deeplink_leaks_nothing(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Deep-linking /inbox?feedback=<other_id>, unknown UUID, or /settings/feedback?id=<id> leaks nothing."""
    appr_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    secret_msg = f"PrivateFeedbackSentinel-{unique_tag}"
    secret_reply = f"PrivateReplySentinel-{unique_tag}"

    ibo_driver = app_session("ibo")
    leader_driver = app_session("leader")
    fb_id = str(uuid.uuid4())
    ibo_driver.add_cleanup(lambda: _cleanup_feedback(admin_sess, appr_sess, fb_id))
    _create_feedback_row(appr_sess, secret_msg, feedback_id=fb_id)
    admin_sess.insert("feedback_replies", {"feedback_id": fb_id, "body": secret_reply})

    unknown_uuid = "00000000-0000-4000-8000-999999999999"
    for driver, target_id in (
        (ibo_driver, fb_id),
        (ibo_driver, unknown_uuid),
        (leader_driver, fb_id),
    ):
        driver.open_inbox(feedback_id=target_id)
        body_text = driver.page.locator("body").inner_text()
        assert secret_msg not in body_text
        assert secret_reply not in body_text
        driver.assert_healthy()

    # Also verify direct foreign /settings/feedback?id=<id> is blocked with zero secret leaks.
    for driver in (ibo_driver, leader_driver):
        driver.open_settings_feedback(feedback_id=fb_id)
        _assert_non_admin_blocked_from_settings_feedback(driver, foreign_secret=secret_msg)
        assert secret_reply not in driver.page.locator("body").inner_text()
        driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.mode("supabase")
@pytest.mark.mobile
@pytest.mark.visual
def test_f15_t2_mobile_inbox_feedback_drawer_themes_and_sensitive_audit(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
    unique_tag: str,
) -> None:
    """Mobile 375x812 /inbox feedback reply drawer & FeedbackDialog stay overflow-free and Sensitive-safe."""
    appr_sess = supabase_client.as_persona("apprentice")
    admin_sess = supabase_client.as_persona("admin")
    fb_msg = f"Mobile drawer layout check {unique_tag}"
    admin_reply = f"Verified mobile reply {unique_tag}"

    driver = app_session("apprentice", viewport="mobile")
    fb_id = str(uuid.uuid4())
    driver.add_cleanup(lambda: _cleanup_feedback(admin_sess, appr_sess, fb_id))
    _create_feedback_row(appr_sess, fb_msg, feedback_id=fb_id)
    admin_sess.insert("feedback_replies", {"feedback_id": fb_id, "body": admin_reply})

    driver.dismiss_apprentice_notice()
    driver.open_inbox(feedback_id=fb_id)
    thread = _locate_inbox_feedback_thread(driver.page, fb_msg)
    assert admin_reply in thread.inner_text()

    for theme, glass in (("light", False), ("dark", False), ("light", True)):
        driver.set_theme(theme, glass=glass)
        driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(driver.page)

    driver.assert_sensitive(
        ("name", "message"),
        forbidden_raw_values=(
            get_persona("apprentice").name,
            get_persona("admin").name,
            fb_msg,
            admin_reply,
            *SEEDED_SECRET_IDS,
        ),
    )

    # Also confirm mobile More/Me -> Feedback dialog opens cleanly within 375px viewport.
    driver.goto("/")
    driver.dismiss_apprentice_notice()
    dlg = _open_feedback_dialog(driver, mobile=True)
    driver.assert_healthy(check_overflow=True)
    driver.page.keyboard.press("Escape")
    dlg.wait_for(state="hidden", timeout=8_000)


# ===========================================================================
# F16 — Navigation & UI Cleanups (6 Tier 1 + 7 Tier 2 — ALL Dual-Mode!)
# ===========================================================================
@pytest.mark.tier1
@pytest.mark.feature("F16")
@pytest.mark.visual
def test_f16_t1_desktop_sidebar_personal_group_people_and_unified_pipelines(
    app_session: Callable[..., AppDriver],
) -> None:
    """Desktop sidebar has Personal->People and unified Pipelines, with zero legacy nav labels."""
    for persona_key in ("leader", "ibo", "apprentice"):
        driver = app_session(persona_key)
        driver.goto("/")

        nav = driver.page.locator("nav[aria-label='Main']:visible").first
        nav.wait_for(state="visible", timeout=15_000)
        _assert_no_legacy_nav_items(nav)

        # Group "Personal" exists and contains "People" (/people).
        personal_group = nav.get_by_role("group", name=re.compile(r"^Personal$", re.IGNORECASE))
        if personal_group.count() > 0 and personal_group.first.is_visible():
            assert (
                personal_group.first.get_by_role("link", name=re.compile(r"^People$", re.IGNORECASE)).count()
                >= 1
            )
        else:
            assert re.search(r"\bPersonal\b", nav.inner_text())
            assert nav.get_by_role("link", name=re.compile(r"^People$", re.IGNORECASE)).count() >= 1

        # Unified "Pipelines" link points to /pipeline.
        pipelines_link = nav.get_by_role("link", name=re.compile(r"^Pipelines$", re.IGNORECASE)).first
        pipelines_link.wait_for(state="visible", timeout=10_000)
        href = pipelines_link.get_attribute("href") or ""
        assert href.startswith("/pipeline"), f"Expected Pipelines href '/pipeline', got {href!r}"

        # Clicking People & Pipelines navigates cleanly.
        nav.get_by_role("link", name=re.compile(r"^People$", re.IGNORECASE)).first.click()
        driver.page.wait_for_url(re.compile(r"/people\b"), timeout=15_000)
        driver.assert_healthy()

        nav.get_by_role("link", name=re.compile(r"^Pipelines$", re.IGNORECASE)).first.click()
        driver.page.wait_for_url(re.compile(r"/pipeline\b"), timeout=15_000)
        driver.assert_healthy()
        assert_page_brand_neutral(driver.page)


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_t1_new_apprentice_starter_nav_unlocks_people_and_inbox(
    app_session: Callable[..., AppDriver],
) -> None:
    """new_apprentice ('700') STARTER_NAV unlocks Contacts-only People and Inbox with zero legacy items."""
    driver = app_session("new_apprentice")
    driver.goto("/")

    nav = driver.page.locator("nav[aria-label='Main']:visible").first
    nav.wait_for(state="visible", timeout=15_000)
    _assert_no_legacy_nav_items(nav)

    people_link = nav.get_by_role("link", name=re.compile(r"^People$", re.IGNORECASE)).first
    inbox_link = nav.get_by_role("link", name=re.compile(r"^Inbox$", re.IGNORECASE)).first
    people_link.wait_for(state="visible", timeout=10_000)
    inbox_link.wait_for(state="visible", timeout=10_000)

    # People opens Contacts-only view (no LockedPanel, no Team IBOs segment).
    people_link.click()
    driver.page.wait_for_url(re.compile(r"/people\b"), timeout=15_000)
    assert driver.page.locator(_LOCKED_PANEL_SELECTOR).count() == 0
    tasha_contact = SEEDED_FIXTURES["customers"]["c11"]["name"]
    driver.page.get_by_text(tasha_contact, exact=False).first.wait_for(state="visible", timeout=15_000)
    team_seg_re = re.compile(r"\bTeam\b.*IBO", re.IGNORECASE)
    main = driver.page.locator("main#main")
    assert (
        main.get_by_role("tab", name=team_seg_re)
        .or_(main.get_by_role("button", name=team_seg_re))
        .or_(main.get_by_role("radio", name=team_seg_re))
        .count()
        == 0
    )
    driver.assert_healthy()

    # Inbox opens cleanly without RouteGuard block.
    inbox_link.click()
    driver.page.wait_for_url(re.compile(r"/inbox\b"), timeout=15_000)
    assert driver.page.locator(_LOCKED_PANEL_SELECTOR).count() == 0
    driver.assert_healthy()

    # Customer Pipeline opens cleanly.
    driver.open_pipeline(board="customer")
    assert driver.page.locator(_LOCKED_PANEL_SELECTOR).count() == 0
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_t1_customize_steps_dialog_single_concise_helper_sentence(
    app_session: Callable[..., AppDriver],
) -> None:
    """CustomizeStepsDialog renders the single exact helper sentence once and omits removed copy."""
    driver = app_session("leader")
    driver.open_pipeline()

    trigger = driver.page.locator("main#main").get_by_role(
        "button", name=re.compile(r"Customize steps|Steps", re.IGNORECASE)
    ).first
    trigger.wait_for(state="visible", timeout=15_000)
    trigger.click()

    dlg = driver.dialog(name=re.compile(r"Customize.*steps", re.IGNORECASE)).first
    dlg.wait_for(state="visible", timeout=10_000)
    dlg_text = dlg.inner_text()

    occurrences = dlg_text.count(_CUSTOMIZE_HELPER_EXACT)
    assert occurrences == 1, (
        f"Expected exact helper sentence once, found {occurrences} in dialog text: {dlg_text!r}"
    )
    for removed in _REMOVED_CUSTOMIZE_SENTENCES:
        assert removed not in dlg_text, f"Removed legacy copy still present: {removed!r}"

    driver.page.keyboard.press("Escape")
    dlg.wait_for(state="hidden", timeout=8_000)
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_t1_details_tab_and_add_person_dialog_omit_manual_joined_date(
    app_session: Callable[..., AppDriver],
) -> None:
    """DetailsTab (view + edit) and AddPersonDialog do NOT render a manual Joined / Joined date input."""
    driver = app_session("leader")

    # 1. DetailsTab on /people/2 (Anita Patel): no Joined read row and no Joined date input in Edit mode.
    driver.open_person("2")
    details_tab = driver.page.get_by_role("tab", name=re.compile(r"^Details$", re.IGNORECASE))
    if details_tab.count() > 0 and details_tab.first.is_visible():
        details_tab.first.click()

    main = driver.page.locator("main#main")
    assert main.locator("dt").filter(has_text=_LEGACY_JOINED_LABEL_RE).count() == 0

    edit_btn = main.get_by_role("button", name=re.compile(r"^Edit$", re.IGNORECASE)).first
    edit_btn.wait_for(state="visible", timeout=10_000)
    edit_btn.click()

    assert main.get_by_label(_LEGACY_JOINED_LABEL_RE).count() == 0
    assert main.locator("#d-joined").count() == 0

    cancel_btn = main.get_by_role("button", name=re.compile(r"^Cancel$", re.IGNORECASE))
    if cancel_btn.count() > 0 and cancel_btn.first.is_visible():
        cancel_btn.first.click()
    else:
        driver.page.keyboard.press("Escape")

    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(get_persona("ibo").name, *SEEDED_SECRET_IDS),
    )
    driver.assert_healthy()

    # 2. AddPersonDialog on /people: no Joined / Joined date input.
    driver.open_people(seg="contacts")
    add_btn = main.get_by_role(
        "button", name=re.compile(r"^Add\s+(person|contact)", re.IGNORECASE)
    ).first
    add_btn.wait_for(state="visible", timeout=15_000)
    add_btn.click()

    dlg = driver.dialog().first
    dlg.wait_for(state="visible", timeout=10_000)
    assert dlg.get_by_label(_LEGACY_JOINED_LABEL_RE).count() == 0
    assert dlg.locator("input[name='joinedDate'], input[id*='joined']").count() == 0

    driver.page.keyboard.press("Escape")
    dlg.wait_for(state="hidden", timeout=8_000)
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F16")
@pytest.mark.mobile
@pytest.mark.visual
def test_f16_t1_mobile_bottom_tabbar_and_more_sheet_navigation(
    app_session: Callable[..., AppDriver],
) -> None:
    """At 375x812, mobile bottom tab bar + More/Me sheet navigate cleanly with zero legacy items/overflow."""
    for persona_key in ("ibo", "new_apprentice"):
        driver = app_session(persona_key, viewport="mobile")
        driver.goto("/")
        driver.dismiss_apprentice_notice()

        nav = driver.page.locator("nav[aria-label='Main']:visible").first
        nav.wait_for(state="visible", timeout=15_000)
        _assert_no_legacy_nav_items(nav)

        # Centered LogFab button is visible in mobile bottom bar.
        log_fab = nav.get_by_role(
            "button", name=re.compile(r"Log learning|check-in|contact|sale", re.IGNORECASE)
        )
        assert log_fab.count() >= 1 and log_fab.first.is_visible()

        # Open More / Me sheet and verify clean options without overflow.
        more_btn = driver.page.get_by_role(
            "button", name=re.compile(r"^(More: your profile.*|Me)$", re.IGNORECASE)
        ).first
        more_btn.wait_for(state="visible", timeout=10_000)
        more_btn.click()

        sheet = driver.dialog().first
        sheet.wait_for(state="visible", timeout=10_000)
        assert sheet.get_by_text(re.compile(r"\bSettings\b", re.IGNORECASE)).count() >= 1
        assert sheet.get_by_role("button", name=re.compile(r"^Feedback$", re.IGNORECASE)).count() >= 1
        assert sheet.get_by_role("button", name="Log out", exact=True).count() >= 1
        driver.assert_healthy(check_overflow=True)

        driver.page.keyboard.press("Escape")
        sheet.wait_for(state="hidden", timeout=8_000)

        # Navigate to main surfaces cleanly on mobile.
        driver.open_people(seg="contacts")
        driver.assert_healthy(check_overflow=True)
        driver.open_pipeline(board="customer")
        driver.assert_healthy(check_overflow=True)
        driver.open_inbox()
        driver.assert_healthy(check_overflow=True)


@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_t1_legacy_customers_and_conversions_redirects_work_cleanly(
    app_session: Callable[..., AppDriver],
) -> None:
    """Legacy /customers, /customers?tab=customers|list, and /pipeline?tab=conversions redirect cleanly."""
    driver = app_session("leader")

    # 1. /customers -> /pipeline?board=customer
    driver.goto("/customers")
    driver.page.wait_for_url(re.compile(r"/pipeline\b"), timeout=15_000)
    path, query = _url_parts(driver.page.url)
    assert path == "/pipeline"
    assert query.get("board") == ["customer"]
    driver.assert_healthy()

    # 2. /customers?tab=customers -> /people (Contacts segment)
    driver.goto("/customers", query={"tab": "customers"})
    driver.page.wait_for_url(re.compile(r"/people\b"), timeout=15_000)
    path, _ = _url_parts(driver.page.url)
    assert path == "/people"
    grace_name = SEEDED_FIXTURES["customers"]["c1"]["name"]
    driver.page.get_by_text(grace_name, exact=False).first.wait_for(state="visible", timeout=15_000)
    driver.assert_healthy()

    # 3. /customers?tab=list -> /people (Contacts segment)
    driver.goto("/customers", query={"tab": "list"})
    driver.page.wait_for_url(re.compile(r"/people\b"), timeout=15_000)
    path, _ = _url_parts(driver.page.url)
    assert path == "/people"
    dana_name = SEEDED_FIXTURES["pure_contacts"]["leader_warm"]["name"]
    driver.page.get_by_text(dana_name, exact=False).first.wait_for(state="visible", timeout=15_000)
    driver.assert_healthy()

    # 4. /pipeline?tab=conversions -> /pipeline with NO separate Conversions tab.
    driver.goto("/pipeline", query={"tab": "conversions"})
    driver.page.wait_for_url(re.compile(r"/pipeline\b"), timeout=15_000)
    path, _ = _url_parts(driver.page.url)
    assert path == "/pipeline"
    assert (
        driver.page.get_by_role("tab", name=re.compile(r"^Conversions$", re.IGNORECASE)).count()
        == 0
    )
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_t2_malformed_legacy_query_params_recover_without_crash(
    app_session: Callable[..., AppDriver],
) -> None:
    """Unknown or malformed legacy /customers and /pipeline query parameters settle cleanly."""
    driver = app_session("apprentice")

    cases: tuple[tuple[str, dict[str, str], set[str]], ...] = (
        ("/customers", {"tab": "unknown_legacy"}, {"/pipeline", "/people"}),
        ("/customers", {"tab": "list", "owner": "4"}, {"/people"}),
        ("/customers", {"tab": "list", "owner": "nonexistent-id"}, {"/people"}),
        ("/pipeline", {"tab": "conversions", "board": "customer"}, {"/pipeline"}),
        ("/pipeline", {"tab": "bogus", "board": "invalid"}, {"/pipeline"}),
    )
    for route, params, allowed_paths in cases:
        driver.goto(route, query=params)
        driver.page.wait_for_url(
            lambda u, allowed=allowed_paths: _url_parts(u)[0] in allowed,
            timeout=15_000,
        )
        path, _ = _url_parts(driver.page.url)
        assert path in allowed_paths, (
            f"Legacy URL {route}?{params} landed on unexpected path {path!r}"
        )
        assert (
            driver.page.get_by_role("tab", name=re.compile(r"^Conversions$", re.IGNORECASE)).count()
            == 0
        )
        driver.assert_healthy(check_overflow=True)


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_t2_candidate_route_guard_blocks_restricted_routes(
    app_session: Callable[..., AppDriver],
) -> None:
    """Candidate ('20') is guarded by RouteGuard from pipeline, customers, inbox, campaigns, team & feedback."""
    driver = app_session("candidate")

    for route, query in (
        ("/pipeline", None),
        ("/pipeline", {"board": "customer"}),
        ("/customers", None),
        ("/campaigns", None),
    ):
        driver.goto(route, query=query)
        _assert_locked_panel(driver.page, r"This opens when you register")
        driver.assert_healthy()

    # /customers?tab=list may hit RouteGuard directly OR redirect via beforeLoad to /people
    # (where CandidatePeople renders strictly self-scoped "Just you for now" with zero other people).
    driver.goto("/customers", query={"tab": "list"})
    main = driver.page.locator("main#main")
    locked_panel = driver.page.locator(_LOCKED_PANEL_SELECTOR)
    self_scoped_marker = main.get_by_text("Just you for now", exact=False)
    locked_panel.or_(self_scoped_marker).first.wait_for(state="visible", timeout=15_000)
    if locked_panel.count() > 0 and locked_panel.first.is_visible():
        _assert_locked_panel(driver.page, r"This opens when you register")
    else:
        path, _ = _url_parts(driver.page.url)
        assert path == "/people", (
            f"Expected candidate /customers?tab=list to lock or redirect to /people, got {driver.page.url!r}"
        )
        main_text = main.inner_text()
        assert "Just you for now" in main_text
        assert get_persona("leader").name not in main_text
        assert SEEDED_FIXTURES["customers"]["c1"]["name"] not in main_text
        assert SEEDED_FIXTURES["pure_contacts"]["leader_warm"]["name"] not in main_text
    driver.assert_healthy()

    # /inbox blocked for candidate (when chats switch is OFF or candidate gate applies).
    driver.open_inbox()
    _assert_locked_panel(
        driver.page, r"This opens when you register|isn't switched on for your team yet"
    )
    driver.assert_healthy()

    # /settings/team blocked for candidate.
    driver.open_settings_team()
    _assert_locked_panel(driver.page, r"Team settings are for leaders")
    driver.assert_healthy()

    # /settings/feedback blocked/redirected for candidate.
    driver.open_settings_feedback()
    _assert_non_admin_blocked_from_settings_feedback(driver)
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_t2_candidate_people_self_scoped_and_other_profiles_not_found(
    app_session: Callable[..., AppDriver],
) -> None:
    """Candidate ('20') sees 'Just you for now' on /people, own /people/20, and 'Person not found' on others."""
    driver = app_session("candidate")
    candidate = get_persona("candidate")
    leader = get_persona("leader")

    # /people -> CandidatePeople self-only view.
    driver.open_people()
    main = driver.page.locator("main#main")
    main.get_by_text("Just you for now", exact=False).first.wait_for(state="visible", timeout=15_000)
    assert candidate.name in main.inner_text()
    assert leader.name not in main.inner_text()
    assert main.get_by_role("button", name=re.compile(r"^Add\s+(person|contact)", re.IGNORECASE)).count() == 0
    driver.assert_healthy()

    # /people/20 -> own profile loads cleanly.
    driver.open_person(candidate.person_id)
    main.get_by_text(candidate.name, exact=False).first.wait_for(state="visible", timeout=15_000)
    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(candidate.name, leader.name, *SEEDED_SECRET_IDS),
    )
    driver.assert_healthy()

    # /people/1 and /people/c1 -> "Person not found", zero leaked details.
    for target_id, forbidden_name in (
        ("1", leader.name),
        ("c1", SEEDED_FIXTURES["customers"]["c1"]["name"]),
    ):
        driver.open_person(target_id)
        main.get_by_text("Person not found", exact=False).first.wait_for(
            state="visible", timeout=15_000
        )
        assert forbidden_name not in main.inner_text()
        driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_t2_new_apprentice_milestone_and_leader_route_guards(
    app_session: Callable[..., AppDriver],
) -> None:
    """new_apprentice ('700') is guarded from /mindmap, /reports, /people/4, /settings/team, and off switches."""
    driver = app_session("new_apprentice")

    for route in ("/mindmap", "/reports"):
        driver.goto(route)
        _assert_locked_panel(driver.page, r"This unlocks when you sponsor your first person")
        driver.assert_healthy()

    # /people/4 may render LockedPanel ("sponsor your first person") if RouteGuard keeps a
    # per-ID team gate, OR "Person not found" once can.people opens /people for new_apprentice
    # (upline Jamal Brown "4" is never visible to downline "700").
    driver.open_person("4")
    main = driver.page.locator("main#main")
    locked_panel = driver.page.locator(_LOCKED_PANEL_SELECTOR)
    not_found = main.get_by_text("Person not found", exact=False)
    locked_panel.or_(not_found).first.wait_for(state="visible", timeout=15_000)
    if locked_panel.count() > 0 and locked_panel.first.is_visible():
        _assert_locked_panel(driver.page, r"This unlocks when you sponsor your first person")
    else:
        not_found.first.wait_for(state="visible", timeout=10_000)
        assert get_persona("apprentice").name not in main.inner_text()
    driver.assert_healthy()

    driver.open_settings_team()
    _assert_locked_panel(driver.page, r"Team settings are for leaders")
    driver.assert_healthy()

    for route, feature_label in (("/chats", "Chats"), ("/library", "Library")):
        driver.goto(route)
        _assert_locked_panel(
            driver.page,
            rf"{feature_label} isn't switched on for your team yet|sponsor your first person",
        )
        driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_t2_ibo_and_apprentice_leader_and_disabled_feature_guards(
    app_session: Callable[..., AppDriver],
) -> None:
    """Non-leader ibo ('2') and apprentice ('4') are blocked from /settings/team and off feature switches."""
    for persona_key in ("ibo", "apprentice"):
        driver = app_session(persona_key)

        driver.open_settings_team()
        _assert_locked_panel(driver.page, r"Team settings are for leaders")
        driver.assert_healthy()

        for route, label in (
            ("/chats", "Chats"),
            ("/library", "Library"),
            ("/campaigns", "Campaigns"),
        ):
            driver.goto(route)
            _assert_locked_panel(driver.page, rf"{label} isn't switched on for your team yet")
            driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F16")
@pytest.mark.mobile
@pytest.mark.visual
def test_f16_t2_desktop_and_mobile_themes_reduced_motion_and_brand_neutrality(
    app_session: Callable[..., AppDriver],
) -> None:
    """Desktop 1440x900 and Mobile 375x812 shells stay overflow-free and brand-neutral across themes."""
    theme_matrix: tuple[tuple[Literal["light", "dark"], bool, Literal["no-preference", "reduce"]], ...] = (
        ("light", False, "no-preference"),
        ("dark", False, "no-preference"),
        ("light", True, "no-preference"),
        ("dark", True, "reduce"),
    )

    # Desktop 1440x900 across key navigation destinations.
    desktop_driver = app_session("leader", viewport="desktop")
    for route in ("/", "/people", "/pipeline", "/inbox", "/settings"):
        desktop_driver.goto(route)
        nav = desktop_driver.page.locator("nav[aria-label='Main']:visible").first
        _assert_no_legacy_nav_items(nav)
        assert_page_brand_neutral(desktop_driver.page)
        desktop_driver.assert_healthy(check_overflow=True)

    desktop_driver.goto("/")
    for theme, glass, motion in theme_matrix:
        desktop_driver.set_theme(theme, glass=glass, reduced_motion=motion)
        desktop_driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(desktop_driver.page)

    # Mobile 375x812 starter shell (new_apprentice) across themes + Sensitive redaction audit.
    mobile_driver = app_session("new_apprentice", viewport="mobile")
    tasha = get_persona("new_apprentice")
    mobile_driver.open_people(seg="contacts")
    mobile_driver.dismiss_apprentice_notice()
    for theme, glass, motion in theme_matrix:
        mobile_driver.set_theme(theme, glass=glass, reduced_motion=motion)
        mobile_driver.assert_healthy(check_overflow=True)
        assert_page_brand_neutral(mobile_driver.page)

    mobile_driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(
            tasha.name,
            SEEDED_FIXTURES["customers"]["c11"]["name"],
            *SEEDED_SECRET_IDS,
        ),
    )


@pytest.mark.tier2
@pytest.mark.feature("F16")
def test_f16_t2_settings_omits_admin_tools_even_for_app_admin(
    app_session: Callable[..., AppDriver],
    supabase_client: SupabaseOpaqueClient,
) -> None:
    """/settings omits 'Admin tools' even for app admin ('800') while keeping Feedback inbox intact."""
    admin_driver = app_session("admin")
    if admin_driver.config.mode == "supabase":
        assert supabase_client.as_persona("admin").is_app_admin() is True, (
            "Removing 'Admin tools' UI must keep public.app_admins / is_app_admin() active for admin."
        )
        assert supabase_client.as_persona("leader").is_app_admin() is False, (
            "Workspace leader ('1') must remain non-app-admin."
        )

    # 1. App admin ('800') on /settings: no 'Admin tools' section, card, or debug sub-headings.
    admin_driver.open_settings()
    _assert_settings_omits_admin_tools(admin_driver.page, persona_label="admin")
    admin_driver.assert_healthy(check_overflow=True)
    assert_page_brand_neutral(admin_driver.page)

    # 2. Admin-only Feedback inbox card STILL renders on /settings and opens /settings/feedback cleanly.
    main = admin_driver.page.locator("main#main")
    feedback_section = main.locator("section").filter(
        has=admin_driver.page.locator("a[href='/settings/feedback'], a[href^='/settings/feedback?']")
    ).first
    feedback_section.wait_for(state="visible", timeout=15_000)
    assert re.search(r"\bFeedback\s+inbox\b", feedback_section.inner_text(), flags=re.IGNORECASE), (
        "Admin /settings Feedback card must display 'Feedback inbox', "
        f"got: {feedback_section.inner_text()!r}"
    )

    feedback_link = feedback_section.locator(
        "a[href='/settings/feedback'], a[href^='/settings/feedback?']"
    ).first
    feedback_link.wait_for(state="visible", timeout=10_000)
    feedback_link.click()

    admin_driver.page.wait_for_url(re.compile(r"/settings/feedback\b"), timeout=15_000)
    admin_driver.wait_app_ready()

    fb_main = admin_driver.page.locator("main#main")
    fb_main.get_by_role(
        "heading", name=re.compile(r"^Feedback(\s+inbox)?$", re.IGNORECASE)
    ).first.wait_for(state="visible", timeout=15_000)
    assert fb_main.get_by_role("heading", name=re.compile(r"^My feedback$", re.IGNORECASE)).count() == 0

    triage_list = fb_main.locator("ul[aria-label='Feedback inbox']")
    empty_inbox = fb_main.get_by_text(
        re.compile(r"\bNo feedback(\s+reports?)?\s+yet\b", re.IGNORECASE)
    )
    triage_list.or_(empty_inbox).first.wait_for(state="visible", timeout=15_000)

    fb_path, _ = _url_parts(admin_driver.page.url)
    assert fb_path == "/settings/feedback", (
        f"Admin must remain on /settings/feedback, navigated to {admin_driver.page.url!r}"
    )
    assert admin_driver.page.locator(_LOCKED_PANEL_SELECTOR).count() == 0, (
        "Admin must not see LockedPanel on /settings/feedback."
    )
    fb_chrome_text = str(
        fb_main.evaluate(
            """(el) => {
                const clone = el.cloneNode(true);
                for (const node of clone.querySelectorAll(
                    "ul[aria-label='Feedback inbox'], section[aria-label='Feedback thread'], script, style"
                )) {
                    node.remove();
                }
                return (clone.textContent || "").trim();
            }"""
        )
    )
    assert not _EXPLICIT_ACCESS_DENIED_RE.search(fb_chrome_text), (
        f"Admin /settings/feedback must not show access-denied notice: {fb_chrome_text!r}"
    )
    assert "Couldn't load feedback" not in fb_chrome_text, (
        f"Admin /settings/feedback failed to load: {fb_chrome_text!r}"
    )
    admin_driver.assert_healthy(check_overflow=True)
    assert_page_brand_neutral(admin_driver.page)

    # 3. Non-admin workspace leader ('1', Maria) on /settings also omits 'Admin tools' (and Feedback inbox).
    leader_driver = app_session("leader")
    leader_driver.open_settings()
    _assert_settings_omits_admin_tools(leader_driver.page, persona_label="leader")
    assert leader_driver.page.locator("a[href*='/settings/feedback']").count() == 0, (
        "Non-admin leader must not see /settings/feedback links on /settings."
    )
    leader_driver.assert_healthy(check_overflow=True)
    assert_page_brand_neutral(leader_driver.page)
