"""Checks the wrapper enforces itself.

The launch self-check stops a run when a Claude Bash rule covers launching
agy, so calling the wrapper is never a way around a Claude rule. The
wrapper-read checks apply Claude's Read rules to files the wrapper reads
on Claude's behalf (``--prompt-file``, ``--input``, ``--schema``, review
diffs), matching globs directly against the opened path with the
:mod:`agy_hp.globmatch` semantics. Both err toward a match.
"""

# ruff: noqa: PTH100, PTH110, PTH116, PTH119
# The os.path forms are deliberate: Path.resolve() follows symlinks, and these
# checks need both the spelled and the resolved path.
from __future__ import annotations

import fnmatch
import os
import shlex
import stat
from typing import TYPE_CHECKING, Optional

from agy_hp import globmatch, locate, translate

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from agy_hp.claude_rules import Rule

# Indirection so a test can replace the file between check and open.
_open_fd = os.open

# Bracketing a glob character makes globmatch's fnmatch segments match it
# literally.
_GLOB_ESCAPES = str.maketrans({"[": "[[]", "*": "[*]", "?": "[?]"})


class Blocked(Exception):  # noqa: N818 - contract name, not an error suffix
    """A Claude rule forbids this launch or this wrapper read.

    :param reason: Human-readable cause.
    """

    def __init__(self, reason: str) -> None:  # noqa: D107 - documented on the class
        super().__init__(reason)
        self.reason = reason


class ReadRaced(Exception):  # noqa: N818 - contract name, not an error suffix
    """The checked file was replaced before the wrapper opened it."""


def _bash_globs(text: str) -> list[str]:
    parsed = translate.parse_rule(text)
    if parsed is None or parsed[0] != "Bash":
        return []
    spec = parsed[1]
    if not spec:
        return ["*"]
    glob = spec[:-2] + "*" if spec.endswith(":*") else spec
    # Quotes are not interpreted; also trying the unquoted form only adds matches.
    unquoted = glob.replace('"', "").replace("'", "")
    return list(dict.fromkeys([glob, unquoted]))


def program_names(agy: locate.Resolved, env: Mapping[str, str]) -> list[str]:
    """Names under which a rule could refer to the agy binary.

    :param agy: The resolved binary.
    :param env: Environment (for the literal ``AGY_BIN``).
    :returns: Distinct names.
    """
    real = os.path.realpath(agy.path)
    # Both basenames: a rule may name the link or shim, or the binary behind it.
    names = ["agy", agy.path, os.path.basename(agy.path), os.path.basename(real), real]
    if env.get("AGY_BIN"):
        names.append(env["AGY_BIN"])
    return list(dict.fromkeys(names))


def command_strings(names: Sequence[str], run_argv: Optional[Sequence[str]]) -> list[str]:
    """Command lines the wrapper executes, under every program name.

    :param names: Program names.
    :param run_argv: The run's argv, when known.
    :returns: Command strings to match rules against.
    """
    out: list[str] = []
    for name in names:
        out += [name, f"{name} x", f"{name} --version", f"{name} models"]
        if run_argv:
            out.append(shlex.join([name, *run_argv[1:]]))
    return out


def check_launch(
    rules: Sequence[Rule],
    agy: locate.Resolved,
    run_argv: Optional[Sequence[str]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> None:
    """Refuse when a Claude deny or ask Bash rule covers launching agy.

    An ask rule cannot be honoured from inside an unsandboxed wrapper, so it
    is treated like a deny.

    :param rules: Effective Claude rules.
    :param agy: The resolved binary.
    :param run_argv: The run's argv, when known.
    :param env: Environment; defaults to ``os.environ``.
    :raises Blocked: When a rule covers the launch.
    """
    environ = os.environ if env is None else env
    commands = command_strings(program_names(agy, environ), run_argv)
    for rule in rules:
        if rule.kind not in ("deny", "ask"):
            continue
        for glob in _bash_globs(rule.text):
            # Case-sensitive on purpose: Claude Code matches Bash rules against the
            # command string case-sensitively, so folding would refuse launches
            # Claude itself would allow.
            if any(fnmatch.fnmatchcase(c, glob) for c in commands):
                hint = ""
                if rule.kind == "ask":
                    hint = (
                        "; an ask rule cannot be honoured inside the unsandboxed wrapper, "
                        f"so move it onto the wrapper's path: Bash({locate.shim_path()}:*)"
                    )
                msg = (
                    f"Claude {rule.kind} rule {rule.text!r} in {rule.source} "
                    f"covers launching agy{hint}"
                )
                raise Blocked(msg)


def read_patterns(rules: Sequence[Rule], *, project_root: Path, home: Path) -> Optional[list[str]]:
    """Absolute globs for every Claude Read deny, ask and denyRead rule.

    Each rule is resolved with :func:`translate.read_glob`. A rooted glob is
    also tried with its static prefix's symlinks resolved, so a rule naming
    a path through a symlinked directory still matches the real path.

    :param rules: Effective Claude rules.
    :param project_root: Project root.
    :param home: Home directory.
    :returns: Globs, or ``None`` when any Read rule is malformed, uses a
        brace set, or resolves against a directory whose name contains a glob
        character (every wrapper read is then refused).
    """
    patterns: list[str] = []
    for rule in rules:
        parsed = translate.parse_rule(rule.text)
        if parsed is None:
            if rule.text.startswith("Read"):
                return None
            continue
        tool, spec = parsed
        if tool != "Read":
            continue
        if spec is None:
            patterns.append(translate.ANY_PATH)
            continue
        # The embedded directory would match as a pattern, so the glob could
        # miss the very file it names; refuse every wrapper read instead.
        if translate.embeds_glob_chars(
            spec, settings_dir=rule.source.parent, project_root=project_root, home=home
        ):
            return None
        glob = translate.read_glob(
            spec, settings_dir=rule.source.parent, project_root=project_root, home=home
        )
        if glob is None:
            return None
        patterns.append(glob)
        head = translate.static_prefix(glob)
        if os.path.exists(head):
            # The resolved directory is a literal path, so a glob character
            # in it must not act as syntax and miss the file the rule names.
            real_head = os.path.realpath(head).translate(_GLOB_ESCAPES)
            patterns.append(real_head + glob[len(head) :])
    return list(dict.fromkeys(patterns))


def path_matches(path: str, patterns: Sequence[str]) -> bool:
    """Return whether ``path`` (normalized or resolved) is covered by any pattern.

    :param path: Path to check.
    :param patterns: Globs from :func:`read_patterns`.
    :returns: ``True`` when the path or one of its ancestors matches.
    """
    candidates = {os.path.normpath(os.path.abspath(path)), os.path.realpath(path)}
    return any(globmatch.covers(p, c) for c in candidates for p in patterns)


# Why every wrapper read is refused when read_patterns returns None.
READ_RULES_UNUSABLE = (
    "a Claude Read rule is malformed or uses braces, or resolves against a "
    "directory whose name contains a glob character (*, ? or [), "
    "so the wrapper reads no files"
)


def _inside(path: str, base: str) -> bool:
    return path == base or path.startswith(base.rstrip("/") + "/")


class Unreadable(Exception):  # noqa: N818 - contract name, not an error suffix
    """A wrapper read is refused because of the file's kind or size."""


class TooLarge(Unreadable):
    """A wrapper read is refused because the file exceeds its byte limit."""


def open_checked(
    path: str,
    patterns: Optional[Sequence[str]],
    *,
    max_bytes: Optional[int] = None,
    within: Optional[str] = None,
) -> bytes:
    """Read a file Claude named, after applying Claude's Read rules to it.

    The check is bound to the opened file: content is read only from a
    descriptor whose device and inode match the checked real path.

    :param path: File to read.
    :param patterns: Globs from :func:`read_patterns`.
    :param max_bytes: When set, accept only a regular file of at most this many
        bytes. The open never blocks, so a FIFO is refused rather than awaited.
    :param within: When set, a real path the file must resolve inside; the
        check is made on the same resolved path that is opened.
    :returns: The file's bytes.
    :raises Blocked: When a Read rule matches or a Read rule is malformed.
    :raises ReadRaced: When the file changed between check and open, or
        resolves outside ``within``.
    :raises TooLarge: When ``max_bytes`` is set and the file is larger, a
        subclass of :class:`Unreadable`.
    :raises Unreadable: When ``max_bytes`` is set and the file is not regular.
    """
    if patterns is None:
        raise Blocked(READ_RULES_UNUSABLE)
    # Resolve once: the same resolved path is checked, stat'ed and opened, so
    # a symlink retargeted after the check cannot substitute an unchecked file.
    lexical = os.path.normpath(os.path.abspath(path))
    real = os.path.realpath(path)
    if within is not None and not _inside(real, within):
        msg = f"{path} resolves outside {within}"
        raise ReadRaced(msg)
    if any(globmatch.covers(p, c) for c in (lexical, real) for p in patterns):
        msg = f"{path} matches a Claude Read deny or ask rule"
        raise Blocked(msg)
    checked = os.stat(real)
    flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_NONBLOCK if max_bytes is not None else 0)
    fd = _open_fd(real, flags)
    try:
        opened = os.fstat(fd)
        same = (opened.st_dev, opened.st_ino) == (checked.st_dev, checked.st_ino)
        if not same or os.path.realpath(path) != real:
            msg = f"{path} changed between the Read check and opening it"
            raise ReadRaced(msg)
        if max_bytes is not None and not stat.S_ISREG(opened.st_mode):
            msg = f"{path} is not a regular file"
            raise Unreadable(msg)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                msg = f"{path} is larger than the {max_bytes} bytes still allowed"
                raise TooLarge(msg)
            chunks.append(chunk)
    finally:
        os.close(fd)
