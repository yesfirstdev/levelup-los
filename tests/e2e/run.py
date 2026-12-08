#!/usr/bin/env python3
"""Zero-install CLI runner for the opaque-box 4-tier E2E test suite.

Bridges pyenv Python 3.12 (Playwright) and pipx pytest 9.2.0 seamlessly without
installing packages or leaving bytecode/cache files in the repository.
"""

from __future__ import annotations

import glob
import os
import sys

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


def _ensure_toolchain_on_path() -> None:
    """Bridge pipx pytest and pyenv Playwright site-packages into ``sys.path``."""
    try:
        import pytest  # noqa: F401
    except ImportError:
        pytest_candidates = [
            "/opt/pipx/venvs/pytest/lib/python3.12/site-packages",
            *sorted(glob.glob("/opt/pipx/venvs/pytest/lib/python*/site-packages")),
        ]
        for path in pytest_candidates:
            if os.path.isdir(path) and path not in sys.path:
                sys.path.append(path)
                break

    try:
        import playwright  # noqa: F401
    except ImportError:
        ver = f"{sys.version_info.major}.{sys.version_info.minor}"
        pw_candidates = sorted(
            glob.glob(f"/opt/pyenv/versions/{ver}.*/lib/python{ver}/site-packages"),
            reverse=True,
        )
        for path in pw_candidates:
            if os.path.isdir(path) and path not in sys.path:
                sys.path.append(path)
                break


_ensure_toolchain_on_path()

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

E2E_DIR = Path(__file__).resolve().parent
PYTEST_INI = E2E_DIR / "pytest.ini"
if str(E2E_DIR) not in sys.path:
    sys.path.insert(0, str(E2E_DIR))

from helpers.config import (
    FEATURE_CODES,
    VALID_FEATURE_CODES,
    extract_feature_codes,
)

VALID_FEATURE_SET: frozenset[str] = VALID_FEATURE_CODES

TIER_MARKER_MAP: dict[str, str] = {
    "1": "tier1 and not infra",
    "2": "tier2 and not infra",
    "3": "tier3 and not infra",
    "4": "tier4 and not infra",
    "infra": "infra",
    "all": "(tier1 or tier2 or tier3 or tier4) and not infra",
}

THRESHOLDS: dict[str, int] = {
    "tier1_per_feature": 5,
    "tier1_total": 90,
    "tier2_per_feature": 5,
    "tier2_total": 90,
    "tier3_total": 25,
    "tier4_total": 10,
}

_PYTEST_VALUE_FLAGS: frozenset[str] = frozenset(
    {
        "-k",
        "-m",
        "-c",
        "-o",
        "-p",
        "-r",
        "-W",
        "-n",
        "--rootdir",
        "--confcutdir",
        "--basetemp",
        "--junitxml",
        "--junit-prefix",
        "--log-file",
        "--log-level",
        "--log-format",
        "--log-date-format",
        "--log-cli-level",
        "--log-cli-format",
        "--log-cli-date-format",
        "--log-file-level",
        "--log-file-format",
        "--log-file-date-format",
        "--durations",
        "--durations-min",
        "--maxfail",
        "--tb",
        "--capture",
        "--show-capture",
        "--color",
        "--code-highlight",
        "--verbosity",
        "--override-ini",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--import-mode",
        "--assert",
        "--lfnf",
        "--pythonwarnings",
        "--e2e-mode",
        "--e2e-base-url",
        "--e2e-supabase-url",
        "--e2e-supabase-anon-key",
        "--e2e-agent-url",
        "--e2e-chrome-path",
        "--e2e-feature",
        "--e2e-slow-mo",
    }
)


def parse_feature_args(raw_values: Sequence[str] | None) -> list[str]:
    """Parse and strictly validate ``--feature`` values against ``F1``..``F18``."""
    parsed: list[str] = []
    seen: set[str] = set()
    for raw in raw_values or ():
        if not raw or not raw.strip():
            raise ValueError("Invalid empty --feature value. Expected one of F1..F18.")
        for part in raw.split(","):
            code = part.strip().upper()
            if not code:
                raise ValueError(
                    f"Invalid empty feature segment in --feature {raw!r}. Expected F1..F18."
                )
            if code not in VALID_FEATURE_SET:
                raise ValueError(
                    f"Invalid feature code {code!r}. Expected one of F1..F18."
                )
            if code not in seen:
                seen.add(code)
                parsed.append(code)
    return parsed


def validate_summary_thresholds(
    tier_counts: Mapping[str, int],
    feature_tier_counts: Mapping[str, Mapping[str, int]],
) -> list[str]:
    """Validate collected test counts against SCOPE.md 4-tier coverage thresholds.

    Returns a list of human-readable violation strings (empty list means PASS).
    """
    violations: list[str] = []

    t1_total = int(tier_counts.get("tier1", 0))
    t2_total = int(tier_counts.get("tier2", 0))
    t3_total = int(tier_counts.get("tier3", 0))
    t4_total = int(tier_counts.get("tier4", 0))

    if t1_total < THRESHOLDS["tier1_total"]:
        violations.append(
            f"Tier 1 total count {t1_total} < required minimum {THRESHOLDS['tier1_total']}"
        )
    if t2_total < THRESHOLDS["tier2_total"]:
        violations.append(
            f"Tier 2 total count {t2_total} < required minimum {THRESHOLDS['tier2_total']}"
        )
    if t3_total < THRESHOLDS["tier3_total"]:
        violations.append(
            f"Tier 3 total count {t3_total} < required minimum {THRESHOLDS['tier3_total']}"
        )
    if t4_total < THRESHOLDS["tier4_total"]:
        violations.append(
            f"Tier 4 total count {t4_total} < required minimum {THRESHOLDS['tier4_total']}"
        )

    for code in FEATURE_CODES:
        counts = feature_tier_counts.get(code, {})
        f_t1 = int(counts.get("tier1", 0))
        f_t2 = int(counts.get("tier2", 0))
        if f_t1 < THRESHOLDS["tier1_per_feature"]:
            violations.append(
                f"Feature {code} Tier 1 count {f_t1} < required minimum {THRESHOLDS['tier1_per_feature']}"
            )
        if f_t2 < THRESHOLDS["tier2_per_feature"]:
            violations.append(
                f"Feature {code} Tier 2 count {f_t2} < required minimum {THRESHOLDS['tier2_per_feature']}"
            )

    return violations


class _CollectionRecorder:
    """Pytest plugin recording final post-filter collected items and tier/feature counts."""

    def __init__(self) -> None:
        self.items: list[Any] = []
        self.tier_counts: dict[str, int] = {
            "tier1": 0,
            "tier2": 0,
            "tier3": 0,
            "tier4": 0,
            "infra": 0,
        }
        self.feature_tier_counts: dict[str, dict[str, int]] = {
            code: {"tier1": 0, "tier2": 0, "tier3": 0, "tier4": 0, "infra": 0, "total": 0}
            for code in FEATURE_CODES
        }

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.items = list(session.items)
        for item in self.items:
            tiers = [
                tier
                for tier in ("tier1", "tier2", "tier3", "tier4", "infra")
                if item.get_closest_marker(tier) is not None
            ]
            for tier in tiers:
                self.tier_counts[tier] += 1

            features: set[str] = set()
            for mark in item.iter_markers("feature"):
                try:
                    features.update(extract_feature_codes(mark, nodeid=item.nodeid))
                except ValueError:
                    pass
            for code in features:
                bucket = self.feature_tier_counts[code]
                bucket["total"] += 1
                for tier in tiers:
                    bucket[tier] += 1


def format_summary_table(
    recorder: _CollectionRecorder,
    *,
    tier: str,
    mode: str,
    features: Sequence[str],
) -> str:
    """Format a clear per-tier and per-feature F1..F18 collection breakdown table."""
    lines: list[str] = []
    feature_label = ",".join(features) if features else "ALL (F1..F18)"
    lines.append("")
    lines.append("=" * 68)
    lines.append(
        f"E2E Collection Summary | tier={tier} | mode={mode} | features={feature_label}"
    )
    lines.append("=" * 68)
    lines.append(f"Total collected tests: {len(recorder.items)}")
    lines.append(
        "Tier counts: "
        f"tier1={recorder.tier_counts['tier1']}  "
        f"tier2={recorder.tier_counts['tier2']}  "
        f"tier3={recorder.tier_counts['tier3']}  "
        f"tier4={recorder.tier_counts['tier4']}  "
        f"infra={recorder.tier_counts['infra']}"
    )
    lines.append("-" * 68)
    lines.append(f"{'Feature':<8} {'Tier1':>7} {'Tier2':>7} {'Tier3':>7} {'Tier4':>7} {'Total':>7}")
    lines.append("-" * 68)
    for code in FEATURE_CODES:
        row = recorder.feature_tier_counts[code]
        lines.append(
            f"{code:<8} {row['tier1']:>7} {row['tier2']:>7} {row['tier3']:>7} "
            f"{row['tier4']:>7} {row['total']:>7}"
        )
    lines.append("=" * 68)
    return "\n".join(lines)


def _extract_user_marker_expr(extra_args: list[str]) -> tuple[list[str], list[str]]:
    """Extract all ``-m <expr>`` flags from extra pytest args so ``--tier`` composes safely."""
    remaining: list[str] = []
    user_exprs: list[str] = []
    idx = 0
    while idx < len(extra_args):
        arg = extra_args[idx]
        if arg == "--":
            remaining.extend(extra_args[idx:])
            break
        if arg == "-m" and idx + 1 < len(extra_args):
            expr = extra_args[idx + 1].strip()
            if expr:
                user_exprs.append(expr)
            idx += 2
            continue
        if arg.startswith("-m") and len(arg) > 2:
            expr = arg[2:].strip()
            if expr:
                user_exprs.append(expr)
            idx += 1
            continue
        remaining.append(arg)
        idx += 1
    return user_exprs, remaining


def _looks_like_test_target(token: str) -> bool:
    """Return True when a positional token looks like a pytest path or nodeid target."""
    if not token:
        return False
    if "::" in token:
        return True
    base = token.split("::", 1)[0]
    p = Path(base)
    if p.exists() or (E2E_DIR / base).exists():
        return True
    return base.endswith(".py")


def _extract_explicit_targets(extra_args: Sequence[str]) -> list[str]:
    """Return any explicit test file/directory/nodeid targets in forwarded pytest args."""
    targets: list[str] = []
    skip_next = False
    after_double_dash = False
    for arg in extra_args:
        if after_double_dash:
            targets.append(arg)
            continue
        if skip_next:
            skip_next = False
            continue
        if arg == "--":
            after_double_dash = True
            continue
        if arg in _PYTEST_VALUE_FLAGS:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        if _looks_like_test_target(arg):
            targets.append(arg)
    return targets


def _has_explicit_test_target(extra_args: Sequence[str]) -> bool:
    """Detect whether the caller forwarded an explicit test file/nodeid target."""
    return bool(_extract_explicit_targets(extra_args))


def _target_inside_e2e_dir(target: str) -> bool:
    """Return True if a pytest path/nodeid target resolves inside ``tests/e2e``."""
    raw_path = target.split("::", 1)[0]
    if not raw_path:
        return False
    try:
        e2e_resolved = E2E_DIR.resolve()
        candidate = Path(raw_path).resolve()
        return candidate == e2e_resolved or e2e_resolved in candidate.parents
    except OSError:
        return False


def _has_explicit_conftest_plugin(extra_args: Sequence[str]) -> bool:
    """Return True if the caller already passed ``-p conftest`` in forwarded pytest args."""
    for idx, arg in enumerate(extra_args):
        if arg == "-p" and idx + 1 < len(extra_args) and extra_args[idx + 1] == "conftest":
            return True
        if arg == "-pconftest":
            return True
    return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tests/e2e/run.py",
        description="Opaque-box 4-tier E2E test runner (Playwright + headless Chrome).",
    )
    parser.add_argument(
        "--tier",
        choices=("1", "2", "3", "4", "all", "infra"),
        default="all",
        help="Test tier to execute (default: all -> tier1..tier4, excludes infra).",
    )
    parser.add_argument(
        "--mode",
        choices=("local", "supabase"),
        default=None,
        help="Target data source mode (default: E2E_MODE or 'supabase').",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Web app base URL (default: E2E_BASE_URL or http://127.0.0.1:5173).",
    )
    parser.add_argument(
        "--supabase-url",
        default=None,
        help="Supabase gateway URL (default: E2E_SUPABASE_URL/VITE_SUPABASE_URL/.env.local or http://127.0.0.1:54321).",
    )
    parser.add_argument(
        "--supabase-anon-key",
        default=None,
        help="Optional public Supabase anon key (never service_role).",
    )
    parser.add_argument(
        "--agent-url",
        default=None,
        help="Agent Connector base URL (default: E2E_AGENT_URL or <supabase-url>/functions/v1/agent).",
    )
    parser.add_argument(
        "--chrome-path",
        default=None,
        help="Chrome executable path (default: E2E_CHROME_PATH or /usr/bin/google-chrome-stable).",
    )
    parser.add_argument(
        "--feature",
        action="append",
        default=[],
        help="Filter by feature code F1..F18 (repeatable or comma-separated).",
    )
    parser.add_argument(
        "--collect-only",
        action="store_true",
        default=False,
        help="Collect matching tests without executing them.",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        default=False,
        help="Collect tests and print per-tier and per-feature F1..F18 counts table.",
    )
    parser.add_argument(
        "--check-thresholds",
        action="store_true",
        default=False,
        help="Enforce SCOPE.md 4-tier coverage thresholds (T1>=5/feat & >=90, T2>=5/feat & >=90, T3>=25, T4>=10).",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        default=False,
        help="Run Chrome headed instead of headless.",
    )
    parser.add_argument(
        "--slow-mo",
        type=int,
        default=None,
        help="Playwright slow_mo delay in milliseconds (default: E2E_SLOW_MO or 0).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args, extra_args = parser.parse_known_args(list(argv) if argv is not None else None)

    try:
        features = parse_feature_args(args.feature)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    user_marker_exprs, forwarded_args = _extract_user_marker_expr(extra_args)
    tier_expr = TIER_MARKER_MAP[args.tier]
    if user_marker_exprs:
        parts = [f"({tier_expr})", *(f"({expr})" for expr in user_marker_exprs)]
        marker_expr = " and ".join(parts)
    else:
        marker_expr = tier_expr

    effective_mode = (
        args.mode
        or (os.environ.get("E2E_MODE") or "").strip().lower()
        or "supabase"
    )

    pytest_args: list[str] = [
        "-c",
        str(PYTEST_INI),
        "-m",
        marker_expr,
    ]
    if args.mode is not None:
        pytest_args.extend(["--e2e-mode", args.mode])
    if args.base_url is not None:
        pytest_args.extend(["--e2e-base-url", args.base_url])
    if args.supabase_url is not None:
        pytest_args.extend(["--e2e-supabase-url", args.supabase_url])
    if args.supabase_anon_key is not None:
        pytest_args.extend(["--e2e-supabase-anon-key", args.supabase_anon_key])
    if args.agent_url is not None:
        pytest_args.extend(["--e2e-agent-url", args.agent_url])
    if args.chrome_path is not None:
        pytest_args.extend(["--e2e-chrome-path", args.chrome_path])
    for code in features:
        pytest_args.extend(["--e2e-feature", code])
    if args.headed:
        pytest_args.append("--e2e-headed")
    if args.slow_mo is not None:
        pytest_args.extend(["--e2e-slow-mo", str(args.slow_mo)])

    if args.collect_only or args.summary:
        if "--collect-only" not in forwarded_args:
            pytest_args.append("--collect-only")
        if args.summary and not any(
            flag in forwarded_args for flag in ("-v", "-vv", "--verbose", "-q", "--quiet")
        ):
            pytest_args.append("-q")

    pytest_args.extend(forwarded_args)
    explicit_targets = _extract_explicit_targets(forwarded_args)
    plugins: list[Any] = []
    recorder = _CollectionRecorder()
    plugins.append(recorder)

    if not explicit_targets:
        pytest_args.append(str(E2E_DIR))
    elif not any(_target_inside_e2e_dir(t) for t in explicit_targets) and not _has_explicit_conftest_plugin(
        forwarded_args
    ):
        import conftest as e2e_conftest

        plugins.append(e2e_conftest)

    rc = int(pytest.main(pytest_args, plugins=plugins))

    # Preserve non-zero pytest errors (e.g., 2=collection/syntax/strict-marker, 3=internal, 4=usage)
    if rc not in (
        int(pytest.ExitCode.OK),
        int(pytest.ExitCode.TESTS_FAILED),
        int(pytest.ExitCode.NO_TESTS_COLLECTED),
    ):
        return rc

    if args.summary:
        print(
            format_summary_table(
                recorder,
                tier=args.tier,
                mode=effective_mode,
                features=features,
            )
        )

    # Zero-test non-zero exit guard (never allow silent empty passes)
    if rc in (int(pytest.ExitCode.OK), int(pytest.ExitCode.NO_TESTS_COLLECTED)) and (
        rc == int(pytest.ExitCode.NO_TESTS_COLLECTED) or len(recorder.items) == 0
    ):
        print(
            f"ERROR: 0 tests collected for selection (tier={args.tier}, mode={effective_mode}, "
            f"features={','.join(features) if features else 'ALL'}).",
            file=sys.stderr,
        )
        return int(pytest.ExitCode.NO_TESTS_COLLECTED)

    should_check_thresholds = bool(args.check_thresholds) or (
        bool(args.summary)
        and args.tier == "all"
        and not features
        and effective_mode == "supabase"
    )
    if should_check_thresholds:
        violations = validate_summary_thresholds(
            recorder.tier_counts,
            recorder.feature_tier_counts,
        )
        if violations:
            print("ERROR: E2E coverage thresholds NOT met:", file=sys.stderr)
            for item in violations:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print("Threshold check: PASS (all Tier 1..4 and F1..F18 minimums met).")

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
