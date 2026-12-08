"""Opaque-box semantic browser driver for user-facing CRM routes and controls.

Interacts strictly via URL routes, ARIA roles/labels/text, and documented DOM
attributes. Never imports app source code or inspects React/Zustand internals.
"""

from __future__ import annotations

import contextlib
import re
import time
from collections.abc import Callable, Sequence
from re import Pattern
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlencode, urlsplit

from helpers.browser import (
    ConsoleCollector,
    ReducedMotionMode,
    ThemeName,
    assert_no_console_errors,
    assert_no_horizontal_overflow,
    set_theme_mode,
)
from helpers.config import E2EConfig
from helpers.personas import Persona, get_persona
from helpers.sensitive import SensitiveAuditResult, assert_sensitive_redaction

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Locator, Page

_LOADING_STATUS_RE = re.compile(r"Signing you in|Loading your team", re.IGNORECASE)
_PUBLIC_PATH_PREFIXES = ("/login", "/auth/callback", "/invite", "/oauth/authorize")


def _url_path(url: str) -> str:
    """Return the normalized path component of a URL (stripping query and fragment)."""
    return urlsplit(url).path


def _is_login_url(url: str) -> bool:
    """Return True when the URL path is ``/login`` (regardless of query params or trailing slash)."""
    return _url_path(url).rstrip("/") == "/login"


def _is_public_url(url: str) -> bool:
    """Return True when the URL path matches a documented public unauthenticated route."""
    path = _url_path(url).rstrip("/") or "/"
    for prefix in _PUBLIC_PATH_PREFIXES:
        clean = prefix.rstrip("/")
        if path == clean or path.startswith(f"{clean}/"):
            return True
    return False


class AppDriver:
    """High-level semantic browser session for one persona in an isolated context."""

    def __init__(
        self,
        *,
        page: Page,
        context: BrowserContext,
        collector: ConsoleCollector,
        config: E2EConfig,
        persona: Persona | None = None,
    ) -> None:
        self.page = page
        self.context = context
        self.collector = collector
        self.config = config
        self.persona = persona
        self._cleanups: list[Callable[[], Any]] = []
        self._last_login_used_ui: bool = False

    # ------------------------------------------------------------------
    # Teardown cleanup hook registry
    # ------------------------------------------------------------------
    def add_cleanup(self, fn: Callable[[], Any]) -> None:
        """Register a teardown callback executed in LIFO order when the session closes."""
        self._cleanups.append(fn)

    def run_cleanups(self) -> None:
        """Execute all registered cleanup callbacks in LIFO order."""
        errors: list[Exception] = []
        while self._cleanups:
            fn = self._cleanups.pop()
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        if errors:
            if len(errors) == 1:
                raise errors[0]
            details = "; ".join(f"{type(e).__name__}: {e}" for e in errors)
            raise RuntimeError(f"Multiple AppDriver cleanup errors: {details}") from errors[0]

    # ------------------------------------------------------------------
    # Navigation & readiness
    # ------------------------------------------------------------------
    def url(self, path: str, query: dict[str, Any] | None = None) -> str:
        """Build an absolute app URL from a route path and optional query mapping."""
        clean_path = path if path.startswith("/") else f"/{path}"
        full = f"{self.config.base_url}{clean_path}"
        if query:
            filtered = {k: str(v) for k, v in query.items() if v is not None and str(v) != ""}
            if filtered:
                sep = "&" if "?" in full else "?"
                full = f"{full}{sep}{urlencode(filtered)}"
        return full

    def goto(
        self,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        wait_ready: bool = True,
    ) -> None:
        """Navigate to a route path and optionally wait for the app shell to settle."""
        self.page.goto(self.url(path, query=query), wait_until="domcontentloaded")
        if wait_ready:
            self.wait_app_ready()

    def wait_app_ready(self, *, timeout_ms: int | None = None) -> None:
        """Wait for initial auth/team loading status to finish and the page landmark to appear."""
        timeout = timeout_ms or self.config.default_timeout_ms
        loading_status = self.page.locator("[role='status']").filter(has_text=_LOADING_STATUS_RE)
        with contextlib.suppress(Exception):
            loading_status.first.wait_for(state="hidden", timeout=timeout)

        if _is_public_url(self.page.url):
            self.page.locator(
                "main:visible, form:visible, ul[aria-label='Demo users']:visible, h1:visible, h2:visible"
            ).first.wait_for(
                state="visible",
                timeout=timeout,
            )
            return

        self.page.locator("main#main").wait_for(state="visible", timeout=timeout)
        self.page.locator("nav[aria-label='Main']:visible").first.wait_for(
            state="visible",
            timeout=timeout,
        )

    # ------------------------------------------------------------------
    # Authentication & persona switching
    # ------------------------------------------------------------------
    def login_as(self, persona_key: str, *, via_ui: bool = True) -> Persona:
        """Sign in as one of the 7 seeded demo personas in either local or Supabase mode."""
        persona = get_persona(persona_key)
        timeout = max(self.config.default_timeout_ms, 20_000)

        if self.config.mode == "local":
            self.page.goto(self.url("/login"), wait_until="domcontentloaded")
            demo_list = self.page.locator("ul[aria-label='Demo users']")
            demo_list.wait_for(state="visible", timeout=timeout)
            demo_list.get_by_role(
                "button", name=re.compile(re.escape(persona.name))
            ).first.click()
            self.page.wait_for_url(
                lambda u: not _is_login_url(u),
                timeout=timeout,
            )
            self.wait_app_ready(timeout_ms=timeout)
            self.persona = persona
            self._last_login_used_ui = True
            return persona

        # Supabase mode
        loading = self.page.locator("[role='status']").filter(has_text=_LOADING_STATUS_RE)

        if not via_ui:
            self.page.goto(self.url("/"), wait_until="domcontentloaded")

            auth_shell = self.page.locator("main#main:visible")
            main_nav = self.page.locator("nav[aria-label='Main']:visible")
            login_ui = self.page.locator(
                "form:visible, ul[aria-label='Demo users']:visible, button:has-text('Use a password instead'):visible"
            )

            deadline = time.monotonic() + (timeout / 1000.0)
            settled_authenticated = False
            while time.monotonic() < deadline:
                remaining_ms = max(250, int((deadline - time.monotonic()) * 1000))
                if loading.count() > 0 and loading.first.is_visible():
                    with contextlib.suppress(Exception):
                        loading.first.wait_for(state="hidden", timeout=remaining_ms)

                current_url = self.page.url
                if _is_login_url(current_url):
                    if login_ui.count() > 0 and login_ui.first.is_visible():
                        settled_authenticated = False
                        break
                elif (
                    auth_shell.count() > 0
                    and auth_shell.first.is_visible()
                    and main_nav.count() > 0
                    and main_nav.first.is_visible()
                ):
                    settled_authenticated = True
                    break

                with contextlib.suppress(Exception):
                    auth_shell.or_(login_ui).first.wait_for(
                        state="visible",
                        timeout=min(remaining_ms, 500),
                    )
                self.page.wait_for_timeout(50)

            if (
                settled_authenticated
                and not _is_login_url(self.page.url)
                and auth_shell.count() > 0
                and auth_shell.first.is_visible()
            ):
                self.persona = persona
                self._last_login_used_ui = False
                return persona

            # Stale/missing session landed on /login (or failed to settle authenticated): fall back to UI login.
            if not _is_login_url(self.page.url):
                self.page.goto(self.url("/login"), wait_until="domcontentloaded")
                with contextlib.suppress(Exception):
                    loading.first.wait_for(state="hidden", timeout=timeout)
        else:
            self.page.goto(self.url("/login"), wait_until="domcontentloaded")
            with contextlib.suppress(Exception):
                loading.first.wait_for(state="hidden", timeout=timeout)
            if not _is_login_url(self.page.url):
                self.logout()

        # SignInForm opens in magic-link mode by default; reveal password input if needed.
        email_input = self.page.get_by_label("Email")
        email_input.wait_for(state="visible", timeout=timeout)
        password_input = self.page.get_by_label("Password")
        switch_btn = self.page.get_by_role("button", name="Use a password instead")
        if not password_input.is_visible():
            switch_btn.wait_for(state="visible", timeout=timeout)
            switch_btn.click()
            password_input.wait_for(state="visible", timeout=timeout)

        email_input.fill(persona.email)
        password_input.fill(persona.password)
        self.page.get_by_role("button", name="Sign in", exact=True).click()

        with contextlib.suppress(Exception):
            loading.first.wait_for(state="hidden", timeout=timeout)
        self.page.wait_for_url(
            lambda u: not _is_login_url(u),
            timeout=timeout,
        )
        self.wait_app_ready(timeout_ms=timeout)
        self.persona = persona
        self._last_login_used_ui = True
        return persona

    def logout(self) -> None:
        """Sign out cleanly via Desktop account menu, Mobile More/Me sheet, or /settings fallback."""
        timeout = self.config.default_timeout_ms
        logged_out = False

        account_btn = self.page.get_by_role("button", name="Account menu")
        if account_btn.count() > 0 and account_btn.first.is_visible():
            account_btn.first.click()
            logout_item = self.page.get_by_role("menuitem", name="Log out", exact=True)
            logout_item.first.wait_for(state="visible", timeout=5_000)
            logout_item.first.click()
            logged_out = True
        else:
            more_btn = self.page.get_by_role(
                "button", name=re.compile(r"^(More: your profile.*|Me)$", re.IGNORECASE)
            )
            if more_btn.count() > 0 and more_btn.first.is_visible():
                more_btn.first.click()
                logout_in_sheet = self.page.get_by_role("button", name="Log out", exact=True)
                with contextlib.suppress(Exception):
                    logout_in_sheet.first.wait_for(state="visible", timeout=5_000)
                    logout_in_sheet.first.click()
                    logged_out = True

        if not logged_out:
            self.page.goto(self.url("/settings"), wait_until="domcontentloaded")
            logout_btn = self.page.get_by_role("button", name="Log out", exact=True)
            logout_btn.first.wait_for(state="visible", timeout=timeout)
            logout_btn.first.click()

        self.page.wait_for_url(
            lambda u: _is_login_url(u),
            timeout=timeout,
        )
        self.page.get_by_role(
            "heading", name=re.compile(r"Choose a demo user|Sign in", re.IGNORECASE)
        ).first.wait_for(state="visible", timeout=timeout)
        self.persona = None

    def switch_persona(self, persona_key: str, *, via_ui: bool = True) -> Persona:
        """Log out of the current session (if signed in) and sign in as another persona."""
        if self.page.url.startswith("http") and not _is_login_url(self.page.url):
            self.logout()
        return self.login_as(persona_key, via_ui=via_ui)

    # ------------------------------------------------------------------
    # Canonical route helpers
    # ------------------------------------------------------------------
    def open_people(
        self,
        *,
        seg: str | None = None,
        query: dict[str, str] | None = None,
    ) -> None:
        params: dict[str, Any] = dict(query or {})
        if seg is not None:
            params["seg"] = seg
        self.goto("/people", query=params or None)

    def open_person(self, person_id: str) -> None:
        self.goto(f"/people/{person_id}")

    def open_pipeline(
        self,
        *,
        board: Literal["customer", "recruiting"] | None = None,
        person: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> None:
        params: dict[str, Any] = dict(extra or {})
        if board is not None:
            params["board"] = board
        if person is not None:
            params["person"] = person
        self.goto("/pipeline", query=params or None)

    def open_mindmap(self) -> None:
        self.goto("/mindmap")

    def open_settings(self) -> None:
        self.goto("/settings")

    def open_settings_team(self) -> None:
        self.goto("/settings/team")

    def open_settings_feedback(self, *, feedback_id: str | None = None) -> None:
        query = {"id": feedback_id} if feedback_id else None
        self.goto("/settings/feedback", query=query)

    def open_inbox(self, *, feedback_id: str | None = None) -> None:
        query = {"feedback": feedback_id} if feedback_id else None
        self.goto("/inbox", query=query)

    # ------------------------------------------------------------------
    # Accessible UI helpers
    # ------------------------------------------------------------------
    def dialog(self, name: str | Pattern[str] | None = None) -> Locator:
        if name is None:
            return self.page.get_by_role("dialog")
        return self.page.get_by_role("dialog", name=name)

    def alert_dialog(self, name: str | Pattern[str] | None = None) -> Locator:
        if name is None:
            return self.page.get_by_role("alertdialog")
        return self.page.get_by_role("alertdialog", name=name)

    def toasts(self) -> list[str]:
        locator = self.page.locator("[data-sonner-toast]")
        count = locator.count()
        texts: list[str] = []
        for idx in range(count):
            text = locator.nth(idx).inner_text().strip()
            if text:
                texts.append(text)
        return texts

    def wait_for_toast(
        self,
        pattern: str | Pattern[str],
        *,
        timeout_ms: int = 8_000,
    ) -> str:
        regex = re.compile(pattern, re.IGNORECASE) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < deadline:
            for text in self.toasts():
                if regex.search(text):
                    return text
            self.page.wait_for_timeout(150)
        raise AssertionError(
            f"Timed out after {timeout_ms}ms waiting for toast matching {regex.pattern!r}. "
            f"Visible toasts: {self.toasts()!r}"
        )

    def dismiss_apprentice_notice(self) -> bool:
        """Dismiss the apprentice contract-year notice banner if currently shown."""
        banner = self.page.locator("main#main").get_by_text(
            re.compile(r"Apprentice account", re.IGNORECASE)
        )
        if banner.count() == 0 or not banner.first.is_visible():
            return False
        dismiss_btn = self.page.locator("main#main button[aria-label='Dismiss']")
        if dismiss_btn.count() > 0 and dismiss_btn.first.is_visible():
            dismiss_btn.first.click()
            return True
        return False

    def set_theme(
        self,
        theme: ThemeName,
        *,
        glass: bool = False,
        reduced_motion: bool | ReducedMotionMode | None = None,
    ) -> None:
        set_theme_mode(self.page, theme=theme, glass=glass, reduced_motion=reduced_motion)

    def set_theme_via_ui(self, theme: Literal["light", "dark", "auto"]) -> None:
        """Change theme through the visible Account menu, Mobile sheet, or Settings Theme control."""
        label_map = {"light": "Light", "dark": "Dark", "auto": "Auto"}
        if theme not in label_map:
            raise ValueError(f"Unsupported theme {theme!r}. Expected 'light', 'dark', or 'auto'.")
        label = label_map[theme]

        account_btn = self.page.get_by_role("button", name="Account menu")
        if account_btn.count() > 0 and account_btn.first.is_visible():
            account_btn.first.click()
            radio = self.page.get_by_role("menuitemradio", name=label, exact=True)
            try:
                radio.first.wait_for(state="visible", timeout=3_000)
                radio.first.click()
                return
            except Exception:  # noqa: BLE001
                self.page.keyboard.press("Escape")
        else:
            more_btn = self.page.get_by_role(
                "button", name=re.compile(r"^(More: your profile.*|Me)$", re.IGNORECASE)
            )
            if more_btn.count() > 0 and more_btn.first.is_visible():
                more_btn.first.click()
                sheet_dialog = self.page.get_by_role("dialog")
                sheet_control = sheet_dialog.get_by_role(
                    "menuitemradio", name=label, exact=True
                ).or_(
                    sheet_dialog.get_by_role("button", name=label, exact=True)
                )
                try:
                    sheet_control.first.wait_for(state="visible", timeout=3_000)
                    sheet_control.first.click()
                    if sheet_dialog.count() > 0 and sheet_dialog.first.is_visible():
                        self.page.keyboard.press("Escape")
                    return
                except Exception:  # noqa: BLE001
                    self.page.keyboard.press("Escape")

        # Fallback: /settings Appearance Theme button group (works on desktop and mobile)
        self.open_settings()
        theme_group = self.page.locator("[role='group'][aria-label='Theme']")
        theme_group.first.wait_for(state="visible", timeout=self.config.default_timeout_ms)
        theme_group.first.get_by_role("button", name=label, exact=True).click()

    def assert_healthy(
        self,
        *,
        check_overflow: bool = True,
        allow_console_patterns: Sequence[str] = (),
        fail_on_5xx: bool = False,
    ) -> None:
        """Assert zero console/page errors and (optionally) zero horizontal overflow."""
        assert_no_console_errors(
            self.collector,
            allow_patterns=allow_console_patterns,
            fail_on_5xx=fail_on_5xx,
        )
        if check_overflow:
            assert_no_horizontal_overflow(self.page)

    def assert_sensitive(
        self,
        expected_kinds: Sequence[str],
        *,
        forbidden_raw_values: Sequence[str] = (),
        root_selector: str = "body",
    ) -> SensitiveAuditResult:
        """Run ``assert_sensitive_redaction`` against the active page."""
        return assert_sensitive_redaction(
            self.page,
            expected_kinds,
            forbidden_raw_values=forbidden_raw_values,
            root_selector=root_selector,
        )
