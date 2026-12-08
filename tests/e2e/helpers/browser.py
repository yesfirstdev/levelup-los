"""Playwright/Chrome launch, viewport, error collection, overflow, and theme helpers."""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal
from weakref import WeakKeyDictionary

from helpers.config import E2EConfig

if TYPE_CHECKING:
    from playwright.sync_api import (
        Browser,
        BrowserContext,
        ConsoleMessage,
        Page,
        Playwright,
        Response,
    )

DESKTOP_VIEWPORT: dict[str, int] = {"width": 1440, "height": 900}
MOBILE_VIEWPORT: dict[str, int] = {"width": 375, "height": 812}

CHROME_LAUNCH_ARGS: tuple[str, ...] = (
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
)

ViewportKind = Literal["desktop", "mobile"]
ThemeName = Literal["light", "dark"]
ReducedMotionMode = Literal["no-preference", "reduce"]

_PAGE_COLLECTORS: WeakKeyDictionary[Any, ConsoleCollector] = WeakKeyDictionary()

_HTTP_5XX_CONSOLE_RE = re.compile(
    r"Failed to load resource:\s*the server responded with a status of 5\d\d\b",
    re.IGNORECASE,
)


@dataclass
class ConsoleCollector:
    """Captures browser console errors, uncaught page errors, and HTTP 5xx responses."""

    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)
    _attached_pages: list[int] = field(default_factory=list, init=False, repr=False)

    def attach(self, page: Page) -> None:
        page_id = id(page)
        if page_id in self._attached_pages:
            return
        self._attached_pages.append(page_id)
        _PAGE_COLLECTORS[page] = self

        def _on_console(msg: ConsoleMessage) -> None:
            if msg.type == "error":
                location = msg.location or {}
                url = location.get("url") or ""
                line = location.get("lineNumber")
                loc_suffix = f" ({url}:{line})" if url else ""
                self.console_errors.append(f"[console.error] {msg.text}{loc_suffix}")

        def _on_pageerror(exc: Exception) -> None:
            self.page_errors.append(f"[pageerror] {exc}")

        def _on_response(response: Response) -> None:
            with contextlib.suppress(Exception):
                status = response.status
                if status >= 500:
                    self.failed_requests.append(f"[http {status}] {response.url}")

        page.on("console", _on_console)
        page.on("pageerror", _on_pageerror)
        page.on("response", _on_response)

    def clear(self) -> None:
        self.console_errors.clear()
        self.page_errors.clear()
        self.failed_requests.clear()

    def errors(self, *, include_5xx: bool = False) -> list[str]:
        if include_5xx:
            return [*self.console_errors, *self.page_errors, *self.failed_requests]
        non_5xx_console = [
            entry for entry in self.console_errors if not _HTTP_5XX_CONSOLE_RE.search(entry)
        ]
        return [*non_5xx_console, *self.page_errors]


def get_console_collector(page: Page) -> ConsoleCollector:
    """Return the ``ConsoleCollector`` attached to a Playwright ``Page``."""
    collector = _PAGE_COLLECTORS.get(page)
    if collector is None:
        raise RuntimeError(
            "No ConsoleCollector is attached to this Page. Create pages via "
            "new_context_and_page() or call collector.attach(page) first."
        )
    return collector


def launch_browser(playwright: Playwright, config: E2EConfig) -> Browser:
    """Launch headless Chrome (or Playwright Chromium fallback when chrome_path is unset/missing)."""
    launch_kwargs: dict[str, Any] = {
        "headless": config.headless,
        "args": list(CHROME_LAUNCH_ARGS),
    }
    if config.slow_mo_ms > 0:
        launch_kwargs["slow_mo"] = config.slow_mo_ms
    if config.chrome_path and os.path.isfile(config.chrome_path):
        launch_kwargs["executable_path"] = config.chrome_path
    return playwright.chromium.launch(**launch_kwargs)


def new_context_and_page(
    browser: Browser,
    viewport: ViewportKind = "desktop",
    *,
    storage_state: dict[str, Any] | str | None = None,
    reduced_motion: ReducedMotionMode = "no-preference",
    color_scheme: ThemeName = "light",
    default_timeout_ms: int = 15_000,
) -> tuple[BrowserContext, Page, ConsoleCollector]:
    """Create an isolated ``BrowserContext`` and ``Page`` with error collection attached."""
    if viewport == "desktop":
        ctx_kwargs: dict[str, Any] = {
            "viewport": dict(DESKTOP_VIEWPORT),
            "reduced_motion": reduced_motion,
            "color_scheme": color_scheme,
        }
    elif viewport == "mobile":
        ctx_kwargs = {
            "viewport": dict(MOBILE_VIEWPORT),
            "is_mobile": True,
            "has_touch": True,
            "reduced_motion": reduced_motion,
            "color_scheme": color_scheme,
        }
    else:
        raise ValueError(f"Unsupported viewport {viewport!r}. Expected 'desktop' or 'mobile'.")

    if storage_state is not None:
        ctx_kwargs["storage_state"] = storage_state

    context = browser.new_context(**ctx_kwargs)
    page = context.new_page()
    page.set_default_timeout(default_timeout_ms)
    collector = ConsoleCollector()
    collector.attach(page)
    return context, page, collector


def assert_no_console_errors(
    target: Page | ConsoleCollector,
    *,
    allow_patterns: Sequence[str] = (),
    fail_on_5xx: bool = False,
) -> None:
    """Assert zero unexpected console errors or uncaught page errors.

    Accepts either a Playwright ``Page`` (with an attached collector) or a
    ``ConsoleCollector`` instance directly.
    """
    if isinstance(allow_patterns, (str, bytes)):
        raise TypeError(
            "allow_patterns must be a sequence of regex strings (e.g. ['favicon']), not a bare str/bytes."
        )
    collector = target if isinstance(target, ConsoleCollector) else get_console_collector(target)
    compiled = [re.compile(pattern) for pattern in allow_patterns]

    def _is_allowed(entry: str) -> bool:
        return any(regex.search(entry) for regex in compiled)

    unexpected = [entry for entry in collector.errors(include_5xx=fail_on_5xx) if not _is_allowed(entry)]
    if unexpected:
        formatted = "\n".join(f"  - {item}" for item in unexpected)
        raise AssertionError(f"Unexpected browser errors detected ({len(unexpected)}):\n{formatted}")


def assert_no_horizontal_overflow(page: Page, *, tolerance_px: int = 1) -> None:
    """Assert neither the document root nor visible fixed overlays overflow the viewport horizontally."""
    viewport = page.viewport_size
    viewport_width = int(viewport["width"]) if viewport and viewport.get("width") else None
    report = page.evaluate(
        """({ tolerance, viewportWidth }) => {
            const doc = document.documentElement;
            const clientWidth = Math.ceil(doc.clientWidth);
            const scrollWidth = Math.ceil(doc.scrollWidth);
            const innerWidth = Math.ceil(window.innerWidth);
            const limitWidth = viewportWidth ? Math.min(clientWidth, viewportWidth) : clientWidth;
            const overflowPx = scrollWidth - limitWidth;
            const offenders = [];
            const fixedOffenders = [];

            const describeEl = (el) => {
                const cls = typeof el.className === "string"
                    ? el.className.trim().split(/\\s+/).filter(Boolean).slice(0, 3).join(".")
                    : "";
                return `${el.tagName.toLowerCase()}${el.id ? "#" + el.id : ""}${cls ? "." + cls : ""}`;
            };

            const isNodeVisible = (el, ownStyle) => {
                if (
                    el.hasAttribute("hidden") ||
                    ownStyle.display === "none" ||
                    ownStyle.visibility === "hidden" ||
                    ownStyle.visibility === "collapse" ||
                    ownStyle.opacity === "0"
                ) {
                    return false;
                }
                let cur = el.parentElement;
                while (cur && cur.nodeType === Node.ELEMENT_NODE) {
                    if (cur.hasAttribute("hidden")) return false;
                    const s = window.getComputedStyle(cur);
                    if (s.display === "none" || s.opacity === "0") return false;
                    cur = cur.parentElement;
                }
                return true;
            };

            const isVisuallyHiddenSrOnly = (style) => (
                style.clip === "rect(0px, 0px, 0px, 0px)" ||
                style.clipPath === "inset(50%)"
            );

            const isClippedByIntermediateAncestor = (desc, container) => {
                let cur = desc.parentElement;
                while (cur && cur !== container) {
                    const s = window.getComputedStyle(cur);
                    if (s.overflowX !== "visible") {
                        return true;
                    }
                    cur = cur.parentElement;
                }
                return false;
            };

            const seenFixedEls = new Set();
            const recordFixedOffender = (targetEl, targetRect, parentFixedEl) => {
                const exceedsLeft = targetRect.left < -tolerance;
                const exceedsRight = targetRect.right > limitWidth + tolerance;
                if (!exceedsLeft && !exceedsRight) return;
                if (seenFixedEls.has(targetEl)) return;
                seenFixedEls.add(targetEl);
                const leftOverflowPx = exceedsLeft ? Math.ceil(-targetRect.left) : 0;
                const rightOverflowPx = exceedsRight ? Math.ceil(targetRect.right - limitWidth) : 0;
                const label = parentFixedEl
                    ? `${describeEl(targetEl)} (inside position:fixed ${describeEl(parentFixedEl)})`
                    : describeEl(targetEl);
                fixedOffenders.push({
                    label,
                    left: Math.round(targetRect.left),
                    right: Math.round(targetRect.right),
                    width: Math.round(targetRect.width),
                    leftOverflowPx,
                    rightOverflowPx,
                    overflowPx: Math.max(leftOverflowPx, rightOverflowPx),
                });
            };

            const nodes = Array.from(document.querySelectorAll("body *"));
            for (const el of nodes) {
                const style = window.getComputedStyle(el);
                if (!isNodeVisible(el, style)) continue;
                const rect = el.getBoundingClientRect();
                const hasSize = rect.width > 0 && rect.height > 0;

                if (hasSize && overflowPx > tolerance && rect.right > limitWidth + tolerance) {
                    offenders.push({
                        label: describeEl(el),
                        right: Math.round(rect.right),
                        width: Math.round(rect.width),
                        overflowPx: Math.round(rect.right - limitWidth),
                    });
                }

                if (style.position === "fixed") {
                    if (el.closest('[aria-hidden="true"], [hidden], [inert]')) continue;
                    if (isVisuallyHiddenSrOnly(style)) continue;
                    // Ignore completely off-canvas drawers (closed slide-overs)
                    if (hasSize && (rect.left >= limitWidth || rect.right <= 0)) continue;

                    if (hasSize) {
                        recordFixedOffender(el, rect, null);
                    }

                    // Also inspect visible unclipped descendants inside overflow-x:visible fixed containers
                    if (style.overflowX === "visible") {
                        for (const desc of el.querySelectorAll("*")) {
                            const descStyle = window.getComputedStyle(desc);
                            if (descStyle.position === "fixed") continue;
                            if (!isNodeVisible(desc, descStyle)) continue;
                            if (isVisuallyHiddenSrOnly(descStyle)) continue;
                            if (desc.closest('[aria-hidden="true"], [hidden], [inert]')) continue;
                            const dRect = desc.getBoundingClientRect();
                            if (dRect.width <= 0 || dRect.height <= 0) continue;
                            if (!hasSize && (dRect.left >= limitWidth || dRect.right <= 0)) continue;
                            if (isClippedByIntermediateAncestor(desc, el)) continue;
                            recordFixedOffender(desc, dRect, el);
                        }
                    }
                }
            }
            offenders.sort((a, b) => b.overflowPx - a.overflowPx);
            fixedOffenders.sort((a, b) => b.overflowPx - a.overflowPx);

            return {
                clientWidth,
                limitWidth,
                scrollWidth,
                innerWidth,
                overflowPx,
                offenders: offenders.slice(0, 5),
                fixedOffenders: fixedOffenders.slice(0, 5),
            };
        }""",
        {"tolerance": tolerance_px, "viewportWidth": viewport_width},
    )
    problems: list[str] = []
    if report["overflowPx"] > tolerance_px:
        offender_lines = "\n".join(
            f"  - {item['label']}: right={item['right']}px, width={item['width']}px (+{item['overflowPx']}px)"
            for item in report["offenders"]
        )
        details = f"\nWidest offending elements:\n{offender_lines}" if offender_lines else ""
        problems.append(
            f"Horizontal overflow detected: scrollWidth={report['scrollWidth']}px > "
            f"limitWidth={report['limitWidth']}px (+{report['overflowPx']}px, "
            f"tolerance={tolerance_px}px, clientWidth={report['clientWidth']}px, "
            f"innerWidth={report['innerWidth']}px).{details}"
        )

    if report["fixedOffenders"]:
        fixed_lines_list: list[str] = []
        for item in report["fixedOffenders"]:
            side_parts: list[str] = []
            if item["leftOverflowPx"] > 0:
                side_parts.append(f"+{item['leftOverflowPx']}px left past 0px")
            if item["rightOverflowPx"] > 0:
                side_parts.append(
                    f"+{item['rightOverflowPx']}px right past limitWidth={report['limitWidth']}px"
                )
            side_desc = ", ".join(side_parts)
            fixed_lines_list.append(
                f"  - {item['label']}: left={item['left']}px, right={item['right']}px, "
                f"width={item['width']}px ({side_desc})"
            )
        fixed_lines = "\n".join(fixed_lines_list)
        problems.append(
            f"Horizontal overflow detected on position:fixed element(s) "
            f"(tolerance={tolerance_px}px):\n{fixed_lines}"
        )

    if problems:
        raise AssertionError("\n".join(problems))


def set_reduced_motion(page: Page, reduce: bool = True) -> None:
    """Emulate OS ``prefers-reduced-motion`` media feature."""
    page.emulate_media(reduced_motion="reduce" if reduce else "no-preference")


def set_theme_mode(
    page: Page,
    theme: ThemeName = "light",
    *,
    glass: bool = False,
    reduced_motion: bool | ReducedMotionMode | None = None,
) -> None:
    """Switch light/dark theme, glass attribute, and optional reduced-motion emulation.

    Operates strictly via media emulation and root DOM attributes without
    hardcoding any brand storage prefix.
    """
    if theme not in ("light", "dark"):
        raise ValueError(f"Unsupported theme {theme!r}. Expected 'light' or 'dark'.")

    media_kwargs: dict[str, Any] = {"color_scheme": theme}
    if reduced_motion is not None:
        if isinstance(reduced_motion, bool):
            media_kwargs["reduced_motion"] = "reduce" if reduced_motion else "no-preference"
        elif reduced_motion in ("reduce", "no-preference"):
            media_kwargs["reduced_motion"] = reduced_motion
        else:
            raise ValueError(f"Unsupported reduced_motion value: {reduced_motion!r}")

    page.emulate_media(**media_kwargs)

    state = page.evaluate(
        """async ({ theme, glass }) => {
            const root = document.documentElement;
            const wantDark = theme === "dark";
            try {
                for (let i = localStorage.length - 1; i >= 0; i--) {
                    const k = localStorage.key(i);
                    if (k && k.endsWith(".theme")) {
                        localStorage.removeItem(k);
                    }
                }
            } catch (_) {
                // Opaque origins such as about:blank do not expose localStorage.
            }
            root.classList.toggle("dark", wantDark);
            root.style.colorScheme = theme;
            root.dataset.glass = glass ? "on" : "off";
            await new Promise((resolve) =>
                requestAnimationFrame(() => requestAnimationFrame(resolve))
            );
            return {
                isDark: root.classList.contains("dark"),
                colorScheme: root.style.colorScheme,
                glass: root.dataset.glass,
            };
        }""",
        {"theme": theme, "glass": bool(glass)},
    )

    expected_dark = theme == "dark"
    expected_glass = "on" if glass else "off"
    if state["isDark"] != expected_dark or state["glass"] != expected_glass:
        raise AssertionError(
            f"Theme/glass state mismatch after set_theme_mode(theme={theme!r}, glass={glass!r}): "
            f"got isDark={state['isDark']}, colorScheme={state['colorScheme']!r}, glass={state['glass']!r}"
        )
