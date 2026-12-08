"""DOM audit helpers for ``<Sensitive kind="...">`` (``data-sensitive``) PII redaction."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Page

SENSITIVE_ATTR = "data-sensitive"

SENSITIVE_KINDS: frozenset[str] = frozenset(
    {
        "name",
        "phone",
        "email",
        "address",
        "id-number",
        "note",
        "message",
        "photo",
    }
)

ALWAYS_SENSITIVE_SELECTOR = (
    "[data-sonner-toast] [data-title], [data-sonner-toast] [data-description]"
)


@dataclass(frozen=True)
class SensitiveAuditResult:
    """Result of auditing ``data-sensitive`` markers and raw PII leaks in a DOM subtree."""

    counts_by_kind: dict[str, int]
    invalid_kinds: list[str]
    unmarked_leaks: list[str]
    leak_details: list[dict[str, Any]] = field(default_factory=list)


def audit_sensitive_dom(
    page: Page,
    *,
    forbidden_raw_values: Sequence[str] = (),
    root_selector: str = "body",
) -> SensitiveAuditResult:
    """Inspect ``[data-sensitive]`` attributes and scan uncovered DOM nodes for raw values."""
    if isinstance(forbidden_raw_values, (str, bytes)):
        raise TypeError(
            "forbidden_raw_values must be a sequence of strings (e.g. ['Maria Reyes']), "
            "not a bare str/bytes."
        )
    normalized_forbidden = [
        val.strip() for val in forbidden_raw_values if isinstance(val, str) and val.strip()
    ]

    raw = page.evaluate(
        """({ rootSelector, validKinds, alwaysSelector, forbiddenValues }) => {
            const root = document.querySelector(rootSelector);
            if (!root) {
                return { rootMissing: true };
            }
            const validSet = new Set(validKinds);
            const countsByKind = {};
            for (const k of validKinds) countsByKind[k] = 0;
            const invalidKinds = [];
            const leakDetails = [];

            const norm = (s) => String(s || "").replace(/\\s+/g, " ").trim().toLowerCase();
            const normalizedTargets = forbiddenValues
                .map((orig) => ({ orig, norm: norm(orig) }))
                .filter((item) => item.norm.length > 0);

            const hasNonZeroRect = (node) => {
                const rects = Array.from(node.getClientRects());
                if (rects.some((r) => r.width > 0 && r.height > 0)) return true;
                const br = node.getBoundingClientRect();
                return br.width > 0 && br.height > 0;
            };

            const textNodeHasNonZeroRect = (textNode) => {
                if (!textNode || textNode.nodeType !== Node.TEXT_NODE) return false;
                if (!(textNode.nodeValue || "").trim()) return false;
                try {
                    const range = document.createRange();
                    range.selectNodeContents(textNode);
                    if (Array.from(range.getClientRects()).some((r) => r.width > 0 && r.height > 0)) {
                        return true;
                    }
                    const br = range.getBoundingClientRect();
                    return br.width > 0 && br.height > 0;
                } catch (_) {
                    return false;
                }
            };

            const isSubtreeClippedZero = (el, style) => {
                if (style.display === "contents") return false;
                const clipped = (
                    style.overflow === "hidden" ||
                    style.overflow === "clip" ||
                    style.overflowX === "hidden" ||
                    style.overflowX === "clip" ||
                    style.overflowY === "hidden" ||
                    style.overflowY === "clip"
                );
                if (!clipped) return false;
                return !hasNonZeroRect(el);
            };

            const hasPrunedAncestor = (el) => {
                let cur = el ? el.parentElement : null;
                while (cur && cur.nodeType === Node.ELEMENT_NODE) {
                    if (cur.hasAttribute("hidden")) return true;
                    const s = window.getComputedStyle(cur);
                    if (s.display === "none" || s.opacity === "0") return true;
                    if (isSubtreeClippedZero(cur, s)) return true;
                    cur = cur.parentElement;
                }
                return false;
            };

            const isVisible = (el) => {
                if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
                const ownStyle = window.getComputedStyle(el);
                if (
                    ownStyle.display === "none" ||
                    ownStyle.visibility === "hidden" ||
                    ownStyle.visibility === "collapse" ||
                    ownStyle.opacity === "0"
                ) {
                    return false;
                }
                let cur = el;
                while (cur && cur.nodeType === Node.ELEMENT_NODE) {
                    if (cur.hasAttribute("hidden")) return false;
                    const s = cur === el ? ownStyle : window.getComputedStyle(cur);
                    if (s.display === "none" || s.opacity === "0") {
                        return false;
                    }
                    if (cur !== el && isSubtreeClippedZero(cur, s)) {
                        return false;
                    }
                    cur = cur.parentElement;
                }
                if (ownStyle.display === "contents") {
                    for (const child of el.children) {
                        if (isVisible(child)) return true;
                    }
                    if (ownStyle.visibility !== "hidden" && ownStyle.visibility !== "collapse") {
                        for (const node of el.childNodes) {
                            if (node.nodeType === Node.TEXT_NODE && textNodeHasNonZeroRect(node)) {
                                return true;
                            }
                        }
                    }
                    return false;
                }
                return hasNonZeroRect(el);
            };

            const isCovered = (el) => {
                if (!el || typeof el.closest !== "function") return false;
                if (el.closest(alwaysSelector)) return true;
                let cur = el;
                while (cur && cur.nodeType === Node.ELEMENT_NODE) {
                    if (cur.hasAttribute("data-sensitive")) {
                        const kind = (cur.getAttribute("data-sensitive") || "").trim();
                        if (validSet.has(kind)) return true;
                    }
                    cur = cur.parentElement;
                }
                return false;
            };

            const queryIncludingRoot = (selector) => {
                const list = Array.from(root.querySelectorAll(selector));
                if (typeof root.matches === "function" && root.matches(selector)) {
                    list.unshift(root);
                }
                return list;
            };

            const collectSensitiveElements = () => queryIncludingRoot("[data-sensitive]");

            for (const el of collectSensitiveElements()) {
                const kind = (el.getAttribute("data-sensitive") || "").trim();
                if (!validSet.has(kind)) {
                    invalidKinds.push(kind || "<empty>");
                    continue;
                }
                if (isVisible(el)) {
                    countsByKind[kind] = (countsByKind[kind] || 0) + 1;
                }
            }

            if (normalizedTargets.length > 0) {
                const seen = new Set();
                const recordLeak = (targetOrig, source, el, snippet) => {
                    const tag = el && el.tagName ? el.tagName.toLowerCase() : "unknown";
                    const id = el && el.id ? `#${el.id}` : "";
                    const cls = el && typeof el.className === "string"
                        ? el.className.trim().split(/\\s+/).filter(Boolean).slice(0, 2).join(".")
                        : "";
                    const cleanSnippet = String(snippet || "").replace(/\\s+/g, " ").trim().slice(0, 120);
                    const key = `${source}|${targetOrig}|${tag}${id}|${cleanSnippet}`;
                    if (seen.has(key)) return;
                    seen.add(key);
                    leakDetails.push({
                        value: targetOrig,
                        source,
                        tag: `${tag}${id}${cls ? "." + cls : ""}`,
                        snippet: cleanSnippet,
                    });
                };

                const checkString = (text, source, el) => {
                    const normalizedText = norm(text);
                    if (!normalizedText) return;
                    for (const target of normalizedTargets) {
                        if (normalizedText.includes(target.norm)) {
                            recordLeak(target.orig, source, el, text);
                        }
                    }
                };

                // 1. Visible text streams (catches single, adjacent React, and inline-split text nodes
                //    without joining text across separate block elements or covered [data-sensitive] subtrees)
                const skipTextTags = new Set([
                    "SCRIPT", "STYLE", "TITLE", "NOSCRIPT", "TEMPLATE",
                    "TEXTAREA", "SELECT", "OPTION", "SVG", "INPUT",
                ]);
                const isInlineDisplay = (display) => (
                    display === "inline" ||
                    display === "inline-block" ||
                    display === "inline-flex" ||
                    display === "inline-grid" ||
                    display === "contents" ||
                    display.startsWith("ruby")
                );
                const isSubtreePruned = (el, style) => {
                    if (el.hasAttribute("hidden")) return true;
                    if (style.display === "none" || style.opacity === "0") return true;
                    if (isSubtreeClippedZero(el, style)) return true;
                    return false;
                };
                const flushBuf = (buf) => {
                    if (buf && buf.text) {
                        checkString(buf.text, "text", buf.anchor);
                        buf.text = "";
                        buf.anchor = null;
                    }
                };

                const walkTextTree = (el, parentBuf, isRoot) => {
                    const tag = el.tagName ? el.tagName.toUpperCase() : "";
                    if (tag === "BR") {
                        flushBuf(parentBuf);
                        return;
                    }
                    if (skipTextTags.has(tag) || isCovered(el)) {
                        flushBuf(parentBuf);
                        return;
                    }
                    const style = window.getComputedStyle(el);
                    if (isSubtreePruned(el, style)) {
                        return;
                    }

                    const createsOwnBlock = isRoot || !isInlineDisplay(style.display);
                    let activeBuf = parentBuf;
                    if (createsOwnBlock) {
                        flushBuf(parentBuf);
                        activeBuf = { text: "", anchor: null };
                    }

                    const ownHidden = (
                        style.visibility === "hidden" || style.visibility === "collapse"
                    );
                    if (ownHidden && !createsOwnBlock) {
                        flushBuf(activeBuf);
                    }

                    for (const child of el.childNodes) {
                        if (child.nodeType === Node.TEXT_NODE) {
                            if (!ownHidden) {
                                const val = child.nodeValue || "";
                                if (val) {
                                    if (val.trim()) {
                                        if (textNodeHasNonZeroRect(child)) {
                                            if (!activeBuf.anchor) {
                                                activeBuf.anchor = el;
                                            }
                                            activeBuf.text += val;
                                        }
                                    } else if (activeBuf.text) {
                                        activeBuf.text += val;
                                    }
                                }
                            }
                        } else if (child.nodeType === Node.ELEMENT_NODE) {
                            walkTextTree(child, activeBuf, false);
                        }
                    }

                    if (createsOwnBlock) {
                        flushBuf(activeBuf);
                    }
                };

                if (!hasPrunedAncestor(root)) {
                    walkTextTree(root, null, true);
                }

                // 2. Visible text, button, submit inputs and textareas (including root itself)
                const nonTextTypes = new Set([
                    "checkbox", "radio", "range", "file", "color",
                    "reset", "image", "hidden",
                ]);
                for (const el of queryIncludingRoot("input, textarea")) {
                    const tag = el.tagName.toUpperCase();
                    if (tag === "INPUT") {
                        const inputType = (el.getAttribute("type") || "text").toLowerCase();
                        if (nonTextTypes.has(inputType)) continue;
                    }
                    if (!isVisible(el) || isCovered(el)) continue;
                    checkString(el.value || "", "input.value", el);
                    const placeholder = el.getAttribute("placeholder") || "";
                    if (placeholder) {
                        checkString(placeholder, "input.placeholder", el);
                    }
                }

                // 3. Visible select elements (currently selected option text, including root itself)
                for (const sel of queryIncludingRoot("select")) {
                    if (!isVisible(sel) || isCovered(sel)) continue;
                    const selected = sel.selectedOptions && sel.selectedOptions.length > 0
                        ? Array.from(sel.selectedOptions)
                        : (sel.selectedIndex >= 0 && sel.options[sel.selectedIndex]
                            ? [sel.options[sel.selectedIndex]]
                            : []);
                    for (const opt of selected) {
                        checkString(opt.textContent || "", "select", sel);
                    }
                }

                // 4. Visible SVG text/tspan nodes (split uncovered visible descendant text into
                //    contiguous segments so covered/pruned/hidden tspans never glue surrounding text)
                const collectUncoveredSvgText = (svgEl) => {
                    const segments = [];
                    let buf = "";
                    const flush = () => {
                        if (buf) {
                            segments.push(buf);
                            buf = "";
                        }
                    };
                    const walkSvg = (node, parentEl) => {
                        if (node.nodeType === Node.TEXT_NODE) {
                            if (parentEl && isVisible(parentEl) && !isCovered(parentEl)) {
                                buf += node.nodeValue || "";
                            } else if ((node.nodeValue || "").trim()) {
                                flush();
                            }
                            return;
                        }
                        if (node.nodeType !== Node.ELEMENT_NODE) return;
                        if (isCovered(node)) {
                            flush();
                            return;
                        }
                        const s = window.getComputedStyle(node);
                        if (isSubtreePruned(node, s)) {
                            flush();
                            return;
                        }
                        const ownHidden = s.visibility === "hidden" || s.visibility === "collapse";
                        if (ownHidden) {
                            flush();
                        }
                        for (const child of node.childNodes) {
                            walkSvg(child, node);
                        }
                        if (ownHidden) {
                            flush();
                        }
                    };
                    if (!isCovered(svgEl)) {
                        const s = window.getComputedStyle(svgEl);
                        if (!isSubtreePruned(svgEl, s)) {
                            for (const child of svgEl.childNodes) {
                                walkSvg(child, svgEl);
                            }
                        }
                    }
                    flush();
                    return segments;
                };

                const svgNodes = queryIncludingRoot("svg text");
                if (typeof root.matches === "function" && root.matches("svg tspan")) {
                    svgNodes.unshift(root);
                }
                for (const svgText of svgNodes) {
                    if (isCovered(svgText)) continue;
                    for (const seg of collectUncoveredSvgText(svgText)) {
                        checkString(seg, "svg", svgText);
                    }
                }
            }

            return {
                rootMissing: false,
                countsByKind,
                invalidKinds,
                leakDetails,
            };
        }""",
        {
            "rootSelector": root_selector,
            "validKinds": sorted(SENSITIVE_KINDS),
            "alwaysSelector": ALWAYS_SENSITIVE_SELECTOR,
            "forbiddenValues": normalized_forbidden,
        },
    )

    if raw.get("rootMissing"):
        raise AssertionError(f"Sensitive DOM audit root selector not found: {root_selector!r}")

    leak_details: list[dict[str, Any]] = list(raw["leakDetails"])
    unmarked_leaks = [
        f"[{d['source']}] value={d['value']!r} in <{d['tag']}> snippet={d['snippet']!r}"
        for d in leak_details
    ]

    return SensitiveAuditResult(
        counts_by_kind=dict(raw["countsByKind"]),
        invalid_kinds=list(raw["invalidKinds"]),
        unmarked_leaks=unmarked_leaks,
        leak_details=leak_details,
    )


def assert_sensitive_redaction(
    page: Page,
    expected_kinds: Sequence[str],
    *,
    forbidden_raw_values: Sequence[str] = (),
    root_selector: str = "body",
) -> SensitiveAuditResult:
    """Verify required ``data-sensitive`` kinds exist, no invalid kinds exist, and no PII leaks."""
    if isinstance(expected_kinds, (str, bytes)):
        raise TypeError(
            "expected_kinds must be a sequence of sensitive kind strings (e.g. ['name']), "
            "not a bare str/bytes."
        )
    if isinstance(forbidden_raw_values, (str, bytes)):
        raise TypeError(
            "forbidden_raw_values must be a sequence of strings (e.g. ['Maria Reyes']), "
            "not a bare str/bytes."
        )

    unknown_expected = [kind for kind in expected_kinds if kind not in SENSITIVE_KINDS]
    if unknown_expected:
        raise ValueError(
            f"Unknown expected sensitive kind(s): {unknown_expected!r}. "
            f"Valid kinds: {sorted(SENSITIVE_KINDS)}"
        )

    result = audit_sensitive_dom(
        page,
        forbidden_raw_values=forbidden_raw_values,
        root_selector=root_selector,
    )

    problems: list[str] = []
    if result.invalid_kinds:
        problems.append(
            f"Invalid data-sensitive attribute value(s): {result.invalid_kinds!r} "
            f"(allowed: {sorted(SENSITIVE_KINDS)})"
        )

    missing_kinds = [kind for kind in expected_kinds if result.counts_by_kind.get(kind, 0) < 1]
    if missing_kinds:
        problems.append(
            f"Missing visible [data-sensitive] marker(s) for kind(s): {missing_kinds!r} "
            f"(visible counts={result.counts_by_kind})"
        )

    if result.unmarked_leaks:
        leaks_fmt = "\n".join(f"    - {leak}" for leak in result.unmarked_leaks)
        problems.append(
            f"Unmarked raw PII value(s) found outside [data-sensitive] / Sonner toast ({len(result.unmarked_leaks)}):\n"
            f"{leaks_fmt}"
        )

    if problems:
        raise AssertionError("Sensitive PII redaction check failed:\n" + "\n".join(f"  * {p}" for p in problems))

    return result
