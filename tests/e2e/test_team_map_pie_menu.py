"""Opaque-box E2E tests for the Team Map Animated 3-Option Radial / Pie Menu (F14).

Covers Tiers 1 & 2 on ``/mindmap`` including 3-slice navigation (``Profile``,
``Customer pipeline``, ``Recruiting pipeline``), CSS-token / glass themes and
``<Sensitive>`` PII protection, dismissal gestures (Escape, outside click,
canvas pan/zoom), ``prefers-reduced-motion: reduce``, zoom screen-space
invariance, viewport-edge clamping, mobile touch taps, and non-team prospect
nodes. Strictly opaque-box and 100% brand-neutral.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers.brand_guard import assert_page_brand_neutral
from helpers.personas import SEEDED_FIXTURES, get_persona

if TYPE_CHECKING:
    from helpers.app_driver import AppDriver
    from playwright.sync_api import Locator, Page


# ======================================================================
# Module-local opaque-box /mindmap & pie-menu helpers (DRY)
# ======================================================================

_PROFILE_SLICE_RE = re.compile(r"^\s*Profile\s*$", re.IGNORECASE)
_CUSTOMER_SLICE_RE = re.compile(r"^\s*Customer\s+pipeline\s*$", re.IGNORECASE)
_RECRUITING_SLICE_RE = re.compile(r"^\s*Recruiting\s+pipeline\s*$", re.IGNORECASE)


def _main(page: Page) -> Locator:
    return page.locator("main#main")


def _url_path(page: Page) -> str:
    return urlsplit(page.url).path.rstrip("/") or "/"


def _url_query(page: Page) -> dict[str, list[str]]:
    return parse_qs(urlsplit(page.url).query)


def _open_mindmap_ready(driver: AppDriver) -> None:
    """Open ``/mindmap`` and wait until at least one visible team node card is rendered."""
    driver.open_mindmap()
    _main(driver.page).locator("[role='group']").first.wait_for(state="visible", timeout=12_000)
    driver.page.wait_for_timeout(150)


def _expand_all_nodes(page: Page) -> None:
    """Expand collapsed map subtrees via desktop toolbar button or mobile 'More map actions' menu."""
    main = _main(page)
    expand_btn = main.get_by_role("button", name=re.compile(r"^\s*Expand\s+all\s*$", re.IGNORECASE))
    if expand_btn.count() > 0 and expand_btn.first.is_visible():
        expand_btn.first.click()
        page.wait_for_timeout(200)
        return

    more_btn = main.get_by_role("button", name=re.compile(r"more\s+map\s+actions|more\s+actions", re.IGNORECASE))
    if more_btn.count() > 0 and more_btn.first.is_visible():
        more_btn.first.click()
        item = page.get_by_role("menuitem", name=re.compile(r"expand\s+all", re.IGNORECASE)).or_(
            page.get_by_role("button", name=re.compile(r"expand\s+all", re.IGNORECASE))
        )
        if item.count() > 0 and item.first.is_visible():
            item.first.click()
            page.wait_for_timeout(200)


def _team_node(page: Page, person_name: str) -> Locator:
    """Locate a team map node by accessible group name (NEVER by DFS-renumbered ``data-node-id``)."""
    main = _main(page)
    node = main.get_by_role("group", name=re.compile(rf"^{re.escape(person_name)}\b"))
    if node.count() == 0 or not node.first.is_visible():
        _expand_all_nodes(page)
    node.first.wait_for(state="visible", timeout=10_000)
    return node.first


def _ensure_node_in_canvas_view(page: Page, node: Locator) -> None:
    """Pan ``node`` into the visible ``overflow-hidden`` canvas via ``focus()`` when clipped."""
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


def _click_node_body(node: Locator, *, tap: bool = False) -> None:
    """Click/tap the card body away from child stopPropagation controls (..., expand pill, customers)."""
    box = node.bounding_box()
    assert box is not None and box["width"] > 10 and box["height"] > 10, "Team node has no clickable bounding box."
    pos = {"x": round(box["width"] * 0.35), "y": round(box["height"] * 0.42)}
    if tap:
        node.tap(position=pos)
    else:
        node.click(position=pos)


def _pie_slice(
    page: Page,
    label: Literal["Profile", "Customer pipeline", "Recruiting pipeline"],
) -> Locator:
    """Locate a pie menu slice strictly outside ``<nav>`` and tooltips, preferring portaled menus."""
    pattern = {
        "Profile": _PROFILE_SLICE_RE,
        "Customer pipeline": _CUSTOMER_SLICE_RE,
        "Recruiting pipeline": _RECRUITING_SLICE_RE,
    }[label]
    menu_container = page.locator(
        "[role='menu']:not(nav *), "
        "[data-radix-popper-content-wrapper]:not(nav *):not(:has([role='tooltip']))"
    )
    in_menu = (
        menu_container.get_by_role("menuitem", name=pattern)
        .or_(menu_container.get_by_role("button", name=pattern))
        .or_(menu_container.get_by_role("link", name=pattern))
    )
    if in_menu.count() > 0:
        return in_menu.last

    not_in_nav = page.locator(
        "xpath=//*[not(ancestor-or-self::nav) and not(ancestor-or-self::*[@role='tooltip'])]"
    )
    outside_nav = (
        page.get_by_role("menuitem", name=pattern)
        .or_(page.get_by_role("button", name=pattern))
        .or_(page.get_by_role("link", name=pattern))
    ).and_(not_in_nav)
    return outside_nav.last


def _open_pie_menu(
    page: Page,
    person_name: str,
    *,
    tap: bool = False,
    ensure_in_view: bool = False,
) -> dict[str, Locator]:
    """Click/tap ``person_name``'s node body and wait for the 3-slice pie menu to settle."""
    node = _team_node(page, person_name)
    if ensure_in_view:
        _ensure_node_in_canvas_view(page, node)
    _click_node_body(node, tap=tap)

    profile = _pie_slice(page, "Profile")
    customer = _pie_slice(page, "Customer pipeline")
    recruiting = _pie_slice(page, "Recruiting pipeline")

    profile.wait_for(state="visible", timeout=8_000)
    customer.wait_for(state="visible", timeout=8_000)
    recruiting.wait_for(state="visible", timeout=8_000)
    # Allow entrance radial transition to settle before measuring rects / overflow
    page.wait_for_timeout(240)
    return {
        "Profile": profile,
        "Customer pipeline": customer,
        "Recruiting pipeline": recruiting,
    }


def _assert_pie_menu_closed(page: Page, *, timeout_ms: int = 5_000) -> None:
    for label in ("Profile", "Customer pipeline", "Recruiting pipeline"):
        sl = _pie_slice(page, label)
        sl.wait_for(state="hidden", timeout=timeout_ms)


def _assert_box_within_viewport(page: Page, box: dict[str, float], *, tolerance_px: float = 2.0) -> None:
    vp = page.viewport_size
    assert vp is not None
    assert box["x"] >= -tolerance_px, f"Element extends past left viewport edge: {box} (vp={vp})"
    assert box["y"] >= -tolerance_px, f"Element extends past top viewport edge: {box} (vp={vp})"
    assert box["x"] + box["width"] <= vp["width"] + tolerance_px, (
        f"Element extends past right viewport edge: {box} (vp={vp})"
    )
    assert box["y"] + box["height"] <= vp["height"] + tolerance_px, (
        f"Element extends past bottom viewport edge: {box} (vp={vp})"
    )


def _assert_pie_menu_no_raw_inline_colors(slices: dict[str, Locator]) -> None:
    """Audit raw DOM ``style`` and SVG ``fill``/``stroke``/``stop-color`` attrs on pie slices & container."""
    for name, sl in slices.items():
        violations: list[dict[str, str]] = sl.evaluate(
            """(el) => {
                const rawColorRe = /(#[0-9a-fA-F]{3,8}\\b|\\brgba?\\s*\\(|\\bhsla?\\s*\\(|\\b(?:oklch|oklab|lch|lab|color)\\s*\\()/i;
                const svgPaintUrlRe = /^url\\s*\\(\\s*['"]?#[^)]+['"]?\\s*\\)$/i;
                const container = el.closest("[role='menu'], [role='dialog'], [role='group']") || el.parentElement || el;
                const found = [];
                for (const node of [container, ...container.querySelectorAll("[style]")]) {
                    const styleAttr = node.getAttribute("style") || "";
                    if (!styleAttr) continue;
                    const cleanedStyle = styleAttr.replace(/url\\s*\\(\\s*['"]?#[^)]+['"]?\\s*\\)/gi, "");
                    if (rawColorRe.test(cleanedStyle)) {
                        found.push({
                            tag: node.tagName.toLowerCase(),
                            attr: "style",
                            value: styleAttr.slice(0, 120),
                        });
                    }
                }
                const svgAttrs = ["fill", "stroke", "stop-color"];
                const svgNodes = new Set(
                    container.querySelectorAll("svg, svg [fill], svg [stroke], svg [stop-color]")
                );
                if (container.tagName.toLowerCase() === "svg" || container.closest("svg")) {
                    svgNodes.add(container);
                }
                for (const node of svgNodes) {
                    for (const attr of svgAttrs) {
                        const val = (node.getAttribute(attr) || "").trim();
                        if (!val) continue;
                        if (/^(?:none|currentcolor|transparent|inherit)$/i.test(val)) continue;
                        if (svgPaintUrlRe.test(val)) continue;
                        if (/^var\\s*\\(/i.test(val) && !rawColorRe.test(val)) continue;
                        if (rawColorRe.test(val)) {
                            found.push({
                                tag: node.tagName.toLowerCase(),
                                attr,
                                value: val.slice(0, 120),
                            });
                        }
                    }
                }
                return found;
            }"""
        )
        assert violations == [], f"Pie menu slice {name!r} has raw inline color literals: {violations!r}"


def _find_empty_canvas_point(page: Page) -> tuple[float, float]:
    """Compute a point inside the map canvas that does not overlap any node, toolbar, or pie slice."""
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


def _pan_canvas(page: Page, dx: float, dy: float) -> None:
    """Drag empty map canvas by ``(dx, dy)`` pixels."""
    sx, sy = _find_empty_canvas_point(page)
    page.mouse.move(sx, sy)
    page.mouse.down()
    page.mouse.move(sx + dx, sy + dy, steps=10)
    page.mouse.up()
    page.wait_for_timeout(180)


def _zoom_button(page: Page, direction: Literal["in", "out"]) -> Locator:
    main = _main(page)
    label = r"zoom\s+in" if direction == "in" else r"zoom\s+out"
    toolbar = main.locator("[role='toolbar'][aria-label*='Zoom' i]")
    root = toolbar.first if toolbar.count() > 0 else main
    return root.get_by_role("button", name=re.compile(label, re.IGNORECASE)).first


# ======================================================================
# Feature F14 — Team Map Animated 3-Option Radial / Pie Menu
# 6 Tier 1 + 6 Tier 2 = 12 tests
# ======================================================================


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_t1_click_node_opens_three_slice_pie_menu(app_session: Callable[..., AppDriver]) -> None:
    """Clicking a team node on /mindmap opens the 3-slice pie menu with distinct clickable targets."""
    driver = app_session("leader")
    page = driver.page
    anita = get_persona("ibo")

    _open_mindmap_ready(driver)
    slices = _open_pie_menu(page, anita.name)

    centers: list[tuple[float, float]] = []
    for label, sl in slices.items():
        box = sl.bounding_box()
        assert box is not None, f"Pie slice {label!r} missing bounding box."
        assert box["width"] >= 32 and box["height"] >= 24, (
            f"Pie slice {label!r} hit target too small: {box}"
        )
        centers.append((box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0))

    # All 3 slices must occupy distinct screen positions (radial layout, not stacked on top of each other)
    for i in range(len(centers)):
        for j in range(i + 1, len(centers)):
            dist_sq = (centers[i][0] - centers[j][0]) ** 2 + (centers[i][1] - centers[j][1]) ** 2
            assert dist_sq >= 400.0, f"Pie slices {i} and {j} overlap too closely: {centers}"

    assert_page_brand_neutral(page)
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_t1_profile_slice_navigates_to_person_profile(app_session: Callable[..., AppDriver]) -> None:
    """Clicking the Profile pie slice navigates directly to /people/<id> with <Sensitive> name."""
    driver = app_session("leader")
    page = driver.page
    anita = get_persona("ibo")  # person_id = "2"

    _open_mindmap_ready(driver)
    slices = _open_pie_menu(page, anita.name)
    slices["Profile"].click()

    page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == f"/people/{anita.person_id}", timeout=10_000)
    driver.wait_app_ready()
    assert anita.name in _main(page).inner_text()
    driver.assert_sensitive(("name",), forbidden_raw_values=(anita.name,))
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_t1_customer_pipeline_slice_navigates_to_downline_customer_board(
    app_session: Callable[..., AppDriver],
) -> None:
    """Clicking Customer pipeline pie slice navigates to /pipeline?board=customer&person=<id>."""
    driver = app_session("leader")
    page = driver.page
    anita = get_persona("ibo")  # person_id = "2"

    _open_mindmap_ready(driver)
    slices = _open_pie_menu(page, anita.name)
    slices["Customer pipeline"].click()

    page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == "/pipeline", timeout=10_000)
    driver.wait_app_ready()
    query = _url_query(page)
    assert query.get("board") == ["customer"]
    assert query.get("person") == [anita.person_id]

    _main(page).locator("[data-drop-column]").first.wait_for(state="visible", timeout=10_000)
    board_text = _main(page).inner_text()
    assert anita.name in board_text
    assert (
        SEEDED_FIXTURES["customers"]["c5"]["name"] in board_text
        or SEEDED_FIXTURES["customers"]["c6"]["name"] in board_text
    )
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_t1_recruiting_pipeline_slice_navigates_to_downline_recruiting_board(
    app_session: Callable[..., AppDriver],
) -> None:
    """Clicking Recruiting pipeline pie slice navigates to /pipeline?board=recruiting&person=<id>."""
    driver = app_session("leader")
    page = driver.page
    anita = get_persona("ibo")  # person_id = "2", seeded mg1_goal = 35

    _open_mindmap_ready(driver)
    slices = _open_pie_menu(page, anita.name)
    slices["Recruiting pipeline"].click()

    page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == "/pipeline", timeout=10_000)
    driver.wait_app_ready()
    query = _url_query(page)
    assert query.get("board") == ["recruiting"]
    assert query.get("person") == [anita.person_id]

    _main(page).locator("[data-drop-column]").first.wait_for(state="visible", timeout=10_000)
    board_text = _main(page).inner_text()
    assert anita.name in board_text
    assert str(SEEDED_FIXTURES["team_goals"]["2"]["mg1_goal"]) in board_text
    driver.assert_healthy()


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.visual
def test_f14_t1_pie_menu_tokens_glass_themes_and_sensitive_pii(app_session: Callable[..., AppDriver]) -> None:
    """Pie menu obeys CSS tokens across Light/Dark/Glass themes and marks visible node names with <Sensitive>."""
    driver = app_session("leader")
    page = driver.page
    maria = get_persona("leader")
    anita = get_persona("ibo")
    marcus = get_persona("deputy")

    _open_mindmap_ready(driver)
    slices = _open_pie_menu(page, anita.name)

    driver.assert_sensitive(
        ("name",),
        forbidden_raw_values=(maria.name, anita.name, marcus.name),
    )

    for theme, glass in (("light", False), ("dark", False), ("light", True), ("dark", True)):
        driver.set_theme(theme, glass=glass)
        page.wait_for_timeout(150)
        _assert_pie_menu_no_raw_inline_colors(slices)
        assert_page_brand_neutral(page)
        driver.assert_healthy(check_overflow=True)


@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_t1_mid_leader_pie_menu_navigates_own_downline(app_session: Callable[..., AppDriver]) -> None:
    """Mid-level upline (ibo '2') opens pie menu on downline Jamal ('4') and deep-links to Jamal's Customer board."""
    driver = app_session("ibo")
    page = driver.page
    jamal = get_persona("apprentice")  # person_id = "4"

    _open_mindmap_ready(driver)
    slices = _open_pie_menu(page, jamal.name)
    slices["Customer pipeline"].click()

    page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == "/pipeline", timeout=10_000)
    driver.wait_app_ready()
    query = _url_query(page)
    assert query.get("board") == ["customer"]
    assert query.get("person") == [jamal.person_id]

    _main(page).locator("[data-drop-column]").first.wait_for(state="visible", timeout=10_000)
    assert SEEDED_FIXTURES["customers"]["c8"]["name"] in _main(page).inner_text()
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F14")
def test_f14_t2_dismiss_by_escape_outside_click_and_canvas_pan_zoom(
    app_session: Callable[..., AppDriver],
) -> None:
    """Escape, outside click, and canvas pan/zoom each dismiss the pie menu cleanly without navigation."""
    driver = app_session("leader")
    page = driver.page
    anita = get_persona("ibo")

    _open_mindmap_ready(driver)

    # 1. Escape key
    _open_pie_menu(page, anita.name)
    page.keyboard.press("Escape")
    _assert_pie_menu_closed(page)
    assert _url_path(page) == "/mindmap"

    # 2. Outside click on empty canvas
    _open_pie_menu(page, anita.name)
    cx, cy = _find_empty_canvas_point(page)
    page.mouse.click(cx, cy)
    _assert_pie_menu_closed(page)
    assert _url_path(page) == "/mindmap"

    # 3. Canvas drag-pan (> 25px)
    _open_pie_menu(page, anita.name)
    _pan_canvas(page, 60, 40)
    _assert_pie_menu_closed(page)
    assert _url_path(page) == "/mindmap"

    # 4. Zoom control click / wheel zoom
    _open_pie_menu(page, anita.name)
    zoom_in = _zoom_button(page, "in")
    if zoom_in.count() > 0 and zoom_in.is_visible():
        zoom_in.click()
    else:
        ex, ey = _find_empty_canvas_point(page)
        page.mouse.move(ex, ey)
        page.mouse.wheel(0, -120)
    _assert_pie_menu_closed(page)
    assert _url_path(page) == "/mindmap"

    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.visual
def test_f14_t2_reduced_motion_simplifies_animation_keeps_slices_clickable(
    app_session: Callable[..., AppDriver],
) -> None:
    """prefers-reduced-motion: reduce disables/minimizes radial animation while keeping all 3 slices clickable."""
    driver = app_session("leader", reduced_motion="reduce")
    page = driver.page
    anita = get_persona("ibo")

    _open_mindmap_ready(driver)
    assert page.evaluate("() => window.matchMedia('(prefers-reduced-motion: reduce)').matches") is True

    slices = _open_pie_menu(page, anita.name)
    for label, sl in slices.items():
        motion_info = sl.evaluate(
            """(el) => {
                const parseSec = (val) => {
                    if (!val) return 0;
                    const t = val.trim();
                    if (t.endsWith("ms")) return parseFloat(t) / 1000 || 0;
                    if (t.endsWith("s")) return parseFloat(t) || 0;
                    return 0;
                };
                const inspectNode = (node) => {
                    const s = window.getComputedStyle(node);
                    const animDurs = (s.animationDuration || "0s").split(",").map(parseSec);
                    const props = (s.transitionProperty || "none")
                        .split(",")
                        .map((p) => p.trim().toLowerCase());
                    const transDurs = (s.transitionDuration || "0s").split(",").map(parseSec);
                    let transformTransitionSec = 0;
                    let hasTransformTransition = false;
                    props.forEach((p, idx) => {
                        if (p === "transform" || p === "all") {
                            hasTransformTransition = true;
                            const dur = transDurs[idx % transDurs.length] || 0;
                            if (dur > transformTransitionSec) transformTransitionSec = dur;
                        }
                    });
                    return {
                        tag: node.tagName.toLowerCase(),
                        animationName: s.animationName,
                        animationSec: Math.max(0, ...animDurs),
                        transitionProperty: s.transitionProperty,
                        transitionSec: Math.max(0, ...transDurs),
                        hasTransformTransition,
                        transformTransitionSec,
                        opacity: parseFloat(s.opacity || "1"),
                    };
                };
                const sliceInfo = inspectNode(el);
                const parent = el.closest("[role='menu'], [role='dialog']") || el.parentElement;
                const parentInfo = parent && parent !== el ? inspectNode(parent) : null;
                return { slice: sliceInfo, parent: parentInfo };
            }"""
        )
        slice_info = motion_info["slice"]
        assert slice_info["opacity"] >= 0.95, f"Slice {label!r} stuck invisible under reduced-motion: {motion_info}"
        for target_label, info in (("slice", slice_info), ("parent", motion_info["parent"])):
            if info is None:
                continue
            assert info["animationName"] == "none" or info["animationSec"] <= 0.05, (
                f"Pie {target_label} for {label!r} animation not reduced under prefers-reduced-motion: {info}"
            )
            if info["hasTransformTransition"]:
                assert info["transformTransitionSec"] <= 0.05, (
                    f"Pie {target_label} for {label!r} transform transition not reduced under "
                    f"prefers-reduced-motion: {info}"
                )

    slices["Profile"].click()
    page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == f"/people/{anita.person_id}", timeout=10_000)
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.visual
def test_f14_t2_zoomed_out_and_zoomed_in_preserves_screen_space_size(
    app_session: Callable[..., AppDriver],
) -> None:
    """Pie menu renders in screen coordinates so slice size & legibility remain invariant across canvas zoom."""
    driver = app_session("leader")
    page = driver.page
    anita = get_persona("ibo")

    _open_mindmap_ready(driver)

    # Zoom out significantly
    zoom_out = _zoom_button(page, "out")
    if zoom_out.count() > 0 and zoom_out.is_visible():
        for _ in range(4):
            zoom_out.click()
            page.wait_for_timeout(80)
    else:
        ex, ey = _find_empty_canvas_point(page)
        page.mouse.move(ex, ey)
        for _ in range(5):
            page.mouse.wheel(0, 140)
            page.wait_for_timeout(80)

    out_slices = _open_pie_menu(page, anita.name)
    out_boxes: dict[str, dict[str, float]] = {}
    for label, sl in out_slices.items():
        box = sl.bounding_box()
        assert box is not None
        assert box["width"] >= 36 and box["height"] >= 28, (
            f"Zoomed-out pie slice {label!r} shrunk below clickable threshold: {box}"
        )
        font_px = float(sl.evaluate("el => parseFloat(window.getComputedStyle(el).fontSize) || 0"))
        assert font_px >= 10.0, f"Zoomed-out pie slice {label!r} font too small: {font_px}px"
        out_boxes[label] = box

    page.keyboard.press("Escape")
    _assert_pie_menu_closed(page)

    # Zoom in significantly past 100%
    zoom_in = _zoom_button(page, "in")
    if zoom_in.count() > 0 and zoom_in.is_visible():
        for _ in range(7):
            zoom_in.click()
            page.wait_for_timeout(80)
    else:
        ex, ey = _find_empty_canvas_point(page)
        page.mouse.move(ex, ey)
        for _ in range(8):
            page.mouse.wheel(0, -140)
            page.wait_for_timeout(80)

    in_slices = _open_pie_menu(page, anita.name, ensure_in_view=True)
    for label, sl in in_slices.items():
        box = sl.bounding_box()
        assert box is not None
        out_box = out_boxes[label]
        assert abs(box["width"] - out_box["width"]) <= 12.0 and abs(box["height"] - out_box["height"]) <= 12.0, (
            f"Pie slice {label!r} scaled with canvas zoom instead of staying in screen space: "
            f"zoomed_out={out_box}, zoomed_in={box}"
        )

    in_slices["Customer pipeline"].click()
    page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == "/pipeline", timeout=10_000)
    assert _url_query(page).get("board") == ["customer"]
    assert _url_query(page).get("person") == [anita.person_id]
    driver.assert_healthy()


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.visual
def test_f14_t2_viewport_edge_node_clamps_pie_menu_within_bounds(
    app_session: Callable[..., AppDriver],
) -> None:
    """Clicking a node positioned near the viewport edge keeps all 3 pie slices clamped inside viewport bounds."""
    driver = app_session("leader")
    page = driver.page
    anita = get_persona("ibo")

    _open_mindmap_ready(driver)
    node = _team_node(page, anita.name)
    vp = page.viewport_size
    assert vp is not None

    def _edge_gaps() -> tuple[float, float, dict[str, float]]:
        b = node.bounding_box()
        assert b is not None, "Target node missing bounding box while positioning near viewport edge."
        return b["x"], float(vp["width"]) - (b["x"] + b["width"]), b

    left_gap, right_gap, node_box = _edge_gaps()
    # Pan in bounded steps until node is fully on-screen and within 150px of a viewport edge
    if min(left_gap, right_gap) > 150.0 or left_gap < 0.0 or right_gap < 0.0:
        for _ in range(6):
            left_gap, right_gap, node_box = _edge_gaps()
            if left_gap >= 0.0 and right_gap >= 0.0 and min(left_gap, right_gap) <= 150.0:
                break
            if right_gap < 0.0:
                step_dx = -min(360.0, abs(right_gap) + 120.0)
            else:
                target_right = float(vp["width"]) - 36.0
                needed_dx = target_right - (node_box["x"] + node_box["width"])
                step_dx = max(-420.0, min(420.0, needed_dx))
            if abs(step_dx) < 10.0:
                break
            _pan_canvas(page, step_dx, 0.0)

    left_gap, right_gap, node_box = _edge_gaps()
    assert left_gap >= 0.0 and right_gap >= 0.0 and min(left_gap, right_gap) <= 150.0, (
        f"Target node must sit on-screen within 150px of a viewport edge before testing clamping: "
        f"box={node_box}, left_gap={left_gap:.1f}, right_gap={right_gap:.1f}, vp={vp}"
    )

    slices = _open_pie_menu(page, anita.name)
    for label, sl in slices.items():
        box = sl.bounding_box()
        assert box is not None, f"Edge-clamped pie slice {label!r} missing bounding box."
        _assert_box_within_viewport(page, box)

    driver.assert_healthy(check_overflow=True)


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.mobile
@pytest.mark.visual
def test_f14_t2_mobile_tap_opens_and_selects_pie_slice_no_overflow(
    app_session: Callable[..., AppDriver],
) -> None:
    """Mobile 375x812 touch tap opens pie menu within viewport bounds and navigates cleanly on slice tap."""
    driver = app_session("leader", viewport="mobile")
    page = driver.page
    anita = get_persona("ibo")
    maria = get_persona("leader")

    _open_mindmap_ready(driver)

    # Pick Anita if currently inside mobile viewport, otherwise Maria (root node centered on load)
    target_persona = anita
    anita_node = _team_node(page, anita.name)
    abox = anita_node.bounding_box()
    if abox is None or abox["x"] < 0 or abox["x"] + abox["width"] > 375 or abox["y"] < 40 or abox["y"] > 740:
        target_persona = maria

    slices = _open_pie_menu(page, target_persona.name, tap=True)
    for label, sl in slices.items():
        box = sl.bounding_box()
        assert box is not None, f"Mobile pie slice {label!r} missing bounding box."
        _assert_box_within_viewport(page, box)

    driver.assert_healthy(check_overflow=True)

    slices["Profile"].tap()
    page.wait_for_url(
        lambda u: urlsplit(u).path.rstrip("/") == f"/people/{target_persona.person_id}",
        timeout=10_000,
    )
    driver.wait_app_ready()
    driver.assert_healthy(check_overflow=True)


@pytest.mark.tier2
@pytest.mark.feature("F14")
def test_f14_t2_non_team_prospect_node_handles_inapplicable_slices_gracefully(
    app_session: Callable[..., AppDriver],
) -> None:
    """Enabling 'Include prospects' and clicking a prospect/candidate node guards inapplicable pipeline slices."""
    driver = app_session("leader")
    page = driver.page
    main = _main(page)
    beau = get_persona("candidate")  # person_id = "20" (prospect / candidate)

    _open_mindmap_ready(driver)

    # Toggle 'Include prospects' switch ON
    prospects_toggle = main.get_by_label(re.compile(r"include\s+prospects", re.IGNORECASE)).or_(
        main.get_by_role("switch", name=re.compile(r"prospects", re.IGNORECASE))
    )
    if prospects_toggle.count() == 0 or not prospects_toggle.first.is_visible():
        more_btn = main.get_by_role("button", name=re.compile(r"more\s+map\s+actions|more\s+actions", re.IGNORECASE))
        if more_btn.count() > 0 and more_btn.first.is_visible():
            more_btn.first.click()
            prospects_toggle = page.get_by_role("menuitemcheckbox", name=re.compile(r"prospects", re.IGNORECASE)).or_(
                page.get_by_label(re.compile(r"include\s+prospects", re.IGNORECASE))
            )
    prospects_toggle.first.wait_for(state="visible", timeout=8_000)
    prospects_toggle.first.click()
    page.wait_for_timeout(250)

    _expand_all_nodes(page)

    # Find Beau Foster ("20") or Carlos Rivera ("9") on the map
    target_name, target_id = beau.name, beau.person_id
    prospect_node = main.get_by_role("group", name=re.compile(rf"^{re.escape(target_name)}\b"))
    if prospect_node.count() == 0 or not prospect_node.first.is_visible():
        target_name, target_id = "Carlos Rivera", "9"
        prospect_node = main.get_by_role("group", name=re.compile(rf"^{re.escape(target_name)}\b"))
    prospect_node.first.wait_for(state="visible", timeout=10_000)

    _ensure_node_in_canvas_view(page, prospect_node.first)
    _click_node_body(prospect_node.first)
    page.wait_for_timeout(250)

    # Either clicking a prospect navigates straight to /people/<id> OR opens pie menu with Profile active
    # and inapplicable Customer/Recruiting pipeline slices omitted or disabled.
    if _url_path(page) == f"/people/{target_id}":
        driver.wait_app_ready()
        assert target_name in _main(page).inner_text()
    else:
        for pipe_label in ("Customer pipeline", "Recruiting pipeline"):
            sl = _pie_slice(page, pipe_label)
            if sl.count() > 0 and sl.is_visible():
                assert sl.is_disabled() or sl.get_attribute("aria-disabled") == "true", (
                    f"Inapplicable slice {pipe_label!r} should be disabled or hidden for prospect {target_name!r}."
                )

        profile_slice = _pie_slice(page, "Profile")
        profile_slice.wait_for(state="visible", timeout=6_000)
        profile_slice.click()
        page.wait_for_url(lambda u: urlsplit(u).path.rstrip("/") == f"/people/{target_id}", timeout=10_000)
        driver.wait_app_ready()
        assert target_name in _main(page).inner_text()

    driver.assert_healthy()
