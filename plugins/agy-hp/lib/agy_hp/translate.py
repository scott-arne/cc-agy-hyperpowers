"""Translate Claude Read and WebFetch rules into agy deny rules.

Commands, writes and MCP are already denied by the overlay ceiling, so only
reads and URL fetches need translating. agy 1.5.8 ignores
``read_file(regex:...)`` rules (spec fact 13), so a Read glob that can match
inside the workspace is not translated here: it is returned for launch-time
expansion into exact-path denies (:mod:`agy_hp.expand`). A rule that cannot
be expressed safely denies its whole category for the run (fail closed).
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from agy_hp import globmatch

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agy_hp.claude_rules import Rule

GLOB_CHARS = "*?["
_RULE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\((.*)\))?$", re.DOTALL)
_DOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
READ_ALL = "read_file(/)"
URL_ALL = "read_url(regex:.*)"
ANY_PATH = "/**"


@dataclass(frozen=True)
class Translated:
    """agy denies for the read-only profile, fail-closed categories and globs to expand."""

    deny: tuple[str, ...]
    restricted: tuple[tuple[str, str], ...]
    expand: tuple[str, ...] = ()


def parse_rule(text: str) -> Optional[tuple[str, Optional[str]]]:
    """Split ``Tool(specifier)`` into its parts.

    :param text: Rule text.
    :returns: ``(tool, specifier)`` (specifier ``None`` for a bare tool), or
        ``None`` when malformed.
    """
    match = _RULE_RE.fullmatch(text)
    if match is None:
        return None
    return match.group(1), match.group(2)


def resolve_read_specifier(spec: str, *, settings_dir: Path, project_root: Path, home: Path) -> str:
    """Resolve a rooted Read specifier to an absolute glob.

    ``//x`` is absolute, ``~/x`` is home-relative, ``/x`` is relative to the
    settings file's directory, and ``x`` or ``./x`` is relative to the
    project root.

    :param spec: The specifier (non-empty).
    :param settings_dir: Directory of the settings file the rule came from.
    :param project_root: Project root.
    :param home: Home directory.
    :returns: The absolute glob, normalized.
    """
    if spec.startswith("//"):
        path = spec
    elif spec == "~" or spec.startswith("~/"):
        path = str(home) + spec[1:]
    elif spec.startswith("/"):
        path = str(settings_dir) + spec
    elif spec.startswith("./"):
        path = str(project_root) + spec[1:]
    else:
        path = f"{project_root}/{spec}"
    resolved = posixpath.normpath(path)
    # normpath keeps exactly two leading slashes (POSIX) and agy's textual match
    # would not equate "//x" with "/x", so collapse them for every branch.
    return "/" + resolved.lstrip("/")


def is_any_depth(spec: str) -> bool:
    """Return whether a Read specifier matches at any depth.

    It does when it starts with ``**/``, or when it contains no ``/`` and is
    not ``~`` (``.env``, ``*.pem``): following the gitignore convention, such
    a pattern names a file at any depth.

    :param spec: A non-empty Read specifier.
    :returns: ``True`` for an any-depth specifier.
    """
    return spec.startswith("**/") or ("/" not in spec and spec != "~")


def read_glob(spec: str, *, settings_dir: Path, project_root: Path, home: Path) -> Optional[str]:
    """Resolve a Read specifier to the absolute glob it denies.

    An any-depth specifier becomes ``/**/<rest>``; a rooted one is resolved
    by :func:`resolve_read_specifier`.

    :param spec: The specifier.
    :param settings_dir: Directory of the settings file the rule came from.
    :param project_root: Project root.
    :param home: Home directory.
    :returns: The glob, or ``None`` when the specifier is empty, uses a
        brace set (``{``, unsupported), or is an any-depth pattern with a
        ``.`` or ``..`` segment (no safe reading; fail closed).
    """
    if not spec or "{" in spec:
        return None
    if not is_any_depth(spec):
        return resolve_read_specifier(
            spec, settings_dir=settings_dir, project_root=project_root, home=home
        )
    segments = [s for s in spec.split("/") if s]
    while segments and segments[0] == "**":
        segments.pop(0)
    if any(s in (".", "..") for s in segments):
        return None
    return "/" + "/".join(["**", *segments])


def static_prefix(glob: str) -> str:
    """Return the longest directory prefix of ``glob`` free of glob characters.

    :param glob: An absolute glob.
    :returns: ``glob`` itself if it has no glob characters, else its
        deepest literal parent directory (``/`` at minimum).
    """
    positions = [glob.find(c) for c in GLOB_CHARS if c in glob]
    if not positions:
        return glob
    head = glob[: min(positions)]
    cut = head.rfind("/")
    return head[:cut] if cut > 0 else "/"


def _within(path: str, base: str) -> bool:
    return base in ("/", path) or path.startswith(base + "/")


def _names_within(path: str, base: str) -> bool:
    # Whole segments compared under the guards' case folding, so a
    # differently cased rule still counts as naming the workspace or an
    # ancestor of it ("/a/bc" is never inside "/a/b").
    if base == "/":
        return True
    parts, head = path.split("/")[1:], base.split("/")[1:]
    return len(parts) >= len(head) and all(map(globmatch.same, parts, head))


def _spelled_as_root(path: str, root: str) -> str:
    # The leading segments of `root` that `path` names (see _names_within).
    return "/" if path == "/" else "/".join(root.split("/")[: path.count("/") + 1])


def embeds_glob_chars(
    spec: str, *, settings_dir: Path, project_root: Path, home: Path
) -> Optional[str]:
    """Find a glob character in the directory a Read specifier resolves against.

    Such a rule would match its own base directory as a pattern instead of
    as itself, so it fails open unless the caller refuses it.

    :param spec: The specifier.
    :param settings_dir: Directory of the settings file the rule came from.
    :param project_root: Project root.
    :param home: Home directory.
    :returns: The offending base directory, or ``None`` when the specifier
        is absolute, any-depth or resolves against a directory without glob
        characters.
    """
    if spec.startswith("//") or is_any_depth(spec):
        return None
    if spec == "~" or spec.startswith("~/"):
        base = home
    elif spec.startswith("/"):
        base = settings_dir
    else:
        base = project_root
    return str(base) if any(c in str(base) for c in GLOB_CHARS) else None


def _classify_read(
    spec: Optional[str], rule: Rule, *, project_root: Path, home: Path
) -> tuple[str, str]:
    # Returns (outcome, value): "deny" a rule, "expand" a glob, "covers-root"
    # (the path of a prefix deny that also denies the whole workspace) or
    # "fail" closed.
    if spec is None:
        return "deny", READ_ALL
    if embeds_glob_chars(
        spec, settings_dir=rule.source.parent, project_root=project_root, home=home
    ):
        return "fail", rule.text
    glob = read_glob(spec, settings_dir=rule.source.parent, project_root=project_root, home=home)
    if glob is None or glob == ANY_PATH:
        return "fail", rule.text
    prefix = static_prefix(glob)
    root = posixpath.normpath(str(project_root))
    # Expansion stays exact: a case-variant prefix inside the workspace is
    # denied as a path, which launch-time case variants widen to every
    # spelling below the root, while expanding it would narrow the deny.
    if prefix != glob and (glob.startswith(ANY_PATH + "/") or _within(prefix, root)):
        return "expand", glob
    if _names_within(root, prefix):
        return "covers-root", prefix
    return "deny", f"read_file({prefix})"


def _classify_url(spec: Optional[str]) -> tuple[str, str]:
    # Returns ("deny", rule) or ("fail", "").
    if spec is None:
        return "deny", URL_ALL
    domain = spec[len("domain:") :]
    if spec.startswith("domain:") and _DOMAIN_RE.fullmatch(domain):
        return "deny", f"read_url({domain})"
    return "fail", ""


def _classify(rule: Rule, *, project_root: Path, home: Path) -> tuple[str, str, str]:
    # Returns (category, outcome, value); outcome "ignore" for rules agy
    # needs no deny for (the ceiling covers them, or agy has no equivalent).
    parsed = parse_rule(rule.text)
    if parsed is None:
        for prefix, category in (("Read", "read_file"), ("WebFetch", "read_url")):
            if rule.text.startswith(prefix):
                return category, "fail", ""
        return "", "ignore", ""
    tool, spec = parsed
    if tool == "Read":
        return ("read_file", *_classify_read(spec, rule, project_root=project_root, home=home))
    if tool == "WebFetch":
        return ("read_url", *_classify_url(spec))
    return "", "ignore", ""


def translate(rules: Sequence[Rule], *, project_root: Path, home: Path) -> Translated:
    """Translate Claude deny, ask and denyRead rules into agy denies.

    :param rules: Effective Claude rules.
    :param project_root: Project root.
    :param home: Home directory.
    :returns: The denies, the categories restricted by fail-closed rules,
        and the Read globs to expand inside the workspace at launch.
    """
    deny: list[str] = []
    restricted: list[tuple[str, str]] = []
    expand: list[str] = []
    failed: set[str] = set()
    root = posixpath.normpath(str(project_root))
    for rule in rules:
        category, outcome, value = _classify(rule, project_root=project_root, home=home)
        if outcome == "expand":
            expand.append(value)
        elif outcome == "deny":
            deny.append(value)
        elif outcome == "covers-root":
            # agy matches denies case-sensitively, so a differently cased
            # rule also denies the workspace's own spelling of that path.
            deny += [f"read_file({value})", f"read_file({_spelled_as_root(value, root)})"]
        if outcome in ("fail", "covers-root"):
            restricted.append((category, rule.text))
        if outcome == "fail":
            failed.add(category)
    deny += [
        whole
        for category, whole in (("read_file", READ_ALL), ("read_url", URL_ALL))
        if category in failed
    ]
    return Translated(tuple(dict.fromkeys(deny)), tuple(restricted), tuple(dict.fromkeys(expand)))
