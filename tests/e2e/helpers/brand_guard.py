"""Zero-literal brand-neutrality scanner obeying AGENTS.md.

Contains ZERO hardcoded team or product names and ZERO hardcoded workspace
paths. Non-neutral brand terms are discovered dynamically (read-only) from
repository git refs, ``src/brand/brand.ts`` diffs, ``.github/workflows/pages.yml``,
and optional runtime environment / caller overrides.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from helpers.config import resolve_repo_root

if TYPE_CHECKING:
    from playwright.sync_api import Page

_BRAND_STRING_FIELDS = ("name", "wordmark", "orgLine", "teamName", "slug", "storagePrefix")

_GENERIC_EXCLUSIONS = frozenset(
    {
        "main",
        "master",
        "head",
        "team",
        "app",
        "crm",
        "the",
        "demo",
        "network",
        "marketing",
        "network marketing crm",
        "network crm",
        "network-marketing-crm",
        "nmcrm",
    }
)

_ALLOWED_EMAIL_EXACT_DOMAINS = frozenset(
    {
        "demo.test",
        "example.com",
        "example.org",
        "example.net",
        "localhost",
    }
)

_ALLOWED_EMAIL_SUFFIXES = (".test", ".invalid")

_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,}|localhost))(?![A-Za-z0-9.-])"
)

_SKIP_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".git",
        "node_modules",
        "dist",
    }
)

_BINARY_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".pdf",
        ".zip",
        ".pyc",
        ".pyo",
        ".woff",
        ".woff2",
        ".ttf",
    }
)


def _parse_brand_ts(source: str) -> dict[str, str]:
    """Extract string brand fields from a ``src/brand/brand.ts`` file."""
    parsed: dict[str, str] = {}
    for field in _BRAND_STRING_FIELDS:
        pattern = re.compile(rf"\b{field}\s*:\s*([\"'])((?:\\.|(?!\1).)*)\1")
        match = pattern.search(source)
        if match:
            parsed[field] = match.group(2).strip()
    return parsed


def read_current_brand(repo_root: Path | None = None) -> dict[str, str]:
    """Read the checked-out branch's ``src/brand/brand.ts`` values."""
    root = Path(repo_root) if repo_root is not None else resolve_repo_root()
    brand_file = root / "src" / "brand" / "brand.ts"
    if not brand_file.is_file():
        return {}
    try:
        return _parse_brand_ts(brand_file.read_text(encoding="utf-8"))
    except OSError:
        return {}


def _run_git(root: Path, args: Sequence[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_pages_workflow_branches(root: Path) -> set[str]:
    """Extract brand deploy branch names from ``.github/workflows/pages.yml``."""
    workflow = root / ".github" / "workflows" / "pages.yml"
    if not workflow.is_file():
        return set()
    try:
        text = workflow.read_text(encoding="utf-8")
    except OSError:
        return set()

    found: set[str] = set()
    # Inline form: branches: [a, b]
    for match in re.finditer(r"^\s*branches\s*:\s*\[([^\]]+)\]", text, flags=re.MULTILINE):
        for raw_item in match.group(1).split(","):
            branch = raw_item.strip().strip('"').strip("'")
            if branch and branch.lower() not in _GENERIC_EXCLUSIONS and len(branch) >= 3:
                found.add(branch)

    # Block list form:
    #   branches:
    #     - branch-name
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if re.match(r"^\s*branches\s*:\s*$", line):
            base_indent = len(line) - len(line.lstrip())
            for sub in lines[idx + 1 :]:
                if not sub.strip() or sub.strip().startswith("#"):
                    continue
                sub_indent = len(sub) - len(sub.lstrip())
                if sub_indent <= base_indent:
                    break
                m = re.match(r"^\s*-\s*([^\s#]+)", sub)
                if m:
                    branch = m.group(1).strip().strip('"').strip("'")
                    if branch and branch.lower() not in _GENERIC_EXCLUSIONS and len(branch) >= 3:
                        found.add(branch)
    return found


def _reject_bare_str_iterable(value: object, param_name: str) -> None:
    if isinstance(value, (str, bytes)):
        raise TypeError(
            f"{param_name} must be an iterable of strings (e.g. ['Acme']), not a bare str/bytes."
        )


def discover_forbidden_brand_terms(
    repo_root: Path | None = None,
    *,
    extra_forbidden: Iterable[str] | None = None,
) -> set[str]:
    """Discover non-neutral brand terms read-only from git refs, workflow config, and env.

    Never mutates git state or switches branches, and stores zero literal brand
    strings in source code.
    """
    _reject_bare_str_iterable(extra_forbidden, "extra_forbidden")
    root = Path(repo_root) if repo_root is not None else resolve_repo_root()
    baseline_map = read_current_brand(root)
    baseline_lower = {v.lower() for v in baseline_map.values() if v} | set(_GENERIC_EXCLUSIONS)

    discovered: set[str] = set()

    # 1. Shallow-clone fallback from .github/workflows/pages.yml
    for branch_name in _parse_pages_workflow_branches(root):
        if branch_name.lower() not in baseline_lower:
            discovered.add(branch_name)

    # 2. Read-only inspection of other local and remote git refs
    refs_out = _run_git(
        root,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin"],
    )
    current_branch = (_run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"]) or "").strip()

    if refs_out:
        for ref in (line.strip() for line in refs_out.splitlines() if line.strip()):
            short_name = ref.removeprefix("origin/")
            if short_name in ("HEAD", "main", "master", current_branch) or ref.endswith("/HEAD"):
                continue
            brand_src = _run_git(root, ["show", f"{ref}:src/brand/brand.ts"])
            if not brand_src:
                continue
            ref_brand = _parse_brand_ts(brand_src)
            if not ref_brand:
                continue
            differs = False
            for field in _BRAND_STRING_FIELDS:
                val = ref_brand.get(field, "").strip()
                if not val:
                    continue
                if val.lower() not in baseline_lower and len(val) >= 3:
                    discovered.add(val)
                    differs = True
            if differs and len(short_name) >= 3 and short_name.lower() not in baseline_lower:
                discovered.add(short_name)

    # 3. Runtime environment variable injection
    env_raw = os.environ.get("E2E_FORBIDDEN_BRAND_TERMS", "")
    for item in env_raw.split(","):
        cleaned = item.strip()
        if cleaned:
            discovered.add(cleaned)

    # 4. Caller-supplied extra terms
    if extra_forbidden is not None:
        for item in extra_forbidden:
            cleaned = str(item).strip()
            if cleaned:
                discovered.add(cleaned)

    return discovered


def check_email_domains(text: str, *, path: str = "<memory>") -> list[str]:
    """Ensure every email literal uses only approved test domains (RFC 2606 / AGENTS.md)."""
    leaks: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in _EMAIL_RE.finditer(line):
            email = match.group(1)
            local_part = email.split("@", 1)[0]
            if match.start() > 0 and line[match.start() - 1] == "\\" and local_part in ("n", "r", "t"):
                # Escaped whitespace literal followed by a decorator/handle (e.g. "\n@pytest.mark.foo")
                continue
            domain = match.group(2).lower()
            if domain in _ALLOWED_EMAIL_EXACT_DOMAINS:
                continue
            if any(domain.endswith(suffix) for suffix in _ALLOWED_EMAIL_SUFFIXES):
                continue
            leaks.append(
                f"{path}:{lineno}: disallowed email domain {email!r} "
                f"(allowed: @demo.test, @example.com/.org/.net, @localhost, *.test, *.invalid)"
            )
    return leaks


def find_brand_leaks(
    text: str,
    forbidden_terms: Iterable[str],
    *,
    path: str = "<memory>",
) -> list[str]:
    """Scan ``text`` for any forbidden brand terms using delimiter and CamelCase boundaries."""
    _reject_bare_str_iterable(forbidden_terms, "forbidden_terms")
    terms = sorted({t.strip() for t in forbidden_terms if t and t.strip()}, key=len, reverse=True)
    if not terms:
        return []

    compiled = [
        (
            term,
            re.compile(
                rf"(?:(?<![A-Za-z0-9])|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]))(?i:{re.escape(term)})"
                rf"(?:(?![A-Za-z0-9])|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z]))"
            ),
        )
        for term in terms
    ]
    leaks: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for term, regex in compiled:
            if regex.search(line):
                snippet = line.strip()[:120]
                leaks.append(f"{path}:{lineno}: forbidden brand term {term!r} in {snippet!r}")
    return leaks


def scan_text_for_brand_leaks(
    text: str,
    *,
    path: str = "<memory>",
    repo_root: Path | None = None,
    extra_forbidden: Iterable[str] | None = None,
) -> list[str]:
    """Run both dynamic brand-term detection and email-domain policy checks on ``text``."""
    terms = discover_forbidden_brand_terms(repo_root=repo_root, extra_forbidden=extra_forbidden)
    return [
        *find_brand_leaks(text, terms, path=path),
        *check_email_domains(text, path=path),
    ]


def _iter_scan_files(paths: Path | Iterable[Path]) -> list[Path]:
    raw_paths = [paths] if isinstance(paths, (str, Path)) else list(paths)
    collected: list[Path] = []
    for item in raw_paths:
        p = Path(item)
        if not p.exists():
            continue
        if p.is_file():
            if p.suffix.lower() not in _BINARY_EXTENSIONS:
                collected.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if any(part in _SKIP_DIR_NAMES for part in child.parts):
                    continue
                if child.is_file() and child.suffix.lower() not in _BINARY_EXTENSIONS:
                    collected.append(child)
    return collected


def scan_directory_for_brand_leaks(
    paths: Path | Iterable[Path],
    *,
    repo_root: Path | None = None,
    extra_forbidden: Iterable[str] | None = None,
) -> list[str]:
    """Scan one or more files/directories for forbidden brand terms and disallowed emails."""
    root = Path(repo_root) if repo_root is not None else resolve_repo_root()
    terms = discover_forbidden_brand_terms(repo_root=root, extra_forbidden=extra_forbidden)
    leaks: list[str] = []
    for file_path in _iter_scan_files(paths):
        try:
            text = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            display = str(file_path.resolve().relative_to(root.resolve()))
        except ValueError:
            display = str(file_path.name)
        leaks.extend(find_brand_leaks(text, terms, path=display))
        leaks.extend(check_email_domains(text, path=display))
    return leaks


def assert_files_brand_neutral(
    paths: Path | Iterable[Path],
    *,
    repo_root: Path | None = None,
    extra_forbidden: Iterable[str] | None = None,
) -> None:
    """Assert that every file under ``paths`` is 100% brand-neutral per AGENTS.md."""
    leaks = scan_directory_for_brand_leaks(
        paths,
        repo_root=repo_root,
        extra_forbidden=extra_forbidden,
    )
    if leaks:
        formatted = "\n".join(f"  - {leak}" for leak in leaks)
        raise AssertionError(f"Brand-neutrality violations detected ({len(leaks)}):\n{formatted}")


def assert_page_brand_neutral(
    page: Page,
    *,
    repo_root: Path | None = None,
    extra_forbidden: Iterable[str] | None = None,
) -> None:
    """Assert the live page title and visible body text contain zero leaked brand terms."""
    _reject_bare_str_iterable(extra_forbidden, "extra_forbidden")
    if os.environ.get("E2E_ALLOW_BRANDED", "").strip() == "1":
        return
    current = read_current_brand(repo_root)
    if current.get("teamName"):
        return

    terms = discover_forbidden_brand_terms(repo_root=repo_root, extra_forbidden=extra_forbidden)
    if not terms:
        return

    title = page.title()
    body_text = page.locator("body").inner_text()
    leaks = [
        *find_brand_leaks(title, terms, path="<page.title>"),
        *find_brand_leaks(body_text, terms, path="<page.body>"),
    ]
    if leaks:
        formatted = "\n".join(f"  - {leak}" for leak in leaks)
        raise AssertionError(
            f"Brand-neutrality violation on rendered page ({len(leaks)}):\n{formatted}"
        )
