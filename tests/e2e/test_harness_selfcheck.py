"""E2E-0 harness self-check tests (``@pytest.mark.infra`` ONLY).

Verifies real headless Chrome + Playwright behavior, console/page error capture,
horizontal overflow detection, ``<Sensitive>`` DOM redaction, light/dark/glass &
reduced-motion toggling, multi-context isolation, ``AppDriver`` UI flows,
``SupabaseOpaqueClient`` caching/CRUD/RPC/security, ``AgentClient`` HTTP/MCP/OAuth
2.1 + A1..A5 semantics, ``run.py`` CLI & threshold math, and ``brand_guard.py``
neutrality — without mutating local Supabase Postgres or importing from ``src/``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

# Import pure runner helpers directly for threshold validation tests
import run as e2e_runner
from helpers.agent_client import (
    AgentClient,
    AgentConnectionHandle,
    AgentResponse,
    McpResult,
    assert_destructive_hint,
    assert_no_secret_leak,
    generate_pkce,
    get_tool_annotations,
)
from helpers.app_driver import AppDriver, _is_login_url, _is_public_url
from helpers.brand_guard import (
    assert_files_brand_neutral,
    assert_page_brand_neutral,
    check_email_domains,
    discover_forbidden_brand_terms,
    find_brand_leaks,
    read_current_brand,
    scan_directory_for_brand_leaks,
    scan_text_for_brand_leaks,
)
from helpers.browser import (
    DESKTOP_VIEWPORT,
    MOBILE_VIEWPORT,
    assert_no_console_errors,
    assert_no_horizontal_overflow,
    get_console_collector,
    new_context_and_page,
    set_reduced_motion,
    set_theme_mode,
)
from helpers.config import (
    DEFAULT_BASE_URL,
    DEFAULT_SUPABASE_URL,
    E2EConfig,
    assert_not_service_role_key,
    load_config,
    resolve_repo_root,
)
from helpers.personas import (
    DEMO_PASSWORD,
    PERSONAS,
    SEEDED_FIXTURES,
    SEEDED_SECRET_IDS,
    UPLINE_CHAIN,
    WORKSPACE_ID,
    WORKSPACE_NAME,
    get_persona,
)
from helpers.sensitive import (
    SENSITIVE_KINDS,
    assert_sensitive_redaction,
    audit_sensitive_dom,
)
from helpers.supabase_opaque import (
    AGENT_CONNECTIONS_COLUMNS,
    SupabaseError,
    SupabaseOpaqueClient,
)

pytestmark = pytest.mark.infra


# ======================================================================
# Ephemeral loopback fixture servers (zero external side effects)
# ======================================================================


def _start_server(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def harness_html_server() -> Any:
    """Local HTTP server rendering realistic test pages for real headless Chrome checks."""
    pages: dict[str, str] = {
        "/clean": """<!doctype html>
<html lang="en" data-glass="off">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Clean Responsive Harness Page</title>
  <style>
    :root {
      --surface: rgb(255, 255, 255);
      --glass-tint-reading: rgba(255, 255, 255, 0.72);
      --surface-fill: var(--surface);
    }
    html.dark {
      --surface: rgb(18, 22, 32);
      --glass-tint-reading: rgba(18, 22, 32, 0.68);
    }
    html[data-glass="on"] {
      --surface-fill: var(--glass-tint-reading);
    }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: sans-serif; background: var(--surface-fill); }
    .card { width: 100%; max-width: 100%; padding: 16px; background: var(--surface-fill); }
  </style>
</head>
<body>
  <main id="main">
    <div class="card">
      <h1>Harness Page</h1>
      <p>Brand-neutral Demo Team content.</p>
    </div>
  </main>
</body>
</html>""",
        "/console-error": """<!doctype html>
<html><body><main id="main">Console error test</main>
<script>console.error("deliberate-e2e-console-err");</script>
</body></html>""",
        "/page-error": """<!doctype html>
<html><body><main id="main">Page error test</main>
<script>setTimeout(() => { throw new Error("deliberate-e2e-pageerror"); }, 10);</script>
</body></html>""",
        "/overflow-wide": """<!doctype html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>body{margin:0;} .wide{width:600px;height:40px;background:#ccc;}</style>
</head>
<body><div id="offender" class="wide">Too wide for mobile</div></body></html>""",
        "/overflow-boundary": """<!doctype html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>body{margin:0;}</style>
</head>
<body><div id="edge-box" style="height:20px;background:#ddd;"></div></body></html>""",
        "/sensitive-clean": """<!doctype html>
<html><body>
  <main id="main">
    <span data-sensitive="name">Anita Patel</span>
    <span data-sensitive="phone">512-555-0102</span>
    <span data-sensitive="email">anita@example.com</span>
    <span data-sensitive="address">Austin, TX</span>
    <span data-sensitive="id-number">IBO-1002</span>
    <p data-sensitive="note">Met at community coffee meetup</p>
    <p data-sensitive="message">Looking forward to Thursday!</p>
    <img data-sensitive="photo" alt="Avatar" width="32" height="32"
         src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='32' height='32'%3E%3Crect width='32' height='32' fill='%234f46e5'/%3E%3C/svg%3E" />
    <div data-sonner-toast="true">
      <div data-title="">Saved Anita Patel</div>
      <div data-description="">Phone 512-555-0102 updated</div>
    </div>
  </main>
</body></html>""",
        "/sensitive-invalid-kind": """<!doctype html>
<html><body><span data-sensitive="ssn">123-45-6789</span></body></html>""",
        "/sensitive-leaks": """<!doctype html>
<html><body>
  <main id="main">
    <span data-sensitive="name">Maria Reyes</span>
    <p id="leak-text">Call 512-555-0102 today</p>
    <input id="leak-input" type="text" value="anita@example.com" />
    <select id="leak-select">
      <option value="1" selected>Austin, TX</option>
    </select>
    <svg width="200" height="40">
      <text x="10" y="25">IBO-1002</text>
    </svg>
  </main>
</body></html>""",
        "/login": """<!doctype html>
<html><body>
  <h2>Sign in</h2>
  <form id="login-form">
    <label for="signin-email">Email</label>
    <input id="signin-email" type="email" />
    <div id="pw-wrap" style="display:none;">
      <label for="signin-password">Password</label>
      <input id="signin-password" type="password" />
    </div>
    <button type="button" id="toggle-pw">Use a password instead</button>
    <button type="submit">Sign in</button>
  </form>
  <script>
    document.getElementById("toggle-pw").addEventListener("click", () => {
      document.getElementById("pw-wrap").style.display = "block";
    });
    document.getElementById("login-form").addEventListener("submit", (e) => {
      e.preventDefault();
      localStorage.setItem("nmcrm.auth", document.getElementById("signin-email").value);
      window.location.href = "/?signedin=1";
    });
  </script>
</body></html>""",
        "/": """<!doctype html>
<html><body>
  <header>
    <nav aria-label="Main"><a href="/pipeline">Pipelines</a></nav>
    <button type="button" aria-label="Account menu" id="acct-btn">Account</button>
    <div role="menu" id="acct-menu" style="display:none;">
      <button type="button" role="menuitem" id="logout-item">Log out</button>
    </div>
  </header>
  <main id="main">
    <h1>Demo Team Home</h1>
    <div data-sonner-toast="true"><div data-title="">Welcome back</div></div>
  </main>
  <script>
    document.getElementById("acct-btn").addEventListener("click", () => {
      document.getElementById("acct-menu").style.display = "block";
    });
    document.getElementById("logout-item").addEventListener("click", () => {
      localStorage.removeItem("nmcrm.auth");
      window.location.href = "/login";
    });
  </script>
</body></html>""",
        "/pipeline": """<!doctype html>
<html><body>
  <header>
    <nav aria-label="Main"><a href="/pipeline">Pipelines</a></nav>
    <button type="button" aria-label="Account menu" id="acct-btn">Account</button>
    <div role="menu" id="acct-menu" style="display:none;">
      <button type="button" role="menuitem" id="logout-item">Log out</button>
    </div>
  </header>
  <main id="main"><h1>Unified Pipeline</h1></main>
  <script>
    document.getElementById("acct-btn").addEventListener("click", () => {
      document.getElementById("acct-menu").style.display = "block";
    });
    document.getElementById("logout-item").addEventListener("click", () => {
      localStorage.removeItem("nmcrm.auth");
      window.location.href = "/login";
    });
  </script>
</body></html>""",
        "/settings": """<!doctype html>
<html><body>
  <nav aria-label="Main"><a href="/settings">Settings</a></nav>
  <main id="main">
    <h1>Settings</h1>
    <button type="button" id="settings-logout">Log out</button>
  </main>
  <script>
    document.getElementById("settings-logout").addEventListener("click", () => {
      localStorage.removeItem("nmcrm.auth");
      window.location.href = "/login";
    });
  </script>
</body></html>""",
        "/fetch-500": """<!doctype html>
<html><body>
  <main id="main">HTTP 500 subresource probe</main>
  <img src="/boom-500" alt="broken" />
  <script>fetch("/boom-500").catch(() => {});</script>
</body></html>""",
        "/theme-init": """<!doctype html>
<html lang="en" data-glass="off">
<head>
  <meta charset="utf-8" />
  <script>
    (function initTheme() {
      const saved = localStorage.getItem("nmcrm.theme");
      const wantDark = saved === "dark";
      document.documentElement.classList.toggle("dark", wantDark);
    })();
  </script>
</head>
<body><main id="main">Theme init probe</main></body>
</html>""",
        "/overflow-fixed": """<!doctype html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>body{margin:0;}</style>
</head>
<body>
  <main id="main">Mobile fixed overlay probe</main>
  <div id="fixed-off" style="position:fixed;top:10px;left:300px;width:200px;height:40px;background:#ccc;">Pie overflow</div>
  <div id="closed-drawer" style="position:fixed;top:0;left:375px;width:280px;height:400px;background:#eee;">Drawer</div>
  <div id="hidden-fixed" aria-hidden="true" style="position:fixed;top:60px;left:300px;width:200px;height:40px;">Hidden</div>
</body></html>""",
        "/mobile-shell": """<!doctype html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>
    body { margin: 0; }
    .desktop-sidebar { display: none; }
    .mobile-tabbar { display: flex; position: fixed; bottom: 0; left: 0; right: 0; height: 48px; }
    @media (min-width: 1024px) {
      .desktop-sidebar { display: flex; }
      .mobile-tabbar { display: none; }
    }
  </style>
</head>
<body>
  <nav aria-label="Main" class="desktop-sidebar"><a href="/">Home</a></nav>
  <main id="main"><h1>Responsive AppShell</h1></main>
  <nav aria-label="Main" class="mobile-tabbar">
    <a href="/">Home</a>
    <button type="button" id="more-btn" aria-label="More: your profile, reports and settings">More</button>
  </nav>
  <div id="sheet-root"></div>
  <script>
    document.getElementById("more-btn").addEventListener("click", () => {
      setTimeout(() => {
        const root = document.getElementById("sheet-root");
        root.innerHTML = '<div role="dialog"><button type="button" id="sheet-logout">Log out</button></div>';
        document.getElementById("sheet-logout").addEventListener("click", () => {
          localStorage.removeItem("nmcrm.auth");
          window.location.href = "/login?redirect=%2F";
        });
      }, 40);
    });
  </script>
</body></html>""",
        "/sensitive-edge": """<!doctype html>
<html><body>
  <div id="split-spans"><p><span>Maria</span> <span>Reyes</span></p></div>
  <div id="mark-split"><p><mark>Mar</mark>ia Reyes</p></div>
  <div id="adj-text"></div>
  <div id="sep-blocks"><div>Maria</div><div>Reyes</div></div>
  <div id="svg-valid-wrap">
    <svg width="240" height="40">
      <text x="10" y="25">Owner: <tspan data-sensitive="name">Maria Reyes</tspan></text>
    </svg>
  </div>
  <div id="svg-leak-wrap">
    <svg width="240" height="40">
      <text x="10" y="25"><tspan>Anita</tspan> <tspan>Patel</tspan></text>
    </svg>
  </div>
  <div id="zero-marker-wrap">
    <span id="z-marker" data-sensitive="name" style="display:inline-block;width:0;height:0;overflow:hidden"></span>
  </div>
  <div id="zero-text-wrap">
    <div id="z-text" style="width:0;height:0;overflow:hidden">Maria Reyes</div>
  </div>
  <div id="vis-override-wrap" style="visibility:hidden">
    <span id="vis-override" style="visibility:visible">Maria Reyes</span>
  </div>
  <div id="disp-contents-wrap">
    <span id="disp-contents" data-sensitive="email" style="display:contents">maria@example.com</span>
  </div>
  <div id="ta-wrap">
    <textarea id="cleared-ta">Maria Reyes</textarea>
  </div>
  <input id="raw-email" type="email" value="maria@example.com" />
  <div data-sensitive="">
    <section id="empty-ancestor-root"><p>Maria Reyes</p></section>
  </div>
  <div id="btn-inputs-wrap">
    <input id="btn-pii" type="button" value="Email Maria Reyes" />
    <input id="sub-pii" type="submit" value="maria@example.com" />
  </div>
  <script>
    const adj = document.getElementById("adj-text");
    adj.appendChild(document.createTextNode("Maria"));
    adj.appendChild(document.createTextNode(" "));
    adj.appendChild(document.createTextNode("Reyes"));
  </script>
</body></html>""",
        "/sensitive-iter2": """<!doctype html>
<html><body>
  <div id="svg-covered-mid-tspan">
    <svg width="240" height="40">
      <text x="10" y="25"><tspan>Mar</tspan><tspan data-sensitive="name">hidden</tspan><tspan>ia</tspan></text>
    </svg>
  </div>
  <div id="svg-covered-mid-text">
    <svg width="240" height="40">
      <text x="10" y="25">Mar<tspan data-sensitive="name">SECRET</tspan>ia</text>
    </svg>
  </div>
  <div id="svg-hidden-mid-tspan">
    <svg width="240" height="40">
      <text x="10" y="25"><tspan>Mar</tspan><tspan style="visibility:hidden">hidden</tspan><tspan>ia</tspan></text>
    </svg>
  </div>
  <div id="svg-contiguous-leak">
    <svg width="240" height="40">
      <text x="10" y="25"><tspan>Mar</tspan><tspan>ia</tspan></text>
    </svg>
  </div>
  <div id="dc-hidden-child">
    <span data-sensitive="name" style="display:contents"><span style="visibility:hidden">Maria</span></span>
  </div>
  <div id="dc-visible-text">
    <span data-sensitive="name" style="display:contents">Maria Reyes</span>
  </div>
  <div id="dc-visible-child">
    <span data-sensitive="name" style="display:contents"><span>Maria</span></span>
  </div>
  <div id="zero-unclipped-text">
    <div style="width:0;height:0">Maria Reyes</div>
  </div>
  <div id="zero-clipped-text">
    <div style="width:0;height:0;overflow:hidden">Maria Reyes</div>
  </div>
  <div id="zero-clipped-marker">
    <span data-sensitive="name" style="display:inline-block;width:0;height:0;overflow:hidden"></span>
  </div>
</body></html>""",
        "/overflow-fixed-iter2": """<!doctype html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>body{margin:0;}</style>
</head>
<body>
  <main id="main">Fixed overlay edge cases</main>
  <div id="sticky-top" style="position:fixed;top:0;left:0;right:0;height:44px;background:#eee;">Header</div>
  <div id="sticky-bot" style="position:fixed;bottom:0;right:0;width:375px;height:44px;background:#eee;">Bottom</div>
  <div id="off-left" style="position:fixed;top:0;left:-280px;width:280px;height:400px;background:#ddd;">OffLeft</div>
  <div id="off-right" style="position:fixed;top:0;left:375px;width:280px;height:400px;background:#ddd;">OffRight</div>
  <div id="pie-left" style="display:none;position:fixed;top:20px;left:-50px;width:100px;height:40px;background:orange;">LeftClip</div>
  <div id="bar-vis" style="display:none;position:fixed;top:60px;left:0;width:375px;height:50px;overflow:visible;">
    <div id="wide-child" style="width:500px;height:40px;background:purple;">WideChild</div>
  </div>
  <div id="bar-left-child" style="display:none;position:fixed;top:115px;left:0;width:375px;height:50px;overflow:visible;">
    <div id="left-child" style="margin-left:-40px;width:100px;height:40px;background:teal;">LeftChild</div>
  </div>
  <div id="bar-mid-clip" style="position:fixed;top:170px;left:0;width:375px;height:50px;overflow:visible;">
    <div id="mid-scroller" style="width:100%;overflow-x:auto;">
      <div id="scrolled-child" style="width:600px;height:40px;">ScrollableTabs</div>
    </div>
  </div>
  <div id="bar-self-clip" style="position:fixed;top:230px;left:0;width:375px;height:50px;overflow-x:hidden;">
    <div id="self-clipped-child" style="width:600px;height:40px;">ClippedInsideFixed</div>
  </div>
</body></html>""",
        "/mobile-logout-exact": """<!doctype html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>body{margin:0;}</style>
</head>
<body>
  <nav aria-label="Main"><a href="/">Home</a></nav>
  <main id="main"><h1>Mobile Exact Logout</h1></main>
  <button type="button" id="more-btn" aria-label="More: your profile, settings, and log out">More</button>
  <div id="sheet-root"></div>
  <script>
    window.__moreClicks = 0;
    document.getElementById("more-btn").addEventListener("click", () => {
      window.__moreClicks += 1;
      setTimeout(() => {
        const root = document.getElementById("sheet-root");
        root.innerHTML = '<div role="dialog"><button type="button" id="sheet-logout">Log out</button></div>';
        document.getElementById("sheet-logout").addEventListener("click", () => {
          window.location.href = "/login?from=sheet";
        });
      }, 150);
    });
  </script>
</body></html>""",
        "/desktop-delayed-theme": """<!doctype html>
<html><body>
  <header>
    <nav aria-label="Main"><a href="/desktop-delayed-theme">People</a></nav>
    <button type="button" id="acct-btn" aria-label="Account menu">Account</button>
    <div id="menu-portal"></div>
  </header>
  <main id="main"><h1>People</h1></main>
  <script>
    document.getElementById("acct-btn").addEventListener("click", () => {
      setTimeout(() => {
        const portal = document.getElementById("menu-portal");
        portal.innerHTML = '<div role="menu">'
          + '<button type="button" role="menuitemradio" id="opt-light">Light</button>'
          + '<button type="button" role="menuitemradio" id="opt-dark">Dark</button>'
          + '<button type="button" role="menuitemradio" id="opt-auto">Auto</button>'
          + '</div>';
        document.getElementById("opt-dark").addEventListener("click", () => {
          document.documentElement.classList.add("dark");
          portal.innerHTML = "";
        });
      }, 150);
    });
  </script>
</body></html>""",
        "/mobile-delayed-theme": """<!doctype html>
<html><head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
</head>
<body>
  <nav aria-label="Main"><a href="/mobile-delayed-theme">People</a></nav>
  <main id="main"><h1>People Mobile</h1></main>
  <button type="button" id="more-btn" aria-label="More: your profile, settings, and log out">More</button>
  <div id="sheet-portal"></div>
  <script>
    document.getElementById("more-btn").addEventListener("click", () => {
      setTimeout(() => {
        const portal = document.getElementById("sheet-portal");
        portal.innerHTML = '<div role="dialog">'
          + '<div role="group" aria-label="Theme">'
          + '<button type="button" id="m-light">Light</button>'
          + '<button type="button" id="m-dark">Dark</button>'
          + '<button type="button" id="m-auto">Auto</button>'
          + '</div></div>';
        document.getElementById("m-dark").addEventListener("click", () => {
          document.documentElement.classList.add("dark");
        });
      }, 150);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.getElementById("sheet-portal").innerHTML = "";
      }
    });
  </script>
</body></html>""",
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if parsed.path == "/boom-500":
                body = b"upstream error"
                self.send_response(500)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            html = pages.get(parsed.path)
            if html is None:
                self.send_response(404)
                self.end_headers()
                return
            payload = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server, base_url = _start_server(Handler)
    try:
        yield base_url
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def spa_auth_server() -> Any:
    """Loopback SPA server exercising real app_session caching, async redirect fallback, and local mode."""
    state: dict[str, Any] = {"login_submits": 0, "demo_clicks": 0}

    class Handler(BaseHTTPRequestHandler):
        def _send_html(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_json(self, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if parsed.path == "/stats":
                self._send_json(dict(state))
                return
            if parsed.path == "/reset-stats":
                state["login_submits"] = 0
                state["demo_clicks"] = 0
                self._send_json(dict(state))
                return
            if parsed.path == "/":
                # Async SPA mount: checks token after 120ms and either renders shell or redirects to /login?redirect=%2F
                self._send_html("""<!doctype html>
<html><body>
  <div id="root"></div>
  <script>
    setTimeout(() => {
      const tok = localStorage.getItem("nmcrm.session");
      if (!tok || !tok.startsWith("valid:")) {
        window.location.href = "/login?redirect=%2F";
        return;
      }
      document.getElementById("root").innerHTML = `
        <nav aria-label="Main"><a href="/">Home</a></nav>
        <main id="main"><h1 id="who">${tok}</h1></main>
      `;
    }, 120);
  </script>
</body></html>""")
                return
            if parsed.path == "/login":
                self._send_html("""<!doctype html>
<html><body>
  <h2>Sign in</h2>
  <form id="login-form">
    <label for="email">Email</label>
    <input id="email" type="email" />
    <div id="pw-wrap" style="display:none;">
      <label for="pw">Password</label>
      <input id="pw" type="password" />
    </div>
    <button type="button" id="toggle-pw">Use a password instead</button>
    <button type="submit">Sign in</button>
  </form>
  <ul aria-label="Demo users">
    <li><button type="button" class="demo-btn" data-email="maria@demo.test">Maria Reyes</button></li>
    <li><button type="button" class="demo-btn" data-email="anita@demo.test">Anita Patel</button></li>
  </ul>
  <script>
    document.getElementById("toggle-pw").addEventListener("click", () => {
      document.getElementById("pw-wrap").style.display = "block";
    });
    document.getElementById("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const email = document.getElementById("email").value;
      await fetch("/api/login", { method: "POST" });
      localStorage.setItem("nmcrm.session", "valid:" + email);
      window.location.href = "/";
    });
    for (const btn of document.querySelectorAll(".demo-btn")) {
      btn.addEventListener("click", async () => {
        await fetch("/api/demo", { method: "POST" });
        localStorage.setItem("nmcrm.session", "valid:" + btn.dataset.email);
        window.location.href = "/";
      });
    }
  </script>
</body></html>""")
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/api/login":
                state["login_submits"] += 1
                self._send_json({"ok": True})
                return
            if parsed.path == "/api/demo":
                state["demo_clicks"] += 1
                self._send_json({"ok": True})
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server, base_url = _start_server(Handler)
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def mock_supabase_server() -> Any:
    """Loopback mock GoTrue + PostgREST + RPC server for supabase_opaque.py self-checks."""
    state: dict[str, Any] = {
        "password_grant_calls": 0,
        "refresh_grant_calls": 0,
        "requests": [],
        "revoked_ids": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: Any) -> None:
            raw = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _read_json(self) -> Any:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _record(self, method: str, body: Any = None) -> None:
            state["requests"].append(
                {
                    "method": method,
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "apikey": self.headers.get("apikey"),
                    "prefer": self.headers.get("Prefer"),
                    "body": body,
                }
            )

        def do_GET(self) -> None:
            self._record("GET")
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/auth/v1/health":
                self._send_json(200, {"version": "v2.test", "name": "GoTrue"})
                return
            if parsed.path == "/rest/v1/agent_connections":
                select_val = (qs.get("select") or [""])[0]
                if select_val == "*":
                    self._send_json(403, {"code": "42501", "message": "permission denied for table agent_connections"})
                    return
                self._send_json(
                    200,
                    [
                        {
                            "id": "conn-1",
                            "person_id": "4",
                            "access": "write",
                            "downline_write_until": None,
                        }
                    ],
                )
                return
            if parsed.path == "/rest/v1/agent_audit":
                self._send_json(200, [{"id": "aud-1", "tool": "whoami", "result": "ok"}])
                return
            if parsed.path == "/rest/v1/people":
                if qs.get("id") == ["eq.forbidden"]:
                    self._send_json(403, {"code": "42501", "message": "row-level security violation"})
                    return
                self._send_json(200, [{"id": "le-1-1", "name": "Dana Lee"}])
                return
            if parsed.path == "/rest/v1/list_entries":
                self._send_json(404, {"code": "PGRST205", "message": "Could not find the table 'public.list_entries'"})
                return
            self._send_json(404, {"code": "PGRST205", "message": "not found"})

        def do_POST(self) -> None:
            body = self._read_json()
            self._record("POST", body)
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/auth/v1/token":
                grant = (qs.get("grant_type") or [""])[0]
                if grant == "password":
                    state["password_grant_calls"] += 1
                    email = body.get("email", "")
                    password = body.get("password", "")
                    if password != DEMO_PASSWORD:
                        self._send_json(400, {"error": "invalid_grant", "error_description": "Invalid login credentials"})
                        return
                    self._send_json(
                        200,
                        {
                            "access_token": f"mock-jwt-{email}",
                            "refresh_token": f"mock-rt-{email}",
                            "expires_in": 3600,
                            "expires_at": int(time.time()) + 3600,
                            "user": {"id": "00000000-0000-4000-8000-000000000004", "email": email},
                        },
                    )
                    return
                if grant == "refresh_token":
                    state["refresh_grant_calls"] += 1
                    self._send_json(
                        200,
                        {
                            "access_token": "mock-jwt-refreshed",
                            "refresh_token": "mock-rt-refreshed",
                            "expires_in": 3600,
                            "expires_at": int(time.time()) + 3600,
                            "user": {"id": "00000000-0000-4000-8000-000000000004"},
                        },
                    )
                    return
            if parsed.path == "/rest/v1/upline_privacy":
                self._send_json(201, [body])
                return
            if parsed.path == "/rest/v1/people":
                self._send_json(201, [body])
                return
            if parsed.path == "/rest/v1/rpc/get_session":
                self._send_json(200, [{"person_id": "4", "workspace_id": "w1", "app_role": "apprentice"}])
                return
            if parsed.path == "/rest/v1/rpc/is_app_admin":
                auth = self.headers.get("Authorization") or ""
                self._send_json(200, "admin@demo.test" in auth)
                return
            if parsed.path == "/rest/v1/rpc/create_agent_pairing":
                self._send_json(
                    200,
                    {"code": "ABCD-EFGH-JKLM-NPQR", "access": body.get("p_access", "write"), "expires_at": "2026-12-06T01:00:00Z"},
                )
                return
            if parsed.path == "/rest/v1/rpc/set_agent_connection_access":
                if body.get("p_access") not in ("read", "write", "delete"):
                    self._send_json(400, {"code": "22023", "message": "invalid access level"})
                    return
                self._send_json(200, {"id": body["p_id"], "access": body["p_access"]})
                return
            if parsed.path == "/rest/v1/rpc/set_agent_connection_downline_grant":
                mins = body.get("p_minutes")
                if mins is not None and (mins < 0 or mins > 240):
                    self._send_json(400, {"code": "22023", "message": "downline grant exceeds 240 minutes max"})
                    return
                until = None if not mins else "2026-12-06T04:00:00Z"
                self._send_json(200, {"id": body["p_id"], "downline_write_until": until})
                return
            if parsed.path == "/rest/v1/rpc/revoke_agent_connection":
                if body.get("p_id") == "missing-id":
                    self._send_json(404, {"code": "PT404", "message": "connection not found"})
                    return
                state["revoked_ids"].append(body.get("p_id"))
                self._send_json(200, {"revoked_at": "2026-12-06T00:30:00Z"})
                return
            if parsed.path == "/rest/v1/rpc/move_pipeline_card":
                self._send_json(200, {"move": {"to_column": body["p_to"]}, "card": body})
                return
            if parsed.path == "/rest/v1/rpc/move_customer_card":
                self._send_json(200, {"move": {"to_column": body["p_to"]}, "card": body})
                return
            if parsed.path == "/rest/v1/rpc/downline_monthly_sales_totals":
                self._send_json(200, [{"person_id": "4", "month": "2026-12", "total_pv": 140, "total_amount": 420, "sale_count": 3}])
                return
            if parsed.path in ("/rest/v1/rpc/customer_person_counts", "/rest/v1/rpc/pipeline_person_counts"):
                self._send_json(200, [{"owner_id": "1", "contact": 5, "first_meeting": 3}])
                return
            if parsed.path == "/rest/v1/rpc/unauthorized_test":
                self._send_json(401, {"code": "28000", "message": "JWT expired"})
                return
            if parsed.path == "/rest/v1/rpc/unprocessable_test":
                self._send_json(422, {"code": "22023", "message": "Cannot archive team member"})
                return
            self._send_json(404, {"code": "PT404", "message": f"unknown path {parsed.path}"})

        def do_PATCH(self) -> None:
            body = self._read_json()
            self._record("PATCH", body)
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/rest/v1/people":
                self._send_json(200, [body])
                return
            self._send_json(404, {"code": "PT404", "message": "not found"})

        def do_DELETE(self) -> None:
            self._record("DELETE")
            self._send_json(200, [])

        def log_message(self, format: str, *args: Any) -> None:
            return

    server, base_url = _start_server(Handler)
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def mock_agent_server() -> Any:
    """Loopback mock Agent Connector implementing HTTP tools, MCP 2.0, and OAuth 2.1."""
    valid_key = "crmak_" + ("A" * 43)
    readonly_key = "crmak_" + ("R" * 43)
    mode_flag = {"unconfigured": False}
    revoked_tokens: list[str] = []

    mcp_tools = [
        {
            "name": "whoami",
            "description": "Return current identity",
            "inputSchema": {"type": "object", "properties": {}, "required": []},
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        },
        {
            "name": "add_prospect",
            "description": "Add a contact",
            "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
            "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        },
        {
            "name": "archive_contact",
            "description": "Reversibly archive a contact",
            "inputSchema": {"type": "object", "properties": {"person_id": {"type": "string"}}, "required": ["person_id"]},
            "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False},
        },
        {
            "name": "delete_card_task",
            "description": "Delete a card task",
            "inputSchema": {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
            "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False},
        },
    ]

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: Any = None, extra_headers: dict[str, str] | None = None) -> None:
            raw = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if body is not None:
                self.send_header("Content-Type", "application/json")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _check_guards(self) -> bool:
            if self.headers.get("Origin"):
                self._send(403, {"error": "origin_not_allowed", "message": "Origin header refused"})
                return False
            if mode_flag["unconfigured"]:
                self._send(503, {"error": "not_configured", "message": "AGENT_DB_URL missing"})
                return False
            return True

        def _check_bearer(self) -> str | None:
            auth = self.headers.get("Authorization") or ""
            if auth == f"Bearer {valid_key}":
                return valid_key
            if auth == f"Bearer {readonly_key}":
                return readonly_key
            self._send(
                401,
                {"error": "invalid_key", "message": "Unknown, malformed or revoked connection key."},
                {"WWW-Authenticate": 'Bearer realm="agent"'},
            )
            return None

        def do_GET(self) -> None:
            if not self._check_guards():
                return
            if self.path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
                self._send(
                    200,
                    {
                        "resource": f"http://127.0.0.1:{self.server.server_port}/mcp",
                        "authorization_servers": [f"http://127.0.0.1:{self.server.server_port}"],
                        "bearer_methods_supported": ["header"],
                        "scopes_supported": ["crm:read", "crm:write", "crm:delete"],
                    },
                )
                return
            if self.path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
                base = f"http://127.0.0.1:{self.server.server_port}"
                self._send(
                    200,
                    {
                        "issuer": base,
                        "authorization_endpoint": "http://127.0.0.1:5173/oauth/authorize",
                        "token_endpoint": f"{base}/oauth/token",
                        "registration_endpoint": f"{base}/oauth/register",
                        "revocation_endpoint": f"{base}/oauth/revoke",
                        "response_types_supported": ["code"],
                        "grant_types_supported": ["authorization_code", "refresh_token"],
                        "token_endpoint_auth_methods_supported": ["none"],
                        "code_challenge_methods_supported": ["S256"],
                        "scopes_supported": ["crm:read", "crm:write", "crm:delete"],
                    },
                )
                return
            if self.path == "/tools":
                key = self._check_bearer()
                if not key:
                    return
                self._send(
                    200,
                    {
                        "connection": {"label": "Mock Agent", "access": "read" if key == readonly_key else "delete"},
                        "tools": [{"name": t["name"], "description": t["description"]} for t in mcp_tools],
                    },
                )
                return
            self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if not self._check_guards():
                return
            length = int(self.headers.get("Content-Length") or "0")
            raw_bytes = self.rfile.read(length) if length > 0 else b""
            raw_str = raw_bytes.decode("utf-8", errors="replace")

            if self.path == "/pair":
                try:
                    data = json.loads(raw_str or "{}")
                except json.JSONDecodeError:
                    self._send(400, {"error": "bad_request"})
                    return
                if not data.get("code") or not data.get("label"):
                    self._send(400, {"error": "bad_request"})
                    return
                if data["code"] == "BAD-CODE":
                    self._send(403, {"error": "invalid_code"})
                    return
                self._send(
                    201,
                    {
                        "connection_key": valid_key,
                        "connection": {
                            "id": "conn-e2e-1",
                            "label": data["label"],
                            "access": "delete",
                            "connected_as_person": "Jamal Brown",
                            "team": WORKSPACE_NAME,
                        },
                    },
                )
                return

            if self.path == "/oauth/register":
                data = json.loads(raw_str or "{}")
                self._send(
                    201,
                    {
                        "client_id": "crmoc_" + ("c" * 24),
                        "client_name": data.get("client_name", "Client"),
                        "redirect_uris": data.get("redirect_uris", []),
                        "token_endpoint_auth_method": "none",
                    },
                )
                return

            if self.path == "/oauth/token":
                ctype = (self.headers.get("Content-Type") or "").lower()
                if "application/x-www-form-urlencoded" in ctype:
                    parsed = {k: v[0] for k, v in urllib.parse.parse_qs(raw_str).items()}
                else:
                    parsed = json.loads(raw_str or "{}")
                grant = parsed.get("grant_type")
                if grant == "authorization_code":
                    self._send(
                        200,
                        {
                            "access_token": valid_key,
                            "token_type": "Bearer",
                            "expires_in": 86400,
                            "refresh_token": "crmrt_" + ("X" * 43),
                            "scope": "crm:delete",
                        },
                    )
                    return
                if grant == "refresh_token":
                    self._send(
                        200,
                        {
                            "access_token": valid_key,
                            "token_type": "Bearer",
                            "expires_in": 86400,
                            "refresh_token": "crmrt_" + ("Y" * 43),
                            "scope": "crm:delete",
                        },
                    )
                    return
                self._send(400, {"error": "unsupported_grant_type"})
                return

            if self.path == "/oauth/revoke":
                ctype = (self.headers.get("Content-Type") or "").lower()
                if "application/x-www-form-urlencoded" in ctype:
                    parsed = {k: v[0] for k, v in urllib.parse.parse_qs(raw_str).items()}
                else:
                    parsed = json.loads(raw_str or "{}")
                revoked_tokens.append(parsed.get("token", ""))
                self._send(200, None)
                return

            if self.path.startswith("/tools/"):
                key = self._check_bearer()
                if not key:
                    return
                tool_name = urllib.parse.unquote(self.path.removeprefix("/tools/"))
                data = json.loads(raw_str or "{}")
                if tool_name == "unknown_tool":
                    self._send(404, {"ok": False, "error": "Unknown tool 'unknown_tool'"})
                    return
                if tool_name == "bad_args":
                    self._send(400, {"ok": False, "error": "Invalid arguments: name required"})
                    return
                if tool_name == "archive_contact" and key == readonly_key:
                    self._send(403, {"ok": False, "error": "Delete permission required"})
                    return
                if tool_name == "archive_contact" and data.get("person_id") == "1":
                    self._send(422, {"ok": False, "error": "Cannot archive registered team member"})
                    return
                self._send(200, {"ok": True, "result": {"tool": tool_name, "args": data, "team": WORKSPACE_NAME}})
                return

            if self.path == "/mcp":
                key = self._check_bearer()
                if not key:
                    return
                try:
                    msg = json.loads(raw_str)
                except json.JSONDecodeError:
                    self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                    return
                # Notification (no id) -> 202 empty body
                if isinstance(msg, dict) and "id" not in msg:
                    self._send(202, None)
                    return
                req_id = msg.get("id")
                method = msg.get("method")
                params = msg.get("params") or {}
                if method == "initialize":
                    self._send(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "protocolVersion": "2025-11-25",
                                "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": {"name": WORKSPACE_NAME, "version": "1.0.0"},
                            },
                        },
                    )
                    return
                if method == "ping":
                    self._send(200, {"jsonrpc": "2.0", "id": req_id, "result": {}})
                    return
                if method == "tools/list":
                    self._send(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": mcp_tools}})
                    return
                if method == "tools/call":
                    tool_name = params.get("name")
                    tool_args = params.get("arguments") or {}
                    if tool_name == "whoami":
                        payload = json.dumps({"person_id": "4", "name": "Jamal Brown", "team": WORKSPACE_NAME})
                        self._send(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {"content": [{"type": "text", "text": payload}], "isError": False},
                            },
                        )
                        return
                    if tool_name == "archive_contact" and tool_args.get("person_id") == "1":
                        self._send(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {
                                    "content": [{"type": "text", "text": "Cannot archive registered team member"}],
                                    "isError": True,
                                },
                            },
                        )
                        return
                    if tool_name == "leaky_demo_tool":
                        payload = json.dumps({"person_id": "4", "ibo_number": "IBO-1004"})
                        self._send(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {"content": [{"type": "text", "text": payload}], "isError": False},
                            },
                        )
                        return
                    self._send(
                        200,
                        {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"}},
                    )
                    return
                self._send(200, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Method not found"}})
                return

            self._send(404, {"error": "not_found"})

        def log_message(self, format: str, *args: Any) -> None:
            return

    server, base_url = _start_server(Handler)
    try:
        yield {
            "base_url": base_url,
            "valid_key": valid_key,
            "readonly_key": readonly_key,
            "mode_flag": mode_flag,
            "revoked_tokens": revoked_tokens,
        }
    finally:
        server.shutdown()
        server.server_close()


# ======================================================================
# 1. Headless Chrome + Playwright browser/viewport/error/overflow/theme
# ======================================================================


def test_desktop_and_mobile_viewports_and_clean_console(
    desktop_page: Any,
    mobile_page: Any,
    harness_html_server: str,
) -> None:
    desktop_page.goto(f"{harness_html_server}/clean")
    desktop_dims = desktop_page.evaluate("() => ({ w: window.innerWidth, h: window.innerHeight })")
    assert desktop_dims == {"w": DESKTOP_VIEWPORT["width"], "h": DESKTOP_VIEWPORT["height"]}
    assert_no_console_errors(desktop_page)
    assert_no_console_errors(get_console_collector(desktop_page))
    assert_no_horizontal_overflow(desktop_page)

    mobile_page.goto(f"{harness_html_server}/clean")
    mobile_dims = mobile_page.evaluate("() => ({ w: window.innerWidth, h: window.innerHeight })")
    assert mobile_dims == {"w": MOBILE_VIEWPORT["width"], "h": MOBILE_VIEWPORT["height"]}
    assert_no_console_errors(mobile_page)
    assert_no_horizontal_overflow(mobile_page)


def test_console_error_and_uncaught_pageerror_capture(
    desktop_page: Any,
    harness_html_server: str,
) -> None:
    desktop_page.goto(f"{harness_html_server}/console-error")
    with pytest.raises(AssertionError, match="deliberate-e2e-console-err"):
        assert_no_console_errors(desktop_page)
    # Allowlist regex permits expected console error cleanly
    assert_no_console_errors(desktop_page, allow_patterns=[r"deliberate-e2e-console-err"])

    get_console_collector(desktop_page).clear()
    desktop_page.goto(f"{harness_html_server}/page-error")
    desktop_page.wait_for_timeout(120)
    with pytest.raises(AssertionError, match="deliberate-e2e-pageerror"):
        assert_no_console_errors(desktop_page)


def test_horizontal_overflow_checker_and_boundary(
    mobile_page: Any,
    harness_html_server: str,
) -> None:
    mobile_page.goto(f"{harness_html_server}/overflow-wide")
    with pytest.raises(AssertionError, match=r"(?s)Horizontal overflow detected.*div#offender"):
        assert_no_horizontal_overflow(mobile_page)

    # Off-by-1px passes tolerance_px=1; off-by-2px fails!
    mobile_page.goto(f"{harness_html_server}/overflow-boundary")
    mobile_page.evaluate("() => { document.getElementById('edge-box').style.width = '376px'; }")
    assert_no_horizontal_overflow(mobile_page, tolerance_px=1)

    mobile_page.evaluate("() => { document.getElementById('edge-box').style.width = '377px'; }")
    with pytest.raises(AssertionError, match=r"\+2px"):
        assert_no_horizontal_overflow(mobile_page, tolerance_px=1)


def test_sensitive_dom_redaction_all_kinds_and_leak_detection(
    desktop_page: Any,
    harness_html_server: str,
) -> None:
    # All 8 valid kinds + Sonner toast implicit redaction pass cleanly
    desktop_page.goto(f"{harness_html_server}/sensitive-clean")
    result = assert_sensitive_redaction(
        desktop_page,
        sorted(SENSITIVE_KINDS),
        forbidden_raw_values=[
            "Anita Patel",
            "512-555-0102",
            "anita@example.com",
            "Austin, TX",
            "IBO-1002",
            "community coffee meetup",
            "Looking forward to Thursday!",
        ],
    )
    assert all(result.counts_by_kind[k] >= 1 for k in SENSITIVE_KINDS)
    assert result.invalid_kinds == []
    assert result.unmarked_leaks == []

    # Invalid expected kind fails fast with ValueError
    with pytest.raises(ValueError, match="Unknown expected sensitive kind"):
        assert_sensitive_redaction(desktop_page, ["not-a-kind"])

    # Invalid attribute value in DOM fails assertion
    desktop_page.goto(f"{harness_html_server}/sensitive-invalid-kind")
    with pytest.raises(AssertionError, match="Invalid data-sensitive attribute"):
        assert_sensitive_redaction(desktop_page, [])

    # Missing expected kind fails assertion
    desktop_page.goto(f"{harness_html_server}/sensitive-leaks")
    with pytest.raises(AssertionError, match="Missing visible \\[data-sensitive\\] marker.*photo"):
        assert_sensitive_redaction(desktop_page, ["photo"])

    # Unmarked text, input.value, select, and SVG leaks are all caught!
    audit = audit_sensitive_dom(
        desktop_page,
        forbidden_raw_values=["512-555-0102", "anita@example.com", "Austin, TX", "IBO-1002"],
    )
    sources = {item["source"] for item in audit.leak_details}
    assert {"text", "input.value", "select", "svg"}.issubset(sources)
    with pytest.raises(AssertionError, match="Unmarked raw PII"):
        assert_sensitive_redaction(
            desktop_page,
            ["name"],
            forbidden_raw_values=["512-555-0102", "anita@example.com", "Austin, TX", "IBO-1002"],
        )


def test_theme_dark_glass_and_reduced_motion_toggles(
    desktop_page: Any,
    harness_html_server: str,
) -> None:
    desktop_page.goto(f"{harness_html_server}/clean")

    # Seed a stale saved theme in localStorage to confirm set_theme_mode overrides it cleanly
    desktop_page.evaluate("() => { localStorage.setItem('nmcrm.theme', 'light'); }")

    set_theme_mode(desktop_page, "dark", glass=True, reduced_motion=True)
    snap = desktop_page.evaluate(
        """() => ({
            dark: document.documentElement.classList.contains('dark'),
            scheme: document.documentElement.style.colorScheme,
            glass: document.documentElement.dataset.glass,
            surfaceFill: getComputedStyle(document.documentElement).getPropertyValue('--surface-fill').trim(),
            reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
            savedTheme: localStorage.getItem('nmcrm.theme'),
        })"""
    )
    assert snap["dark"] is True
    assert snap["scheme"] == "dark"
    assert snap["glass"] == "on"
    assert "rgba(" in snap["surfaceFill"]
    assert snap["reducedMotion"] is True
    assert snap["savedTheme"] is None

    set_theme_mode(desktop_page, "light", glass=False)
    set_reduced_motion(desktop_page, False)
    snap2 = desktop_page.evaluate(
        """() => ({
            dark: document.documentElement.classList.contains('dark'),
            scheme: document.documentElement.style.colorScheme,
            glass: document.documentElement.dataset.glass,
            surfaceFill: getComputedStyle(document.documentElement).getPropertyValue('--surface-fill').trim(),
            reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
        })"""
    )
    assert snap2["dark"] is False
    assert snap2["scheme"] == "light"
    assert snap2["glass"] == "off"
    assert snap2["surfaceFill"] == "rgb(255, 255, 255)"
    assert snap2["reducedMotion"] is False


def test_simultaneous_multi_context_isolation_and_app_driver(
    browser_instance: Any,
    harness_html_server: str,
) -> None:
    ctx1, page1, col1 = new_context_and_page(browser_instance, viewport="desktop")
    ctx2, page2, col2 = new_context_and_page(browser_instance, viewport="desktop")
    try:
        page1.goto(f"{harness_html_server}/clean")
        page2.goto(f"{harness_html_server}/clean")
        page1.evaluate("() => localStorage.setItem('demo.who', 'upline')")
        page2.evaluate("() => localStorage.setItem('demo.who', 'downline')")
        assert page1.evaluate("() => localStorage.getItem('demo.who')") == "upline"
        assert page2.evaluate("() => localStorage.getItem('demo.who')") == "downline"

        cfg = load_config(mode="supabase", base_url=harness_html_server)
        driver = AppDriver(page=page1, context=ctx1, collector=col1, config=cfg)
        cleanup_order: list[str] = []
        driver.add_cleanup(lambda: cleanup_order.append("first"))
        driver.add_cleanup(lambda: cleanup_order.append("second"))

        persona = driver.login_as("apprentice", via_ui=True)
        assert persona.email == "jamal@demo.test"
        assert "Welcome back" in driver.wait_for_toast("Welcome back")
        driver.assert_healthy()
        driver.open_pipeline(board="customer", person="4")
        assert "board=customer" in page1.url and "person=4" in page1.url
        driver.logout()
        assert "/login" in page1.url

        driver.run_cleanups()
        assert cleanup_order == ["second", "first"]
        assert_no_console_errors(col2)
    finally:
        ctx1.close()
        ctx2.close()


# ======================================================================
# 2. AgentClient HTTP / MCP JSON-RPC 2.0 / OAuth 2.1 / A1..A5 checks
# ======================================================================


def test_agent_client_mcp_http_oauth_and_security(
    mock_agent_server: dict[str, Any],
    mock_supabase_server: tuple[str, dict[str, Any]],
) -> None:
    agent_url = mock_agent_server["base_url"]
    supa_url, supa_state = mock_supabase_server
    cfg = load_config(mode="supabase", supabase_url=supa_url, agent_url=agent_url)
    agent = AgentClient(cfg)
    supa = SupabaseOpaqueClient(cfg)

    # Probe: live + oauth_enabled
    live_probe = agent.probe()
    assert live_probe["reachable"] is True
    assert live_probe["configured"] is True
    assert live_probe["oauth_enabled"] is True

    # Probe: 503 unconfigured
    mock_agent_server["mode_flag"]["unconfigured"] = True
    try:
        unconf_probe = agent.probe()
        assert unconf_probe["reachable"] is True
        assert unconf_probe["configured"] is False
        assert unconf_probe["status"] == 503
    finally:
        mock_agent_server["mode_flag"]["unconfigured"] = False

    # Probe: unreachable port
    dead_agent = AgentClient(load_config(agent_url=f"http://127.0.0.1:{_unused_port()}"))
    dead_probe = dead_agent.probe()
    assert dead_probe["reachable"] is False

    # Origin header rejected globally with 403
    origin_resp = agent.list_tools_http(
        mock_agent_server["valid_key"],
        extra_headers={"Origin": "https://evil.example.com"},
    )
    assert origin_resp.status == 403
    assert origin_resp.body["error"] == "origin_not_allowed"

    # Pairing with A1 access="delete" + automatic tracking & teardown revocation
    session = supa.as_persona("apprentice")
    handle = agent.pair_for_persona(session, access="delete", label="Selfcheck Delete Agent")
    assert handle.connection_id == "conn-e2e-1"
    assert handle.access == "delete"
    assert agent.pair("BAD-CODE", "Label").status == 403
    assert agent.pair("", "").status == 400

    # Plain HTTP /tools/<name> status codes: 200, 400, 401, 403, 404, 422
    assert agent.list_tools_http(handle.connection_key).status == 200
    assert agent.call_tool_http(handle.connection_key, "whoami").status == 200
    assert agent.call_tool_http(handle.connection_key, "bad_args").status == 400
    assert agent.call_tool_http("bad-key", "whoami").status == 401
    assert agent.call_tool_http(mock_agent_server["readonly_key"], "archive_contact", {"person_id": "le-1-1"}).status == 403
    assert agent.call_tool_http(handle.connection_key, "unknown_tool").status == 404
    assert agent.call_tool_http(handle.connection_key, "archive_contact", {"person_id": "1"}).status == 422

    # MCP JSON-RPC 2.0: initialize, ping, notification 202, parse error -32700, tools/list, tools/call
    init_res = agent.mcp_initialize(handle.connection_key)
    assert init_res.http_status == 200
    assert init_res.result["serverInfo"]["name"] == WORKSPACE_NAME

    ping_res = agent.mcp_ping(handle.connection_key)
    assert ping_res.http_status == 200 and ping_res.result == {}

    notif_resp = agent.mcp_notify(handle.connection_key)
    assert notif_resp.status == 202 and notif_resp.body is None

    parse_err = agent.mcp_raw(handle.connection_key, raw_body="{broken-json")
    assert parse_err.status == 400 and parse_err.body["error"]["code"] == -32700

    tools_res = agent.mcp_list_tools(handle.connection_key)
    assert get_tool_annotations(tools_res, "whoami")["readOnlyHint"] is True
    assert_destructive_hint(tools_res, "whoami", expected=False)
    assert_destructive_hint(tools_res, "add_prospect", expected=False)
    assert_destructive_hint(tools_res, "archive_contact", expected=True)
    assert_destructive_hint(tools_res, "delete_card_task", expected=True)
    with pytest.raises(AssertionError, match="destructiveHint"):
        assert_destructive_hint(tools_res, "whoami", expected=True)

    whoami_res = agent.mcp_call_tool(handle.connection_key, "whoami")
    assert whoami_res.is_tool_error is False
    assert whoami_res.parsed_json["person_id"] == "4"
    assert_no_secret_leak(whoami_res)

    refusal_res = agent.mcp_call_tool(handle.connection_key, "archive_contact", {"person_id": "1"})
    assert refusal_res.http_status == 200 and refusal_res.is_tool_error is True

    unknown_res = agent.mcp_call_tool(handle.connection_key, "no_such_tool")
    assert unknown_res.error is not None and unknown_res.error["code"] == -32602

    # Zero-secret-leak catches raw keys, seeded values, extra secrets, AND JSON-stringified MCP payloads!
    leaky_mcp: McpResult = agent.mcp_call_tool(handle.connection_key, "leaky_demo_tool")
    with pytest.raises(AssertionError, match="Secret IBO#/LTD# leak"):
        assert_no_secret_leak(leaky_mcp)
    with pytest.raises(AssertionError, match="LTD-501"):
        assert_no_secret_leak({"summary": "Includes LTD-501 in text"})
    with pytest.raises(AssertionError, match="ltdNumber"):
        assert_no_secret_leak({"nested": [{"ltdNumber": "clean"}]})
    with pytest.raises(AssertionError, match="CUSTOM-SECRET-99"):
        assert_no_secret_leak({"note": "CUSTOM-SECRET-99"}, extra_secrets=("CUSTOM-SECRET-99",))

    # OAuth 2.1 discovery (crm:read, crm:write, crm:delete), DCR, PKCE S256, token exchange/refresh/revoke
    pr_meta = agent.discover_protected_resource()
    as_meta = agent.discover_auth_server()
    assert pr_meta.status == 200
    assert as_meta.status == 200
    assert set(as_meta.body["scopes_supported"]) == {"crm:read", "crm:write", "crm:delete"}

    dcr = agent.oauth_register(["http://127.0.0.1:43210/callback"])
    assert dcr.status == 201 and dcr.body["client_id"].startswith("crmoc_")

    pkce = generate_pkce()
    assert 43 <= len(pkce.verifier) <= 128
    expected_chal = base64.urlsafe_b64encode(
        hashlib.sha256(pkce.verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    assert pkce.challenge == expected_chal

    auth_url = agent.build_authorize_url(
        "http://127.0.0.1:5173",
        client_id=dcr.body["client_id"],
        redirect_uri="http://127.0.0.1:43210/callback",
        code_challenge=pkce.challenge,
        state="state-123",
        scope="crm:delete",
        resource=f"{agent_url}/mcp",
    )
    assert "scope=crm%3Adelete" in auth_url and "code_challenge_method=S256" in auth_url

    tok = agent.oauth_exchange_code(
        code="crmac_" + ("0" * 64),
        code_verifier=pkce.verifier,
        redirect_uri="http://127.0.0.1:43210/callback",
        client_id=dcr.body["client_id"],
    )
    assert tok.status == 200 and tok.body["scope"] == "crm:delete"

    refreshed = agent.oauth_refresh(refresh_token=tok.body["refresh_token"], client_id=dcr.body["client_id"])
    assert refreshed.status == 200 and refreshed.body["refresh_token"] != tok.body["refresh_token"]

    rev = agent.oauth_revoke(refreshed.body["refresh_token"])
    assert rev.status == 200 and refreshed.body["refresh_token"] in mock_agent_server["revoked_tokens"]

    # Tracked connection teardown revokes cleanly
    revoked_ids = agent.revoke_all_tracked(supa)
    assert "conn-e2e-1" in revoked_ids
    assert "conn-e2e-1" in supa_state["revoked_ids"]


# ======================================================================
# 3. SupabaseOpaqueClient, E2EConfig security & Personas checks
# ======================================================================


def test_supabase_opaque_caching_crud_rpcs_archive_and_errors(
    mock_supabase_server: tuple[str, dict[str, Any]],
) -> None:
    supa_url, state = mock_supabase_server
    before_calls = state["password_grant_calls"]

    client = SupabaseOpaqueClient(load_config(mode="supabase", supabase_url=supa_url))
    assert client.health().status == 200

    # Per-persona JWT cache: 5 calls -> exactly 1 password grant!
    s1 = client.as_persona("apprentice")
    for _ in range(4):
        assert client.as_persona("jamal") is s1
    assert state["password_grant_calls"] == before_calls + 1

    # Uncached raw login & negative credentials
    bad_login = client.sign_in_raw("jamal@demo.test", "wrong-password")
    assert bad_login.status == 400 and bad_login.error_code == "invalid_grant"
    assert state["password_grant_calls"] == before_calls + 2

    # Uncached fresh login
    fresh = client.sign_in_fresh("admin")
    assert fresh.is_app_admin() is True
    assert s1.is_app_admin() is False
    assert s1.get_session()["person_id"] == "4"

    # CRUD & Archive/Restore (A5)
    assert s1.select("people", columns="id,name").data[0]["id"] == "le-1-1"
    assert s1.insert("people", {"id": "p-new", "name": "Test Contact"}).status == 201
    arch = s1.archive_contact("p-new")
    assert arch.status == 200 and arch.data[0]["archived_by"] == "4" and arch.data[0]["archived_at"]
    rest = s1.restore_contact("p-new")
    assert rest.status == 200 and rest.data[0]["archived_at"] is None and rest.data[0]["archived_by"] is None

    # Upline privacy & pipeline/sales RPCs
    assert s1.set_upline_privacy(contacts_access="view", sales_access="totals_only").status == 201
    assert s1.reset_upline_privacy().status == 200
    assert s1.move_pipeline_card("p-new", "not_now", revisit_at="2026-12-30", revisit_note="Check in").ok
    assert s1.move_customer_card("p-new", "not_now", revisit_at="2026-12-30").ok
    assert s1.downline_monthly_sales_totals()[0]["total_pv"] == 140
    assert s1.customer_person_counts(["1"], "2026-12-01", "2026-12-31")[0]["contact"] == 5
    assert s1.pipeline_person_counts(["1"], "2026-12-01", "2026-12-31")[0]["first_meeting"] == 3

    # A1 live access update & A4 4h max downline grant
    assert s1.create_agent_pairing(access="delete").data["access"] == "delete"
    assert s1.set_agent_connection_access("conn-1", "delete").data["access"] == "delete"
    bad_acc = s1.set_agent_connection_access("conn-1", "superuser", raise_for_status=False)
    assert bad_acc.status == 400 and bad_acc.error_code == "22023"

    assert s1.set_agent_connection_downline_grant("conn-1", 120).data["downline_write_until"] is not None
    assert s1.set_agent_connection_downline_grant("conn-1", 0).data["downline_write_until"] is None
    too_long = s1.set_agent_connection_downline_grant("conn-1", 241, raise_for_status=False)
    assert too_long.status == 400 and too_long.error_code == "22023"

    # list_agent_connections MUST use explicit column list (never select=*)
    conns = s1.list_agent_connections()
    assert conns[0]["id"] == "conn-1"
    last_get = [r for r in state["requests"] if "/rest/v1/agent_connections" in r["path"]][-1]
    assert urllib.parse.quote(AGENT_CONNECTIONS_COLUMNS, safe="(),.*:") in last_get["path"]
    with pytest.raises(ValueError, match="select=\\*"):
        s1.list_agent_connections(columns="*")
    for bad_cols in ("   ", "", "id, *", "agent_connections.*", "id, agent_connections.*"):
        with pytest.raises(ValueError):
            s1.list_agent_connections(columns=bad_cols)
    assert s1.list_agent_audit(connection_id="conn-1")[0]["tool"] == "whoami"

    # Error propagation for 401, 403, 404, 422
    r401 = s1.rpc("unauthorized_test", raise_for_status=False)
    assert r401.status == 401 and r401.error_code == "28000"
    r403 = s1.select("people", filters={"id": "eq.forbidden"}, raise_for_status=False)
    assert r403.status == 403 and r403.error_code == "42501"
    r404 = s1.revoke_agent_connection("missing-id", raise_for_status=False)
    assert r404.status == 404 and r404.error_code == "PT404"
    r422 = s1.rpc("unprocessable_test", raise_for_status=False)
    assert r422.status == 422 and r422.error_code == "22023"
    with pytest.raises(SupabaseError) as exc_info:
        s1.rpc("unprocessable_test", raise_for_status=True)
    assert exc_info.value.status == 422 and exc_info.value.code == "22023"


def test_config_rejects_service_role_and_personas_contract() -> None:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
    payload = base64.urlsafe_b64encode(b'{"role":"service_role","iss":"supabase-demo"}').rstrip(b"=").decode("ascii")
    fake_service_jwt = f"{header}.{payload}.sig"

    with pytest.raises(ValueError, match="service_role"):
        assert_not_service_role_key(fake_service_jwt)
    with pytest.raises(ValueError, match="service_role"):
        load_config(anon_key=fake_service_jwt)
    with pytest.raises(ValueError, match="service_role"):
        E2EConfig(
            mode="supabase",
            base_url="http://127.0.0.1:5173",
            supabase_url="http://127.0.0.1:54321",
            anon_key=fake_service_jwt,
            agent_url="http://127.0.0.1:54321/functions/v1/agent",
            chrome_path="/usr/bin/google-chrome-stable",
        )
    with pytest.raises(ValueError, match="secret key"):
        load_config(anon_key="sb_secret_not_allowed")

    # Personas contract checks (brand-neutral @demo.test, demo-local, Demo Team)
    assert WORKSPACE_ID == "w1" and WORKSPACE_NAME == "Demo Team" and DEMO_PASSWORD == "demo-local"
    assert len(PERSONAS) == 7
    for p in PERSONAS.values():
        assert p.email.endswith("@demo.test")
        assert p.crm_email.endswith("@example.com")
        assert p.password == "demo-local"
    assert get_persona("leader").is_admin is False
    assert get_persona("leader").can_change_look is True
    assert get_persona("admin").is_admin is True
    assert get_persona("admin").can_change_look is False
    assert get_persona("marcus").is_deputy is True
    assert get_persona("mid_leader").person_id == "2"
    assert get_persona("tasha").person_id == "700"
    assert UPLINE_CHAIN == ("leader", "ibo", "apprentice", "new_apprentice")
    assert "IBO-1001" in SEEDED_SECRET_IDS and "LTD-501" in SEEDED_SECRET_IDS
    assert "c1" in SEEDED_FIXTURES["customers"] and "574" == SEEDED_FIXTURES["revisit_due"]["recruiting_leader"]["id"]

    # Whitespace-only URLs fall back cleanly to defaults (never return "")
    ws_cfg = load_config(base_url="   ", supabase_url="   ", agent_url="   ", env={})
    assert ws_cfg.base_url == DEFAULT_BASE_URL
    assert ws_cfg.supabase_url == DEFAULT_SUPABASE_URL
    assert ws_cfg.agent_url == f"{DEFAULT_SUPABASE_URL}/functions/v1/agent"


# ======================================================================
# 4. run.py subprocess CLI & threshold validation tests
# ======================================================================


def _run_cli(
    *cli_args: str,
    env_override: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    repo_root = resolve_repo_root()
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_override:
        env.update(env_override)
    return subprocess.run(
        [sys.executable, str(repo_root / "tests" / "e2e" / "run.py"), *cli_args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_runner_cli_collect_summary_zero_guard_and_validation() -> None:
    infra_collect = _run_cli("--tier", "infra", "--collect-only")
    assert infra_collect.returncode == 0, infra_collect.stderr

    infra_summary = _run_cli("--tier", "infra", "--summary")
    assert infra_summary.returncode == 0, infra_summary.stderr
    assert "E2E Collection Summary" in infra_summary.stdout
    assert "infra=" in infra_summary.stdout

    # Zero-test non-zero exit guard scoped to selfcheck file (forward-compatible once Tiers 1..4 exist)
    for tier_arg in ("1", "2", "3", "4", "all"):
        res = _run_cli("--tier", tier_arg, "--collect-only", "tests/e2e/test_harness_selfcheck.py")
        assert res.returncode == 5, f"--tier {tier_arg} returned {res.returncode}: {res.stdout} {res.stderr}"
        assert "0 tests collected" in res.stderr

    filtered = _run_cli("--tier", "infra", "--feature", "F1", "--collect-only")
    assert filtered.returncode == 5
    assert "0 tests collected" in filtered.stderr

    # Invalid tier, invalid feature codes, and empty --feature segments fail non-zero
    assert _run_cli("--tier", "bogus", "--collect-only").returncode == 2
    assert _run_cli("--tier", "infra", "--feature", "F99", "--collect-only").returncode == 2
    assert _run_cli("--tier", "infra", "--feature", "F0", "--collect-only").returncode == 2
    for empty_feat in ("", "   ", ",", "F1,", ",F1"):
        bad_feat = _run_cli("--tier", "infra", "--feature", empty_feat, "--collect-only")
        assert bad_feat.returncode == 2, f"--feature {empty_feat!r} returned {bad_feat.returncode}"

    # Local mode --tier all --summary exits 0 (implicit threshold check gated on supabase mode),
    # while explicit --check-thresholds strictly enforces and exits 1.
    local_summary = _run_cli("--tier", "all", "--mode", "local", "--summary")
    assert local_summary.returncode == 0, f"{local_summary.stdout}\n{local_summary.stderr}"
    assert "E2E Collection Summary" in local_summary.stdout
    assert "mode=local" in local_summary.stdout

    local_strict = _run_cli("--tier", "all", "--mode", "local", "--summary", "--check-thresholds")
    assert local_strict.returncode == 1, f"{local_strict.stdout}\n{local_strict.stderr}"
    assert "ERROR: E2E coverage thresholds NOT met" in local_strict.stderr


def test_runner_threshold_validation_math() -> None:
    valid_tiers = {"tier1": 90, "tier2": 90, "tier3": 25, "tier4": 10}
    valid_features = {
        code: {"tier1": 5, "tier2": 5, "tier3": 1, "tier4": 1}
        for code in e2e_runner.FEATURE_CODES
    }
    assert e2e_runner.validate_summary_thresholds(valid_tiers, valid_features) == []

    # Under-covered single feature (F18 Tier 1 = 4) fails even if total >= 90
    bad_f18 = {k: dict(v) for k, v in valid_features.items()}
    bad_f18["F18"]["tier1"] = 4
    v_f18 = e2e_runner.validate_summary_thresholds({"tier1": 95, "tier2": 90, "tier3": 25, "tier4": 10}, bad_f18)
    assert any("F18" in msg and "Tier 1" in msg for msg in v_f18)

    # Under-covered Tier 2 feature (F1 Tier 2 = 4)
    bad_f1 = {k: dict(v) for k, v in valid_features.items()}
    bad_f1["F1"]["tier2"] = 4
    v_f1 = e2e_runner.validate_summary_thresholds(valid_tiers, bad_f1)
    assert any("F1" in msg and "Tier 2" in msg for msg in v_f1)

    # Tier 3 (<25) and Tier 4 (<10) totals
    v_t34 = e2e_runner.validate_summary_thresholds(
        {"tier1": 90, "tier2": 90, "tier3": 24, "tier4": 9},
        valid_features,
    )
    assert any("Tier 3" in msg for msg in v_t34)
    assert any("Tier 4" in msg for msg in v_t34)


# ======================================================================
# 5. Brand-neutrality guard (synthetic detection + live E2E-0 scan)
# ======================================================================


def test_brand_guard_synthetic_and_live_e2e_scan() -> None:
    # Synthetic positive detection (delimiter + CamelCase compound) without hardcoding real brand names
    synthetic_terms = ["Acme", "WidgetCorp"]
    leaks = find_brand_leaks("Welcome to Acme CRM", synthetic_terms)
    assert len(leaks) == 1 and "Acme" in leaks[0]
    assert find_brand_leaks("Welcome to Demo Team CRM", synthetic_terms) == []

    # CamelCase compound tokens MUST be detected while plain substrings remain clean
    for camel_hit in ("AcmeTeam", "MyAcmeApp", "useAcmeTheme", "getACMEConfig", "acme-los", "acme_los"):
        assert find_brand_leaks(camel_hit, ["Acme"]), f"Expected CamelCase/delimited hit for {camel_hit!r}"
    for clean_word in ("Acmeness", "myacme", "ACMENESS"):
        assert find_brand_leaks(clean_word, ["Acme"]) == [], f"Unexpected false positive for {clean_word!r}"

    # Email domain policy (construct disallowed synthetic addresses dynamically)
    bad_email = f"rep@{'acmesquad'}.{'com'}"
    email_leaks = check_email_domains(f"Contact {bad_email} for info")
    assert len(email_leaks) == 1 and bad_email in email_leaks[0]
    underscore_email = f"foo@{'realcompany'}.{'io'}_suffix"
    assert len(check_email_domains(underscore_email)) == 1
    assert check_email_domains("Use maria@demo.test or maria@example.com or dev@localhost") == []

    # Combined scanner honors extra_forbidden
    combined = scan_text_for_brand_leaks("Powered by WidgetCorp", extra_forbidden=synthetic_terms)
    assert any("WidgetCorp" in msg for msg in combined)

    # Dynamic discovery finds non-neutral terms from repo metadata (read-only)
    repo_root = resolve_repo_root()
    discovered = discover_forbidden_brand_terms(repo_root)
    assert isinstance(discovered, set) and len(discovered) > 0

    # Live full scan of all E2E-0 deliverables (TEST_INFRA.md + tests/e2e/**) MUST have 0 leaks!
    assert_files_brand_neutral(
        [repo_root / "TEST_INFRA.md", repo_root / "tests" / "e2e"],
        repo_root=repo_root,
    )


def test_shared_fixtures_wiring(
    e2e_config: E2EConfig,
    supabase_client: SupabaseOpaqueClient,
    agent_client: AgentClient,
    unique_tag: str,
) -> None:
    assert e2e_config.mode in ("local", "supabase")
    assert supabase_client.supabase_url == e2e_config.supabase_url
    assert agent_client.base_url == e2e_config.agent_url
    assert unique_tag.startswith("e2e-") and len(unique_tag) == 12


# ======================================================================
# 6. Regression tests covering Iteration 1 Verification Wave findings
# ======================================================================


def test_console_5xx_filtering_and_bare_str_guard(
    desktop_page: Any,
    harness_html_server: str,
) -> None:
    desktop_page.goto(f"{harness_html_server}/fetch-500")
    desktop_page.wait_for_timeout(150)

    # fail_on_5xx=False genuinely ignores HTTP 500 responses + Chromium's automatic 500 console message
    assert_no_console_errors(desktop_page, fail_on_5xx=False)
    # fail_on_5xx=True catches HTTP 500 cleanly
    with pytest.raises(AssertionError, match=r"http 500|status of 500"):
        assert_no_console_errors(desktop_page, fail_on_5xx=True)

    # Bare str allow_patterns is rejected immediately with TypeError (never iterates single characters)
    with pytest.raises(TypeError, match="allow_patterns"):
        assert_no_console_errors(desktop_page, allow_patterns="favicon")


def test_horizontal_overflow_fixed_overlay_and_theme_stale_storage(
    desktop_page: Any,
    mobile_page: Any,
    harness_html_server: str,
) -> None:
    # Mobile position:fixed right-edge overflow caught while off-canvas & aria-hidden fixed els ignored
    mobile_page.goto(f"{harness_html_server}/overflow-fixed")
    with pytest.raises(AssertionError, match=r"(?s)position:fixed.*div#fixed-off"):
        assert_no_horizontal_overflow(mobile_page)

    mobile_page.evaluate("() => { document.getElementById('fixed-off').style.display = 'none'; }")
    assert_no_horizontal_overflow(mobile_page)

    # set_theme_mode('light') unconditionally clears stale *.theme even when html.dark is already False
    desktop_page.goto(f"{harness_html_server}/theme-init")
    desktop_page.evaluate(
        """() => {
            document.documentElement.classList.remove("dark");
            localStorage.setItem("nmcrm.theme", "dark");
        }"""
    )
    set_theme_mode(desktop_page, "light")
    assert desktop_page.evaluate("() => localStorage.getItem('nmcrm.theme')") is None
    desktop_page.reload()
    assert desktop_page.evaluate("() => document.documentElement.classList.contains('dark')") is False


def test_sensitive_dom_edge_cases_and_bare_str_guards(
    desktop_page: Any,
    harness_html_server: str,
) -> None:
    desktop_page.goto(f"{harness_html_server}/sensitive-edge")

    # Bare str guards on both expected_kinds and forbidden_raw_values
    with pytest.raises(TypeError, match="expected_kinds"):
        assert_sensitive_redaction(desktop_page, "name")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="forbidden_raw_values"):
        assert_sensitive_redaction(desktop_page, [], forbidden_raw_values="Maria")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="forbidden_raw_values"):
        audit_sensitive_dom(desktop_page, forbidden_raw_values="Maria")  # type: ignore[arg-type]

    # Split inline spans, <mark> highlight, and adjacent React text nodes are all caught
    for selector in ("#split-spans", "#mark-split", "#adj-text"):
        with pytest.raises(AssertionError, match="Maria Reyes"):
            assert_sensitive_redaction(
                desktop_page,
                [],
                forbidden_raw_values=["Maria Reyes"],
                root_selector=selector,
            )

    # Separate block elements do NOT falsely join into one PII string
    assert_sensitive_redaction(
        desktop_page,
        [],
        forbidden_raw_values=["Maria Reyes"],
        root_selector="#sep-blocks",
    )

    # Valid SVG <text>Owner: <tspan data-sensitive="name">...</tspan></text> passes cleanly!
    svg_ok = assert_sensitive_redaction(
        desktop_page,
        ["name"],
        forbidden_raw_values=["Maria Reyes"],
        root_selector="#svg-valid-wrap",
    )
    assert svg_ok.counts_by_kind["name"] == 1

    # Unmarked split SVG <text><tspan>...</tspan></text> is caught
    with pytest.raises(AssertionError, match=r"\[svg\].*Anita Patel"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["Anita Patel"],
            root_selector="#svg-leak-wrap",
        )

    # Zero-size 0x0 [data-sensitive="name"] does NOT count as visible
    with pytest.raises(AssertionError, match="Missing visible"):
        assert_sensitive_redaction(desktop_page, ["name"], root_selector="#zero-marker-wrap")

    # Zero-size 0x0 overflow:hidden raw text does NOT produce a false leak
    assert_sensitive_redaction(
        desktop_page,
        [],
        forbidden_raw_values=["Maria Reyes"],
        root_selector="#zero-text-wrap",
    )

    # CSS visibility:visible child inside visibility:hidden parent IS caught as visible leak
    with pytest.raises(AssertionError, match="Maria Reyes"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["Maria Reyes"],
            root_selector="#vis-override-wrap",
        )

    # display:contents [data-sensitive="email"] IS recognized as visible
    contents_res = assert_sensitive_redaction(
        desktop_page,
        ["email"],
        forbidden_raw_values=["maria@example.com"],
        root_selector="#disp-contents-wrap",
    )
    assert contents_res.counts_by_kind["email"] == 1

    # Cleared <textarea> produces ZERO false positive leak
    desktop_page.evaluate("() => { document.getElementById('cleared-ta').value = ''; }")
    assert_sensitive_redaction(
        desktop_page,
        [],
        forbidden_raw_values=["Maria Reyes"],
        root_selector="#ta-wrap",
    )

    # root_selector directly targeting an <input> catches leak
    with pytest.raises(AssertionError, match=r"input\.value.*maria@example\.com"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["maria@example.com"],
            root_selector="#raw-email",
        )

    # Empty data-sensitive="" ancestor above root does NOT suppress leak
    with pytest.raises(AssertionError, match="Maria Reyes"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["Maria Reyes"],
            root_selector="#empty-ancestor-root",
        )

    # Visible <input type="button|submit" value="..."> values are audited
    with pytest.raises(AssertionError, match="Maria Reyes"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["Maria Reyes"],
            root_selector="#btn-inputs-wrap",
        )
    with pytest.raises(AssertionError, match="maria@example.com"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["maria@example.com"],
            root_selector="#btn-inputs-wrap",
        )


def test_mobile_app_driver_wait_ready_logout_and_query_login_url(
    browser_instance: Any,
    harness_html_server: str,
) -> None:
    # URL path helpers handle query strings accurately
    assert _is_login_url("http://127.0.0.1:5173/login?redirect=%2F") is True
    assert _is_login_url("http://127.0.0.1:5173/inbox?next=/login") is False
    assert _is_public_url("http://127.0.0.1:5173/inbox?next=/login") is False
    assert _is_public_url("http://127.0.0.1:5173/invite/abc123") is True
    assert _is_public_url("http://127.0.0.1:5173/invites") is False
    assert _is_public_url("http://127.0.0.1:5173/oauth/authorize?client_id=1") is True

    cfg = load_config(mode="supabase", base_url=harness_html_server)
    ctx, page, col = new_context_and_page(browser_instance, viewport="mobile")
    try:
        driver = AppDriver(page=page, context=ctx, collector=col, config=cfg)
        # Mobile wait_app_ready() succeeds even when hidden desktop sidebar precedes visible mobile tabbar
        driver.goto("/mobile-shell")
        driver.assert_healthy()

        # Mobile logout matches "More: your profile, reports and settings" & waits for async Sheet mount
        driver.logout()
        assert _is_login_url(page.url) and "redirect=%2F" in page.url

        # switch_persona starting from /login?redirect=%2F signs in cleanly without trying to logout
        persona = driver.switch_persona("leader", via_ui=True)
        assert persona.email == "maria@demo.test"
        assert not _is_login_url(page.url)
    finally:
        ctx.close()


def test_app_session_default_caching_stale_fallback_local_mode_and_teardown(
    tmp_path: Path,
    spa_auth_server: tuple[str, dict[str, Any]],
) -> None:
    base_url, state = spa_auth_server

    # 1. Verify app_session default via_ui=False caching, stale-cache async redirect fallback & cache refresh
    state["login_submits"] = 0
    supa_probe = tmp_path / "test_app_session_supa.py"
    supa_probe.write_text(
        """import inspect
import pytest

pytestmark = pytest.mark.infra

def test_default_via_ui_false_and_caching(app_session, _storage_state_cache):
    sig = inspect.signature(app_session)
    assert sig.parameters["via_ui"].default is False

    # First call signs in via UI and caches storage_state
    d1 = app_session("leader")
    assert d1.persona.email == "maria@demo.test"
    assert d1._last_login_used_ui is True

    # Second call reuses cached storage_state (0 extra UI logins)
    d2 = app_session("leader")
    assert d2.persona.email == "maria@demo.test"
    assert d2._last_login_used_ui is False

def test_stale_cache_async_redirect_refreshes_cache(app_session, e2e_config, _storage_state_cache):
    # Seed stale storage_state for ibo -> SPA redirects / -> /login?redirect=%2F after 120ms
    cache_key = (e2e_config.mode, e2e_config.base_url, "ibo")
    _storage_state_cache[cache_key] = {
        "cookies": [],
        "origins": [{"origin": e2e_config.base_url, "localStorage": [{"name": "nmcrm.session", "value": "expired"}]}],
    }
    d_fresh = app_session("ibo")
    assert d_fresh.persona.email == "anita@demo.test"
    assert d_fresh._last_login_used_ui is True

    # Refreshed cache is reused cleanly on the next call!
    d_cached = app_session("ibo")
    assert d_cached.persona.email == "anita@demo.test"
    assert d_cached._last_login_used_ui is False
""",
        encoding="utf-8",
    )
    res_supa = _run_cli(
        "--tier", "infra", "--mode", "supabase",
        "--base-url", base_url,
        "--supabase-url", "http://127.0.0.1:1",
        str(supa_probe),
    )
    assert res_supa.returncode == 0, f"{res_supa.stdout}\n{res_supa.stderr}"
    # Exactly 2 UI submits total (1 for leader, 1 for stale ibo fallback; cached calls submitted 0!)
    assert state["login_submits"] == 2

    # 2. Verify local mode skips _storage_state_cache completely
    state["demo_clicks"] = 0
    local_probe = tmp_path / "test_app_session_local.py"
    local_probe.write_text(
        """import pytest

pytestmark = pytest.mark.infra

def test_local_mode_skips_storage_cache(app_session, _storage_state_cache):
    d1 = app_session("leader")
    d2 = app_session("leader")
    assert d1.persona.email == "maria@demo.test"
    assert d2.persona.email == "maria@demo.test"
    assert _storage_state_cache == {}
""",
        encoding="utf-8",
    )
    res_local = _run_cli(
        "--tier", "infra", "--mode", "local",
        "--base-url", base_url,
        "--supabase-url", "http://127.0.0.1:1",
        str(local_probe),
    )
    assert res_local.returncode == 0, f"{res_local.stdout}\n{res_local.stderr}"
    assert state["demo_clicks"] == 2

    # 3. Verify multi-driver teardown aggregates ALL cleanup errors & runs LIFO even on test exception
    teardown_log = tmp_path / "teardown_log.json"
    teardown_probe = tmp_path / "test_app_session_teardown.py"
    teardown_probe.write_text(
        f"""import json
from pathlib import Path
import pytest

pytestmark = pytest.mark.infra
LOG = Path({str(teardown_log)!r})

def _record(item):
    cur = json.loads(LOG.read_text()) if LOG.exists() else []
    cur.append(item)
    LOG.write_text(json.dumps(cur))

def test_multi_driver_teardown_aggregates_errors(app_session):
    d1 = app_session("leader")
    d2 = app_session("ibo")
    def fail_d1():
        _record("d1")
        raise ValueError("cleanup-err-from-d1")
    def fail_d2():
        _record("d2")
        raise RuntimeError("cleanup-err-from-d2")
    d1.add_cleanup(fail_d1)
    d2.add_cleanup(fail_d2)
""",
        encoding="utf-8",
    )
    res_td = _run_cli(
        "--tier", "infra", "--mode", "supabase",
        "--base-url", base_url,
        "--supabase-url", "http://127.0.0.1:1",
        str(teardown_probe),
    )
    assert res_td.returncode == 1
    assert json.loads(teardown_log.read_text()) == ["d2", "d1"]
    combined_out = res_td.stdout + res_td.stderr
    assert "cleanup-err-from-d2" in combined_out and "cleanup-err-from-d1" in combined_out


def test_runner_exit_codes_flags_markers_and_env_precedence(tmp_path: Path) -> None:
    # 1. Unrecognized pytest flag preserves exit code 4 (NOT 5!) without "0 tests collected"
    bogus = _run_cli("--tier", "infra", "--bogus-pytest-flag")
    assert bogus.returncode == 4, f"Expected exit 4, got {bogus.returncode}: {bogus.stdout}\n{bogus.stderr}"
    assert "0 tests collected" not in bogus.stderr

    # 2. Invalid E2E_MODE env preserves exit code 4 (NOT 5!)
    bad_mode = _run_cli("--tier", "infra", "--collect-only", env_override={"E2E_MODE": "bogus"})
    assert bad_mode.returncode == 4, f"Expected exit 4, got {bad_mode.returncode}: {bad_mode.stderr}"
    assert "0 tests collected" not in bad_mode.stderr

    # 3. Value-taking pytest flags (--junitxml, --basetemp) work cleanly with run.py
    junit_path = tmp_path / "junit.xml"
    basetemp_path = tmp_path / "bt"
    val_flags = _run_cli(
        "--tier", "infra", "--collect-only",
        "--junitxml", str(junit_path),
        "--basetemp", str(basetemp_path),
    )
    assert val_flags.returncode == 0, f"{val_flags.stdout}\n{val_flags.stderr}"

    # 4. Syntax error & strict-marker error preserve exit code 2 (NOT 5!)
    bad_syntax = tmp_path / "test_bad_syntax.py"
    bad_syntax.write_text("def test_broken(:\n    pass\n", encoding="utf-8")
    res_syntax = _run_cli("--tier", "1", "--collect-only", str(bad_syntax))
    assert res_syntax.returncode == 2
    assert "0 tests collected" not in res_syntax.stderr

    bad_marker = tmp_path / "test_bad_marker.py"
    bad_marker.write_text(
        "import pytest\n@pytest.mark.unregistered_typo\ndef test_x():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    res_marker = _run_cli("--tier", "1", "--collect-only", str(bad_marker))
    assert res_marker.returncode == 2
    assert "0 tests collected" not in res_marker.stderr

    # 5. Invalid feature marker under --summary --check-thresholds preserves exit 4 (NOT 1!)
    bad_feat_mark = tmp_path / "test_bad_feat_mark.py"
    bad_feat_mark.write_text(
        "import pytest\n@pytest.mark.tier1\n@pytest.mark.feature('F19')\ndef test_bad():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    res_f19 = _run_cli("--tier", "1", "--summary", "--check-thresholds", str(bad_feat_mark))
    assert res_f19.returncode == 4

    # 6. Empty markers & unexpected kwargs raise UsageError (exit 4)
    for bad_dec in ("@pytest.mark.feature()", "@pytest.mark.mode()", "@pytest.mark.feature(foo='F1')"):
        probe = tmp_path / "test_empty_mark.py"
        probe.write_text(
            f"import pytest\n@pytest.mark.tier1\n{bad_dec}\ndef test_x():\n    assert 1 == 1\n",
            encoding="utf-8",
        )
        res_empty = _run_cli("--tier", "1", "--collect-only", str(probe))
        assert res_empty.returncode == 4, f"{bad_dec} returned {res_empty.returncode}: {res_empty.stderr}"

    # 7. Out-of-tree target works directly, keyword markers count identically, repeated -m intersects,
    #    and mixed tier1+infra is excluded from --tier 1 and --tier all!
    matrix_probe = tmp_path / "test_matrix_probe.py"
    matrix_probe.write_text(
        """import pytest

@pytest.mark.tier1
@pytest.mark.feature(code="F1")
@pytest.mark.mode(kind="local")
@pytest.mark.mobile
@pytest.mark.visual
def test_kw_local_mobile_visual():
    assert 1 == 1

@pytest.mark.tier1
@pytest.mark.feature("F2")
@pytest.mark.mode("supabase")
@pytest.mark.mobile
def test_pos_supa_mobile_only():
    assert 1 == 1

@pytest.mark.tier1
@pytest.mark.infra
@pytest.mark.feature("F3")
def test_mixed_tier1_and_infra():
    assert 1 == 1
""",
        encoding="utf-8",
    )
    # Local mode + keyword feature(code="F1") + --summary counts F1=1 and excludes supabase-only + mixed infra
    res_kw = _run_cli("--tier", "1", "--mode", "local", "--feature", "F1", "--summary", str(matrix_probe))
    assert res_kw.returncode == 0, f"{res_kw.stdout}\n{res_kw.stderr}"
    assert "Total collected tests: 1" in res_kw.stdout
    assert "F1             1" in res_kw.stdout

    # Keyword mode(kind="local") is properly deselected in --mode supabase
    res_desel = _run_cli("--tier", "1", "--mode", "supabase", "--feature", "F1", "--collect-only", str(matrix_probe))
    assert res_desel.returncode == 5

    # Mixed tier1 + infra excluded from --tier 1 and --tier all, included in --tier infra
    res_t1_f3 = _run_cli("--tier", "1", "--feature", "F3", "--collect-only", str(matrix_probe))
    assert res_t1_f3.returncode == 5
    res_all_f3 = _run_cli("--tier", "all", "--feature", "F3", "--collect-only", str(matrix_probe))
    assert res_all_f3.returncode == 5
    res_infra_f3 = _run_cli("--tier", "infra", "--feature", "F3", "--collect-only", str(matrix_probe))
    assert res_infra_f3.returncode == 0

    # Repeated -m flags combine with AND (mobile AND visual -> only test_kw_local_mobile_visual)
    res_multi_m = _run_cli(
        "--tier", "1", "--mode", "local", "--collect-only", "-q",
        "-m", "mobile", "-m", "visual",
        str(matrix_probe),
    )
    assert res_multi_m.returncode == 0
    assert "test_kw_local_mobile_visual" in res_multi_m.stdout
    assert "test_pos_supa_mobile_only" not in res_multi_m.stdout

    # 8. Env var precedence (E2E_HEADED, E2E_SLOW_MO, VITE_SUPABASE_URL) propagates via run.py AND direct pytest
    env_probe = tmp_path / "test_env_precedence.py"
    env_probe.write_text(
        """import pytest

@pytest.mark.infra
def test_env_propagates(e2e_config):
    assert e2e_config.supabase_url == "http://127.0.0.1:59999"
    assert e2e_config.agent_url == "http://127.0.0.1:59999/functions/v1/agent"
    assert e2e_config.headless is False
    assert e2e_config.slow_mo_ms == 250
""",
        encoding="utf-8",
    )
    custom_env = {
        "E2E_HEADED": "1",
        "E2E_SLOW_MO": "250",
        "VITE_SUPABASE_URL": "http://127.0.0.1:59999",
    }
    res_env = _run_cli("--tier", "infra", str(env_probe), env_override=custom_env)
    assert res_env.returncode == 0, f"{res_env.stdout}\n{res_env.stderr}"

    # CLI flags still override env vars when explicitly provided
    cli_override_probe = tmp_path / "test_cli_override.py"
    cli_override_probe.write_text(
        """import pytest

@pytest.mark.infra
def test_cli_overrides_env(e2e_config):
    assert e2e_config.supabase_url == "http://127.0.0.1:58888"
    assert e2e_config.slow_mo_ms == 10
""",
        encoding="utf-8",
    )
    res_cli_ov = _run_cli(
        "--tier", "infra",
        "--supabase-url", "http://127.0.0.1:58888",
        "--slow-mo", "10",
        str(cli_override_probe),
        env_override=custom_env,
    )
    assert res_cli_ov.returncode == 0, f"{res_cli_ov.stdout}\n{res_cli_ov.stderr}"


def test_agent_client_secret_leak_bypasses_and_revoke_fallbacks(
    mock_agent_server: dict[str, Any],
) -> None:
    # Bare str extra_secrets rejected with TypeError
    with pytest.raises(TypeError, match="extra_secrets"):
        assert_no_secret_leak({"ok": True}, extra_secrets="SECRET")  # type: ignore[arg-type]

    # Bypass 1: McpResult.raw HTML 502 error AND JSON-RPC 2.0 batch response
    raw_502 = AgentResponse(
        status=502,
        body="<html><body>502 Bad Gateway IBO-1004</body></html>",
        headers={},
        raw_text="<html><body>502 Bad Gateway IBO-1004</body></html>",
    )
    mcp_502 = McpResult(
        http_status=502,
        jsonrpc_id=None,
        result=None,
        error=None,
        is_tool_error=False,
        text=None,
        parsed_json=None,
        raw=raw_502,
    )
    with pytest.raises(AssertionError, match="IBO-1004"):
        assert_no_secret_leak(mcp_502)

    batch_body = [
        {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": '{"ibo_number":"IBO-1004"}'}]}}
    ]
    mcp_batch = McpResult(
        http_status=200,
        jsonrpc_id=None,
        result=None,
        error=None,
        is_tool_error=False,
        text=None,
        parsed_json=None,
        raw=AgentResponse(status=200, body=batch_body, headers={}, raw_text=json.dumps(batch_body)),
    )
    with pytest.raises(AssertionError, match="Secret IBO#/LTD# leak"):
        assert_no_secret_leak(mcp_batch)

    # Bypass 2: Double-encoded JSON string
    double_encoded = {"blob": json.dumps(json.dumps({"ibo_number": "secret-val"}))}
    with pytest.raises(AssertionError, match="ibo_number"):
        assert_no_secret_leak(double_encoded)

    # Bypass 3: Secret value placed in dict key
    with pytest.raises(AssertionError, match="IBO-1004"):
        assert_no_secret_leak({"IBO-1004": "foo"})
    with pytest.raises(AssertionError, match="IBO-9999"):
        assert_no_secret_leak({"prefix_IBO-9999": "foo"})

    # Bypass 4: Plain-text field references in text/error strings
    for leaky_text in (
        "IboNumber: 12345",
        "LTD#: 501",
        "ibo_number=99999",
        "Error: column ibo_number does not exist",
        "Member IBO# 1004",
    ):
        with pytest.raises(AssertionError, match="Secret IBO#/LTD# leak"):
            assert_no_secret_leak({"content": [{"type": "text", "text": leaky_text}]})

    # Clean strings must NEVER false-positive
    assert_no_secret_leak({"note": "ibooks, Limited edition, Demo Team, IBO profile, LTD meeting"})

    # Bypass 5: Underscore-adjacent unseeded ID
    with pytest.raises(AssertionError, match="IBO-9999"):
        assert_no_secret_leak({"note": "prefix_IBO-9999"})

    # revoke_all_tracked: failed oauth_revoke (HTTP 503) is NOT falsely reported as revoked
    class _FailingSession:
        def revoke_agent_connection(self, connection_id: str, *, raise_for_status: bool = True) -> Any:
            return AgentResponse(status=500, body={"error": "boom"}, headers={}, raw_text="boom")

    mock_agent_server["mode_flag"]["unconfigured"] = True
    try:
        failing_client = AgentClient(load_config(agent_url=mock_agent_server["base_url"]))
        failing_client.track_connection(
            AgentConnectionHandle(
                connection_id="conn-503",
                connection_key="k-503",
                access="write",
                label="Down",
                owner_persona="apprentice",
                _session=_FailingSession(),  # type: ignore[arg-type]
            )
        )
        assert failing_client.revoke_all_tracked() == []
    finally:
        mock_agent_server["mode_flag"]["unconfigured"] = False

    # revoke_all_tracked: as_persona() raising still falls through to oauth_revoke(refresh_token)
    class _BrokenSupaClient:
        def as_persona(self, persona_key: str) -> Any:
            raise RuntimeError("GoTrue unavailable")

    fallback_client = AgentClient(load_config(agent_url=mock_agent_server["base_url"]))
    rt = "crmrt_fallback_token_test"
    fallback_client.track_connection(
        AgentConnectionHandle(
            connection_id="conn-oauth-fb",
            connection_key="k-fb",
            access="write",
            label="OAuth Fallback",
            owner_persona="apprentice",
            refresh_token=rt,
            _session=None,
        )
    )
    revoked_fb = fallback_client.revoke_all_tracked(_BrokenSupaClient())  # type: ignore[arg-type]
    assert revoked_fb == ["conn-oauth-fb"]
    assert rt in mock_agent_server["revoked_tokens"]


# ======================================================================
# 7. Regression tests covering Iteration 2 Challenger findings & hardening
# ======================================================================


def test_sensitive_svg_segment_splitting_and_visibility_edge_cases(
    desktop_page: Any,
    harness_html_server: str,
) -> None:
    desktop_page.goto(f"{harness_html_server}/sensitive-iter2")

    # N-D1: Covered or hidden SVG <tspan> splits uncovered text instead of gluing prefix+suffix
    res_mid_tspan = assert_sensitive_redaction(
        desktop_page,
        ["name"],
        forbidden_raw_values=["Maria"],
        root_selector="#svg-covered-mid-tspan",
    )
    assert res_mid_tspan.counts_by_kind["name"] == 1
    assert res_mid_tspan.unmarked_leaks == []

    res_mid_text = assert_sensitive_redaction(
        desktop_page,
        ["name"],
        forbidden_raw_values=["Maria"],
        root_selector="#svg-covered-mid-text",
    )
    assert res_mid_text.counts_by_kind["name"] == 1
    assert res_mid_text.unmarked_leaks == []

    assert_sensitive_redaction(
        desktop_page,
        [],
        forbidden_raw_values=["Maria"],
        root_selector="#svg-hidden-mid-tspan",
    )

    # N-D1 negative: Contiguous uncovered <tspan>s STILL fail on forbidden_raw_values=["Maria"]
    with pytest.raises(AssertionError, match=r"\[svg\].*Maria"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["Maria"],
            root_selector="#svg-contiguous-leak",
        )

    # N-D5a: display:contents wrapping a visibility:hidden child FAILS expected_kinds=["name"]
    with pytest.raises(AssertionError, match="Missing visible"):
        assert_sensitive_redaction(desktop_page, ["name"], root_selector="#dc-hidden-child")

    # N-D5a positive: visible display:contents (direct text OR visible element child) PASSES
    dc_text = assert_sensitive_redaction(
        desktop_page,
        ["name"],
        forbidden_raw_values=["Maria Reyes"],
        root_selector="#dc-visible-text",
    )
    assert dc_text.counts_by_kind["name"] == 1

    dc_child = assert_sensitive_redaction(
        desktop_page,
        ["name"],
        forbidden_raw_values=["Maria"],
        root_selector="#dc-visible-child",
    )
    assert dc_child.counts_by_kind["name"] == 1

    # N-D5b: Unclipped 0x0 container with visibly overflowing text IS caught as a leak
    with pytest.raises(AssertionError, match=r"\[text\].*Maria Reyes"):
        assert_sensitive_redaction(
            desktop_page,
            [],
            forbidden_raw_values=["Maria Reyes"],
            root_selector="#zero-unclipped-text",
        )

    # N-D5b control: Clipped 0x0 overflow:hidden raw text still PASSES; 0x0 marker still FAILS
    assert_sensitive_redaction(
        desktop_page,
        [],
        forbidden_raw_values=["Maria Reyes"],
        root_selector="#zero-clipped-text",
    )
    with pytest.raises(AssertionError, match="Missing visible"):
        assert_sensitive_redaction(desktop_page, ["name"], root_selector="#zero-clipped-marker")


def test_fixed_overlay_left_edge_and_overflowing_children(
    mobile_page: Any,
    harness_html_server: str,
) -> None:
    mobile_page.goto(f"{harness_html_server}/overflow-fixed-iter2")

    # Baseline: sticky top/bottom bars, off-canvas left/right drawers, self-clipped and
    # intermediate-ancestor-clipped children inside position:fixed ALL PASS cleanly!
    assert_no_horizontal_overflow(mobile_page)

    # N-D2a: Left-edge clipped position:fixed overlay fails reporting left overflow
    mobile_page.evaluate("() => { document.getElementById('pie-left').style.display = 'block'; }")
    with pytest.raises(AssertionError, match=r"(?s)position:fixed.*div#pie-left.*\+50px left"):
        assert_no_horizontal_overflow(mobile_page)

    # Tolerance boundary on left edge: left=-1px passes tolerance_px=1; left=-2px fails
    mobile_page.evaluate("() => { document.getElementById('pie-left').style.left = '-1px'; }")
    assert_no_horizontal_overflow(mobile_page, tolerance_px=1)
    mobile_page.evaluate("() => { document.getElementById('pie-left').style.left = '-2px'; }")
    with pytest.raises(AssertionError, match=r"div#pie-left.*\+2px left"):
        assert_no_horizontal_overflow(mobile_page, tolerance_px=1)
    mobile_page.evaluate("() => { document.getElementById('pie-left').style.display = 'none'; }")

    # N-D2b: Overflowing right-edge non-fixed child inside overflow-x:visible fixed container FAILS
    mobile_page.evaluate("() => { document.getElementById('bar-vis').style.display = 'block'; }")
    with pytest.raises(AssertionError, match=r"(?s)div#wide-child.*div#bar-vis.*\+125px right"):
        assert_no_horizontal_overflow(mobile_page)
    mobile_page.evaluate("() => { document.getElementById('bar-vis').style.display = 'none'; }")

    # N-D2b: Overflowing left-edge non-fixed child inside overflow-x:visible fixed container FAILS
    mobile_page.evaluate("() => { document.getElementById('bar-left-child').style.display = 'block'; }")
    with pytest.raises(AssertionError, match=r"(?s)div#left-child.*div#bar-left-child.*\+40px left"):
        assert_no_horizontal_overflow(mobile_page)
    mobile_page.evaluate("() => { document.getElementById('bar-left-child').style.display = 'none'; }")
    assert_no_horizontal_overflow(mobile_page)


def test_app_driver_exact_logout_delayed_theme_and_hidden_login_elements(
    browser_instance: Any,
    harness_html_server: str,
) -> None:
    cfg = load_config(mode="supabase", base_url=harness_html_server, default_timeout_ms=4_000)

    # N-D3a: Mobile logout with aria-label containing "log out" does NOT self-click More button
    m_ctx, m_page, m_col = new_context_and_page(browser_instance, viewport="mobile", default_timeout_ms=4_000)
    try:
        m_drv = AppDriver(page=m_page, context=m_ctx, collector=m_col, config=cfg)
        m_drv.goto("/mobile-logout-exact")
        m_drv.logout()
        assert _is_login_url(m_page.url) and "from=sheet" in m_page.url
    finally:
        m_ctx.close()

    # N-D3b (desktop): Delayed Radix DropdownMenu toggles theme in-place without leaving current route
    d_ctx, d_page, d_col = new_context_and_page(browser_instance, viewport="desktop", default_timeout_ms=4_000)
    try:
        d_drv = AppDriver(page=d_page, context=d_ctx, collector=d_col, config=cfg)
        d_drv.goto("/desktop-delayed-theme")
        d_drv.set_theme_via_ui("dark")
        assert d_page.url.endswith("/desktop-delayed-theme")
        assert d_page.evaluate("() => document.documentElement.classList.contains('dark')") is True
    finally:
        d_ctx.close()

    # N-D3b (mobile): Delayed Radix Sheet toggles theme in-place without leaving current route
    mt_ctx, mt_page, mt_col = new_context_and_page(browser_instance, viewport="mobile", default_timeout_ms=4_000)
    try:
        mt_drv = AppDriver(page=mt_page, context=mt_ctx, collector=mt_col, config=cfg)
        mt_drv.goto("/mobile-delayed-theme")
        mt_drv.set_theme_via_ui("dark")
        assert mt_page.url.endswith("/mobile-delayed-theme")
        assert mt_page.evaluate("() => document.documentElement.classList.contains('dark')") is True
    finally:
        mt_ctx.close()

    # N-D4a & N-D4b: Preceding display:none <h1> and <form> on /login never time out or stall 20s
    class HiddenLoginHandler(BaseHTTPRequestHandler):
        def _send(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if parsed.path == "/":
                self._send("""<!doctype html>
<html><body>
  <script>
    if (!localStorage.getItem("nmcrm.ok")) {
      window.location.replace("/login?redirect=%2F");
    } else {
      document.body.innerHTML = '<nav aria-label="Main"><a href="/">Home</a></nav><main id="main"><h1>Signed In</h1></main>';
    }
  </script>
</body></html>""")
                return
            if parsed.path == "/login":
                self._send("""<!doctype html>
<html><body>
  <h1 style="display:none">Hidden Brand Heading</h1>
  <form style="display:none" id="ghost-form"><input name="ghost" /></form>
  <h2>Sign in</h2>
  <form id="real-form">
    <label for="e">Email</label>
    <input id="e" type="email" />
    <div id="pw-box" style="display:none">
      <label for="p">Password</label>
      <input id="p" type="password" />
    </div>
    <button type="button" id="pw-btn">Use a password instead</button>
    <button type="submit">Sign in</button>
  </form>
  <script>
    document.getElementById("pw-btn").addEventListener("click", () => {
      document.getElementById("pw-box").style.display = "block";
    });
    document.getElementById("real-form").addEventListener("submit", (ev) => {
      ev.preventDefault();
      localStorage.setItem("nmcrm.ok", "1");
      window.location.href = "/";
    });
  </script>
</body></html>""")
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    hidden_server, hidden_url = _start_server(HiddenLoginHandler)
    h_ctx, h_page, h_col = new_context_and_page(browser_instance, viewport="desktop", default_timeout_ms=2_500)
    try:
        h_cfg = load_config(mode="supabase", base_url=hidden_url, default_timeout_ms=2_500)
        h_drv = AppDriver(page=h_page, context=h_ctx, collector=h_col, config=h_cfg)

        # N-D4a: wait_app_ready() on /login with preceding display:none <h1> succeeds quickly
        h_drv.goto("/login")

        # N-D4b: login_as(..., via_ui=False) with preceding display:none <form> does NOT stall 20s
        t0 = time.monotonic()
        persona = h_drv.login_as("leader", via_ui=False)
        elapsed = time.monotonic() - t0
        assert persona.email == "maria@demo.test"
        assert h_drv._last_login_used_ui is True
        assert not _is_login_url(h_page.url)
        assert elapsed < 6.0, f"login_as stalled on hidden <form>: took {elapsed:.2f}s"
    finally:
        h_ctx.close()
        hidden_server.shutdown()
        hidden_server.server_close()


def test_iter2_hardening_brand_guard_runner_r_flag_and_plural_secret_keys(
    desktop_page: Any,
) -> None:
    # 1. brand_guard bare str/bytes guards across all 6 entry points
    for bad_arg in ("Acme", b"Acme"):
        with pytest.raises(TypeError, match="forbidden_terms"):
            find_brand_leaks("Some text", bad_arg)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="extra_forbidden"):
            discover_forbidden_brand_terms(extra_forbidden=bad_arg)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="extra_forbidden"):
            scan_text_for_brand_leaks("Some text", extra_forbidden=bad_arg)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="extra_forbidden"):
            scan_directory_for_brand_leaks(resolve_repo_root() / "TEST_INFRA.md", extra_forbidden=bad_arg)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="extra_forbidden"):
            assert_files_brand_neutral(resolve_repo_root() / "TEST_INFRA.md", extra_forbidden=bad_arg)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="extra_forbidden"):
            assert_page_brand_neutral(desktop_page, extra_forbidden=bad_arg)  # type: ignore[arg-type]

    # 2. brand_guard acronym-prefixed PascalCase detection with zero false positives
    for acronym_hit in ("HTTPAcme", "CRMAcme", "APIAcmeClient"):
        assert find_brand_leaks(acronym_hit, ["Acme"]), f"Expected hit for {acronym_hit!r}"
    for clean_tok in ("Acmeness", "myacme", "ACMENESS", "MYACME"):
        assert find_brand_leaks(clean_tok, ["Acme"]) == [], f"Unexpected hit for {clean_tok!r}"

    # 3. run.py recognizes -r as a value-taking pytest flag
    assert "-r" in e2e_runner._PYTEST_VALUE_FLAGS
    res_r = _run_cli("--tier", "infra", "--collect-only", "-r", "fE")
    assert res_r.returncode == 0, f"{res_r.stdout}\n{res_r.stderr}"

    # 4. agent_client catches plural ibo_numbers / ltd_numbers while keeping clean copy clean
    with pytest.raises(AssertionError, match="ibo_numbers"):
        assert_no_secret_leak({"ibo_numbers": ["12345"]})
    with pytest.raises(AssertionError, match="ltd_numbers"):
        assert_no_secret_leak({"ltd_numbers": ["501"]})
    with pytest.raises(AssertionError, match="IBO numbers"):
        assert_no_secret_leak({"summary": "Exported IBO numbers: 1001"})
    assert_no_secret_leak({"note": "ibooks, Limited, Demo Team, IBO overview"})


def test_app_session_shares_gotrue_session_with_supabase_client_and_local_zero_calls(
    tmp_path: Path,
) -> None:
    """supabase_client.as_persona + app_session share 1 GoTrue POST; local mode makes 0 Supabase calls."""
    storage_prefix = (read_current_brand().get("storagePrefix") or "").strip() or "nmcrm"
    auth_key = f"{storage_prefix}.auth"

    gotrue_state: dict[str, Any] = {"token_posts_by_email": {}}
    spa_state: dict[str, Any] = {"ui_login_submits": 0, "demo_clicks": 0}

    class MockGoTrueHandler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            if parsed.path == "/auth/v1/token":
                email = str(body.get("email") or "")
                counts = gotrue_state["token_posts_by_email"]
                counts[email] = counts.get(email, 0) + 1
                tok = "rejected-seeded-token-jamal" if email == "jamal@demo.test" else f"shared-jwt-{email}"
                self._send_json(
                    200,
                    {
                        "access_token": tok,
                        "refresh_token": f"refresh-{email}",
                        "token_type": "bearer",
                        "expires_in": 3600,
                        "expires_at": int(time.time()) + 3600,
                        "user": {"id": f"uid-{email}", "email": email},
                    },
                )
                return
            self._send_json(404, {"error": "not_found"})

        def log_message(self, format: str, *args: Any) -> None:
            return

    class SupabaseAuthSpaHandler(BaseHTTPRequestHandler):
        def _send_html(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_json(self, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if parsed.path == "/":
                self._send_html(
                    f"""<!doctype html>
<html><body>
  <div id="root"></div>
  <script>
    const raw = localStorage.getItem({auth_key!r});
    let session = null;
    try {{ session = raw ? JSON.parse(raw) : null; }} catch (_e) {{ session = null; }}
    const valid = Boolean(
      session
      && typeof session.access_token === "string"
      && session.access_token.length > 0
      && session.access_token !== "rejected-seeded-token-jamal"
      && typeof session.refresh_token === "string"
      && typeof session.expires_at === "number"
      && session.user
      && typeof session.user.email === "string"
    );
    if (!valid) {{
      window.location.href = "/login";
    }} else {{
      document.getElementById("root").innerHTML = `
        <nav aria-label="Main"><a href="/">Home</a></nav>
        <main id="main"><h1 id="auth-user">${{session.user.email}}</h1></main>
      `;
    }}
  </script>
</body></html>"""
                )
                return
            if parsed.path == "/login":
                self._send_html(
                    f"""<!doctype html>
<html><body>
  <h2>Sign in</h2>
  <form id="login-form">
    <label for="email">Email</label>
    <input id="email" type="email" />
    <div id="pw-wrap" style="display:none;">
      <label for="pw">Password</label>
      <input id="pw" type="password" />
    </div>
    <button type="button" id="toggle-pw">Use a password instead</button>
    <button type="submit">Sign in</button>
  </form>
  <ul aria-label="Demo users">
    <li><button type="button" class="demo-btn" data-email="maria@demo.test">Maria Reyes</button></li>
  </ul>
  <script>
    document.getElementById("toggle-pw").addEventListener("click", () => {{
      document.getElementById("pw-wrap").style.display = "block";
    }});
    document.getElementById("login-form").addEventListener("submit", async (e) => {{
      e.preventDefault();
      const email = document.getElementById("email").value;
      await fetch("/api/ui-login", {{ method: "POST" }});
      localStorage.setItem({auth_key!r}, JSON.stringify({{
        access_token: "ui-jwt-" + email,
        refresh_token: "ui-refresh-" + email,
        expires_at: Math.floor(Date.now() / 1000) + 3600,
        user: {{ id: "uid-" + email, email }}
      }}));
      window.location.href = "/";
    }});
    for (const btn of document.querySelectorAll(".demo-btn")) {{
      btn.addEventListener("click", async () => {{
        await fetch("/api/demo-login", {{ method: "POST" }});
        const email = btn.dataset.email;
        localStorage.setItem({auth_key!r}, JSON.stringify({{
          access_token: "demo-" + email,
          refresh_token: "demo-refresh-" + email,
          expires_at: Math.floor(Date.now() / 1000) + 3600,
          user: {{ id: "demo-" + email, email }}
        }}));
        window.location.href = "/";
      }});
    }}
  </script>
</body></html>"""
                )
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/api/ui-login":
                spa_state["ui_login_submits"] += 1
                self._send_json({"ok": True})
                return
            if parsed.path == "/api/demo-login":
                spa_state["demo_clicks"] += 1
                self._send_json({"ok": True})
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    gotrue_srv, gotrue_url = _start_server(MockGoTrueHandler)
    spa_srv, spa_url = _start_server(SupabaseAuthSpaHandler)
    try:
        supa_probe = tmp_path / "test_shared_gotrue_session.py"
        supa_probe.write_text(
            """import pytest

pytestmark = pytest.mark.infra

def test_supabase_client_then_app_session_shares_single_login(supabase_client, app_session):
    sb = supabase_client.as_persona("leader")
    assert sb.access_token == "shared-jwt-maria@demo.test"

    d1 = app_session("leader")
    assert d1.persona.email == "maria@demo.test"
    assert d1._last_login_used_ui is False
    assert d1.page.locator("#auth-user").inner_text().strip() == "maria@demo.test"

    d2 = app_session("leader")
    assert d2._last_login_used_ui is False
    assert d2.page.locator("#auth-user").inner_text().strip() == "maria@demo.test"

def test_app_session_then_supabase_client_shares_single_login(app_session, supabase_client):
    d = app_session("ibo")
    assert d.persona.email == "anita@demo.test"
    assert d._last_login_used_ui is False
    assert d.page.locator("#auth-user").inner_text().strip() == "anita@demo.test"

    sb = supabase_client.as_persona("ibo")
    assert sb.access_token == "shared-jwt-anita@demo.test"

def test_rejected_seeded_session_falls_back_cleanly_to_ui_login(app_session):
    d = app_session("apprentice")
    assert d.persona.email == "jamal@demo.test"
    assert d._last_login_used_ui is True
    assert d.page.locator("#auth-user").inner_text().strip() == "jamal@demo.test"
""",
            encoding="utf-8",
        )
        res_supa = _run_cli(
            "--tier", "infra",
            "--mode", "supabase",
            "--base-url", spa_url,
            "--supabase-url", gotrue_url,
            str(supa_probe),
        )
        assert res_supa.returncode == 0, f"{res_supa.stdout}\n{res_supa.stderr}"
        assert gotrue_state["token_posts_by_email"].get("maria@demo.test") == 1, gotrue_state
        assert gotrue_state["token_posts_by_email"].get("anita@demo.test") == 1, gotrue_state
        assert gotrue_state["token_posts_by_email"].get("jamal@demo.test") == 1, gotrue_state
        assert spa_state["ui_login_submits"] == 1, spa_state

        # Local mode with poisoned supabase_url makes 0 Supabase requests
        local_probe = tmp_path / "test_local_mode_zero_supabase_calls.py"
        local_probe.write_text(
            """import urllib.request
import pytest

pytestmark = pytest.mark.infra

def test_local_app_session_makes_zero_supabase_requests(app_session, monkeypatch):
    def _forbid_network(*args, **kwargs):
        raise AssertionError(f"Unexpected network call in local mode: {args!r}")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    d = app_session("leader")
    assert d.persona.email == "maria@demo.test"
    assert d.page.locator("#auth-user").inner_text().strip() == "maria@demo.test"
""",
            encoding="utf-8",
        )
        res_local = _run_cli(
            "--tier", "infra",
            "--mode", "local",
            "--base-url", spa_url,
            "--supabase-url", "http://127.0.0.1:1",
            str(local_probe),
        )
        assert res_local.returncode == 0, f"{res_local.stdout}\n{res_local.stderr}"
        assert spa_state["demo_clicks"] == 1, spa_state
    finally:
        gotrue_srv.shutdown()
        gotrue_srv.server_close()
        spa_srv.shutdown()
        spa_srv.server_close()
