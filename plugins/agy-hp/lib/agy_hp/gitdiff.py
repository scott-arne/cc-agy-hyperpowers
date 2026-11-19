"""Build review diffs without letting repository config run programs.

The wrapper runs git outside Claude's sandbox on repositories it does not
control, so every call disables the pager, fsmonitor and every network
transport (including partial-clone lazy fetches), and every diff
disables external diff drivers, textconv and every configured filter
driver.
"""

from __future__ import annotations

import mmap
import os
import re
import selectors
import shutil
import stat
import struct
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, TYPE_CHECKING, NoReturn, Optional, cast

from agy_hp import guards
from agy_hp.runner import PROMPT_CAP_BYTES

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

# core.splitIndex=false: porcelain diff refreshes and rewrites the private
# index copy it reads, and a split write would add a shared index under .git.
GIT: tuple[str, ...] = (
    "git",
    "--no-pager",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.splitIndex=false",
)
# --no-renames lists both sides of a rename or copy as separate paths, so a
# restricted source path is excluded on its own instead of hiding behind the
# destination name.
# --ignore-submodules=all keeps git from entering a submodule, whose own
# config and attributes (outside the superproject's overrides) could name
# filter drivers.
SAFE_DIFF: tuple[str, ...] = (
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--ignore-submodules=all",
)
# A repository-controlled input (a FIFO named as an excludes file, a huge
# change) must not hang the wrapper or exhaust memory.
GIT_TIMEOUT_S = 60.0
# A diff larger than the prompt cap fails downstream anyway, so the cap only
# moves that failure earlier.
DIFF_CAP_BYTES = PROMPT_CAP_BYTES
# Path and config listings are not prompt content and can legitimately exceed
# the prompt cap in a large repository; this only bounds memory.
LIST_CAP_BYTES = 64 * 1024 * 1024
_STDERR_CAP_BYTES = 64 * 1024
# Real indexes of very large repositories are 100-200 MB; the ceiling keeps a
# sparse regular file at ``.git/index`` from being expanded onto disk.
INDEX_CAP_BYTES = 1024**3
_COPY_CHUNK_BYTES = 1024 * 1024
# Object id length by `rev-parse --show-object-format`, for parsing the index.
_HASH_BYTES = {"sha1": 20, "sha256": 32}
_INDEX_VERSIONS = (2, 3, 4)
_INDEX_V4 = 4
# Set on an entry followed by 16 more bits of flags (index version 3 and up).
_EXTENDED_FLAG = 0x4000
# Named so the status strings are not bare literals in raise statements.
_USAGE = "usage-error"
_ERROR = "error"
# Subsection names may contain dots ("filter.a.b.clean"), so the driver name
# is everything between "filter." and the last dot.
FILTER_KEYS_RE = r"^filter\..+\.(clean|smudge|process|required)$"


class DiffError(Exception):
    """The review diff cannot be built.

    :param status: Contract status (``usage-error`` or ``error``).
    :param reason: Human-readable cause.
    """

    def __init__(self, status: str, reason: str) -> None:  # noqa: D107 - documented on the class
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class ReviewDiff:
    """The diff text and the paths excluded by Claude Read rules."""

    text: str
    excluded: tuple[str, ...]


def _child_env(overrides: Sequence[tuple[str, str]]) -> dict[str, str]:
    # Inherited GIT_CONFIG_* entries are dropped so the caller's environment
    # cannot re-add a filter driver or collide with the numbered entries below.
    env = {
        k: v
        for k, v in os.environ.items()
        if k != "GIT_CONFIG_PARAMETERS"
        and not re.fullmatch(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)", k)
    }
    # In a partial clone, reading a missing blob fetches it from the promisor
    # remote, and that fetch can run a repository-configured helper (upload
    # pack, ssh command, ext:: or remote-helper URL). A local diff needs no
    # transport, so lazy fetching is off and every transport is refused.
    # GIT_ALLOW_PROTOCOL covers git before 2.44, which ignores
    # GIT_NO_LAZY_FETCH; unlike "-c protocol.allow=never", repository
    # protocol.<name>.allow entries cannot override it.
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_ALLOW_PROTOCOL"] = ""
    # A replace ref swaps the object behind an id, so one created during the
    # review could put a tree the scans never saw behind the pinned HEAD.
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    if overrides:
        # Unlike "-c key=value", the environment form accepts keys that
        # contain "=".
        env["GIT_CONFIG_COUNT"] = str(len(overrides))
        for n, (key, value) in enumerate(overrides):
            env[f"GIT_CONFIG_KEY_{n}"] = key
            env[f"GIT_CONFIG_VALUE_{n}"] = value
    return env


_BASE_HINT = "use a closer --base"
# --base is refused together with --staged, so staged mode suggests staging less.
_STAGED_HINT = "stage fewer changes"


def _fail_overflow(name: str, limit: int, *, diff_hint: Optional[str]) -> NoReturn:
    if diff_hint is not None:
        msg = f"review diff exceeds the prompt cap; {diff_hint}"
        raise DiffError(_USAGE, msg)
    msg = f"git {name} output exceeds {limit} bytes"
    raise DiffError(_ERROR, msg)


def _drain(
    proc: subprocess.Popen[bytes],
    name: str,
    deadline: float,
    limit: int,
    *,
    diff_hint: Optional[str],
) -> tuple[bytearray, bytearray]:
    """Read stdout and stderr until EOF, enforcing the deadline and the cap."""
    stdout = cast("IO[bytes]", proc.stdout)
    stderr = cast("IO[bytes]", proc.stderr)
    out = bytearray()
    err = bytearray()
    with selectors.DefaultSelector() as sel:
        sel.register(stdout, selectors.EVENT_READ)
        sel.register(stderr, selectors.EVENT_READ)
        while sel.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(name, GIT_TIMEOUT_S)
            for key, _ in sel.select(left):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                elif key.fileobj is stdout:
                    out += chunk
                    if len(out) > limit:
                        _fail_overflow(name, limit, diff_hint=diff_hint)
                else:
                    err += chunk[: max(0, _STDERR_CAP_BYTES - len(err))]
    return out, err


def _run(
    root: Path,
    *args: str,
    overrides: Sequence[tuple[str, str]] = (),
    diff_cap: Optional[int] = None,
    diff_hint: str = _BASE_HINT,
    extra_env: Optional[dict[str, str]] = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run git with a time limit and a cap on captured stdout.

    :param diff_cap: Byte cap for diff text; exceeding it is a usage error.
        ``None`` applies the generous listing cap, whose overflow is an error.
    :param diff_hint: Advice appended to the diff overflow reason.
    :raises DiffError: On timeout or when stdout exceeds the cap.
    """
    limit = LIST_CAP_BYTES if diff_cap is None else diff_cap
    deadline = time.monotonic() + GIT_TIMEOUT_S
    env = {**_child_env(overrides), **(extra_env or {})}
    proc = subprocess.Popen(
        [*GIT, *args],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        hint = None if diff_cap is None else diff_hint
        out, err = _drain(proc, args[0], deadline, limit, diff_hint=hint)
        proc.wait(timeout=max(deadline - time.monotonic(), 0.001))
    except subprocess.TimeoutExpired:
        msg = f"git {args[0]} did not finish within {GIT_TIMEOUT_S:g} seconds"
        raise DiffError(_ERROR, msg) from None
    finally:
        # Also reached on overflow, so a runaway git never outlives the call.
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
    return subprocess.CompletedProcess(proc.args, proc.returncode, bytes(out), bytes(err))


def _git(  # noqa: PLR0913 - keyword-only knobs forwarded to _run
    root: Path,
    *args: str,
    ok: tuple[int, ...] = (0,),
    overrides: Sequence[tuple[str, str]] = (),
    diff_cap: Optional[int] = None,
    diff_hint: str = _BASE_HINT,
    extra_env: Optional[dict[str, str]] = None,
) -> bytes:
    proc = _run(
        root,
        *args,
        overrides=overrides,
        diff_cap=diff_cap,
        diff_hint=diff_hint,
        extra_env=extra_env,
    )
    if proc.returncode not in ok:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        msg = f"git {args[0]} failed: {detail}"
        raise DiffError(_ERROR, msg)
    return proc.stdout


def _split_z(raw: bytes) -> list[str]:
    return [p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p]


def filter_overrides(root: Path) -> list[tuple[str, str]]:
    """Return config entries that disable every configured filter driver.

    A clean or process filter runs whenever git reads a working-tree file
    for a diff; empty values disable the driver (verified against git with a
    hostile ``.gitattributes``). The entries are passed through the
    environment because a driver name may contain ``=``.

    :param root: Repository root.
    :returns: ``(key, value)`` pairs for ``GIT_CONFIG_KEY_n``/``VALUE_n``.
    """
    # `config --get-regexp` exits 1 when nothing matches.
    raw = _git(root, "config", "--null", "--get-regexp", FILTER_KEYS_RE, ok=(0, 1))
    # NUL ends each record; "\n" separates key from value. Config keys cannot
    # contain a newline, so the first "\n" ends the key.
    # fullmatch, not match: "$" would accept a key with a trailing newline.
    keys = [
        key
        for record in raw.decode("utf-8", "surrogateescape").split("\0")
        for key in [record.split("\n", 1)[0]]
        if re.fullmatch(FILTER_KEYS_RE, key)
    ]
    names = dict.fromkeys(key[len("filter.") : key.rindex(".")] for key in keys)
    options: list[tuple[str, str]] = []
    for name in names:
        options += [
            (f"filter.{name}.clean", ""),
            (f"filter.{name}.smudge", ""),
            (f"filter.{name}.process", ""),
            (f"filter.{name}.required", "false"),
        ]
    return options


def repo_root(start: Path) -> Optional[Path]:
    """Return the repository top level containing ``start``, if any.

    :param start: Directory to start from.
    :returns: The top level, or ``None`` outside a repository.
    """
    try:
        proc = _run(start, "rev-parse", "--show-toplevel")
    except OSError:
        return None
    top = proc.stdout.decode("utf-8", "replace").strip()
    return Path(top) if proc.returncode == 0 and top else None


@contextmanager
def _index_snapshot(top: Path) -> Iterator[dict[str, str]]:
    """Copy the index to a private file and yield the environment that selects it.

    The index can change under the scans (an atomic ``git add``), so every
    scan and the content diff read one frozen copy. Unlike ``git write-tree``,
    copying writes nothing under ``.git``: no index rewrite, no
    ``index.lock`` (which could make the user's own ``git add`` fail) and no
    tree objects. The tool stays read-only.

    A missing index (nothing ever staged) is mirrored by a missing copy, which
    git reads as empty. Git replaces the index by renaming a new file over
    it, so a single read sees a consistent version. The copy keeps the index's
    mtime: git's racy-clean check compares each entry's mtime with the index
    file's, so a copy with a fresh mtime would hide a same-size edit made in
    the same second as the last index write.

    The index is repository-controlled, so it is opened without following a
    symlink or blocking, and only a regular file up to ``INDEX_CAP_BYTES`` is
    copied (at most the size seen on the opened descriptor). A split index is
    made self-contained (see :func:`_unsplit`), so no later call reads a
    file under ``.git`` for the index.

    :param top: Repository top level.
    :returns: Context manager yielding ``{"GIT_INDEX_FILE": <copy>}``.
    :raises DiffError: When git cannot locate the index, the index or its
        shared index is a symlink, not a regular file, or larger than
        ``INDEX_CAP_BYTES``, or the shared index is missing.
    """
    # Without --path-format, git prints the path as ".git/index" (symlink
    # not resolved), so O_NOFOLLOW below sees a symlinked index; the absolute
    # form resolves it first. A relative result (including a relative
    # GIT_INDEX_FILE) is relative to the directory git ran in, which is top.
    raw = _git(top, "rev-parse", "--git-path", "index")
    source = top / Path(raw.decode("utf-8", "surrogateescape").strip())
    tmp = tempfile.mkdtemp(prefix="agy-hp-index-")
    try:
        copy = Path(tmp) / "index"
        _copy_index(source, copy)
        if copy.exists():
            _unsplit(top, copy)
        yield {"GIT_INDEX_FILE": str(copy)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _unsplit(top: Path, copy: Path) -> None:
    """Merge a split index copy with its shared index, in place.

    A split index names ``sharedindex.<hash>`` under ``.git``, and git reads
    that file directly on every call: without the checks applied to the
    index, without verifying its checksum (so an in-place rewrite between
    the scans and the content diff could add a path the scans never saw),
    and touching its mtime. The shared index is copied with the index's
    checks instead, and ``update-index --no-split-index`` merges the two
    with ``GIT_DIR`` set to an empty scratch repository: git looks for the
    shared index in ``GIT_DIR`` first, and beside the index only when it is
    absent there. The merged copy keeps the index's mtime; entries the
    rewrite found racily clean are written with a zero size, so git
    compares them by content.

    :param top: Repository top level.
    :param copy: The private index copy, which exists.
    :raises DiffError: When the shared index is missing, a symlink, not a
        regular file or larger than ``INDEX_CAP_BYTES``, or the merge fails.
    """
    fmt = _git(top, "rev-parse", "--show-object-format").decode().strip()
    if fmt not in _HASH_BYTES:
        msg = f"unsupported object format {fmt!r}"
        raise DiffError(_ERROR, msg)
    base = _shared_index_base(copy, _HASH_BYTES[fmt])
    if base is None:
        return
    name = f"sharedindex.{base}"
    # Relative form for the same reason as the index path above.
    raw = _git(top, "rev-parse", "--git-path", name)
    shared = top / Path(raw.decode("utf-8", "surrogateescape").strip())
    tmp = copy.parent
    _copy_index(shared, tmp / name, what="shared index")
    if not (tmp / name).exists():
        msg = f"shared index {shared} named by the split index is missing"
        raise DiffError(_ERROR, msg)
    mtime = copy.stat().st_mtime_ns
    scratch = {"GIT_DIR": str(tmp / "scratch"), "GIT_INDEX_FILE": str(copy)}
    # An empty template copies no hooks; "keep" stops a configured untracked
    # cache from being built here, where there is no work tree.
    _git(tmp, "init", "-q", "--bare", "--template=", f"--object-format={fmt}", extra_env=scratch)
    _git(
        tmp,
        "update-index",
        "--no-split-index",
        overrides=[("core.untrackedCache", "keep")],
        extra_env=scratch,
    )
    if _shared_index_base(copy, _HASH_BYTES[fmt]) is not None:
        msg = "git did not merge the split index copy"
        raise DiffError(_ERROR, msg)
    os.utime(copy, ns=(mtime, mtime))


def _shared_index_base(index: Path, hash_len: int) -> Optional[str]:
    """Return the hash of the shared index a split index names, or ``None``.

    The index is mapped rather than read, so an index near
    ``INDEX_CAP_BYTES`` is not held in memory whole. A null hash means not
    split, as git reads it.

    :param index: An index file of at most ``INDEX_CAP_BYTES``.
    :param hash_len: Object id length in bytes.
    :raises DiffError: When the index is malformed.
    """
    if index.stat().st_size == 0:
        return None
    with index.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as data:
        # Without the signature anywhere, there is no link extension to find.
        if data.find(b"link") < 0:
            return None
        try:
            oid = _link_oid(data, hash_len)
        except (struct.error, IndexError, ValueError) as exc:
            msg = f"git index copy {index} is malformed"
            raise DiffError(_ERROR, msg) from exc
    return oid.hex() if oid is not None and oid.strip(b"\0") else None


def _link_oid(data: mmap.mmap, hash_len: int) -> Optional[bytes]:
    """Walk the index entries (versions 2 to 4) and return the link extension's id.

    :raises ValueError: When the layout is not a valid index.
    """
    sig, version, count = struct.unpack_from(">4sII", data, 0)
    if sig != b"DIRC" or version not in _INDEX_VERSIONS:
        raise ValueError(version)
    pos = 12
    for _ in range(count):
        # 40 bytes of stat data, the object id, then 16 bits of flags.
        flags_at = pos + 40 + hash_len
        (flags,) = struct.unpack_from(">H", data, flags_at)
        name_at = flags_at + 2 + (2 if flags & _EXTENDED_FLAG else 0)
        if version == _INDEX_V4:
            # A varint (bytes of the previous path to drop), then the rest of
            # the path, NUL-terminated, with no padding.
            while data[name_at] & 0x80:
                name_at += 1
            pos = _nul(data, name_at + 1) + 1
        else:
            # The NUL-terminated path is padded to a multiple of 8 bytes.
            pos += (_nul(data, name_at) - pos + 8) & ~7
    # Extensions sit between the entries and the trailing checksum.
    end = len(data) - hash_len
    while pos + 8 <= end:
        ext, size = struct.unpack_from(">4sI", data, pos)
        if ext == b"link":
            if pos + 8 + hash_len > end:
                raise ValueError(size)
            return data[pos + 8 : pos + 8 + hash_len]
        pos += 8 + size
    return None


def _nul(data: mmap.mmap, start: int) -> int:
    at = data.find(b"\0", start)
    if at < 0:
        raise ValueError(start)
    return at


def _copy_index(source: Path, dest: Path, *, what: str = "git index") -> None:
    """Copy the index to ``dest`` chunk by chunk through one descriptor.

    Nothing is created when the index does not exist. At most one chunk is
    held in memory, so an index near ``INDEX_CAP_BYTES`` is not buffered
    whole. The copy keeps the index's mtime, because git's racy-clean check
    compares it with the entries' mtimes.

    :param source: The repository's index.
    :param dest: The private copy to create (mode 0600, must not exist).
    :raises DiffError: When the index is a symlink, cannot be opened, is not
        a regular file, or is larger than ``INDEX_CAP_BYTES``.
    """
    # O_NONBLOCK keeps a FIFO from blocking the open; O_NOFOLLOW refuses a
    # symlink (for example to /dev/zero).
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    except OSError as exc:
        msg = f"{what} {source} is a symlink or cannot be opened"
        raise DiffError(_ERROR, msg) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            msg = f"{what} {source} is not a regular file"
            raise DiffError(_ERROR, msg)
        if st.st_size > INDEX_CAP_BYTES:
            msg = f"{what} {source} is larger than {INDEX_CAP_BYTES} bytes"
            raise DiffError(_ERROR, msg)
        out = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(out, "wb") as fh:
            # Never read past the size seen on this descriptor, so a file that
            # grows after fstat cannot enlarge the copy.
            remaining = st.st_size
            while remaining > 0:
                chunk = os.read(fd, min(_COPY_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
        # After the close, so no later write moves the mtime.
        os.utime(dest, ns=(st.st_mtime_ns, st.st_mtime_ns))
    finally:
        os.close(fd)


def _collect(
    top: Path, patterns: Sequence[str], target: str, env: dict[str, str], *, staged: bool
) -> ReviewDiff:
    # env selects the private index copy, so every call that reads the index
    # sees the same version, in both modes; target is the commit (or empty
    # tree) pinned once per review, which a staged review names too.
    revs = ("--cached", target) if staged else (target,)
    listing = ("ls-files", "-z")
    # The spec lists drivers before each diff that reads the working tree, so
    # every such call below takes a fresh listing.
    tracked = _split_z(
        _git(
            top,
            "diff",
            "--name-only",
            "-z",
            *SAFE_DIFF,
            *revs,
            "--",
            overrides=filter_overrides(top),
            extra_env=env,
        )
    )
    # Only paths that were changed at scan time are known to the name scan, so
    # a denied file saved before the content diff would slip through. Excluding
    # every denied tracked path binds the exclusion to the emitted diff.
    all_tracked = _split_z(_git(top, *listing, extra_env=env))
    # A nested repository is listed as "sub/". Diffing /dev/null against a
    # directory compares "sub/null", a path the Read check below never sees,
    # so such entries are skipped.
    untracked = (
        []
        if staged
        else [
            p
            for p in _split_z(
                _git(top, "ls-files", "--others", "--exclude-standard", "-z", extra_env=env)
            )
            if not p.endswith("/")
        ]
    )
    excluded = tuple(
        p for p in [*tracked, *untracked] if guards.path_matches(str(top / p), patterns)
    )
    denied_tracked = dict.fromkeys(
        p for p in [*tracked, *all_tracked] if guards.path_matches(str(top / p), patterns)
    )
    exclude_specs = [f":(exclude,literal){p}" for p in denied_tracked]
    parts = [
        _git(
            top,
            "diff",
            *SAFE_DIFF,
            *revs,
            "--",
            ".",
            *exclude_specs,
            overrides=filter_overrides(top),
            diff_cap=DIFF_CAP_BYTES,
            diff_hint=_STAGED_HINT if staged else _BASE_HINT,
            extra_env=env,
        )
    ]
    total = len(parts[0])
    # Untracked paths are each checked against the patterns above, so only
    # files that passed that check are diffed.
    for path in untracked:
        if path in excluded:
            continue
        # --no-index exits 1 when the files differ, which is the normal case here.
        part = _git(
            top,
            "diff",
            "--no-index",
            *SAFE_DIFF,
            "--",
            "/dev/null",
            path,
            ok=(0, 1),
            overrides=filter_overrides(top),
            diff_cap=DIFF_CAP_BYTES - total,
        )
        total += len(part)
        parts.append(part)
    text = b"".join(parts).decode("utf-8", "replace")
    if not text.strip():
        msg = (
            "no staged changes to review"
            if staged
            else "there is nothing to review: the diff is empty"
        )
        raise DiffError(_USAGE, msg)
    return ReviewDiff(text, excluded)


def build_review_diff(
    root: Path, base: Optional[str], patterns: Optional[Sequence[str]], *, staged: bool = False
) -> ReviewDiff:
    """Build the diff ``review`` sends to agy.

    With ``base``: changes since the merge base (committed and uncommitted).
    Without it: ``git diff HEAD``. Untracked, non-ignored files are appended
    as new-file diffs without touching the index. Every mode reads one private
    copy of the index, so the repository's index is never written. With
    ``staged``: that copy against ``HEAD`` only (as ``git diff --cached``
    would show), with no untracked files. ``HEAD`` is resolved to a commit
    once per review, so a commit made meanwhile cannot change what is diffed.
    Paths matching a Claude Read rule are excluded.

    :param root: Repository root.
    :param base: Base ref, or ``None``.
    :param patterns: Patterns from :func:`guards.read_patterns`.
    :param staged: Review the staged changes only; excludes ``base``.
    :returns: The diff.
    :raises guards.Blocked: When a Claude Read rule is malformed.
    :raises DiffError: Not a repository, bad base, ``staged`` with ``base``,
        empty diff, or git failure.
    """
    if patterns is None:
        msg = (
            "a Claude Read rule is malformed or uses braces, or resolves against a "
            "directory whose name contains a glob character (*, ? or [), "
            "so review diffs are refused"
        )
        raise guards.Blocked(msg)
    if staged and base is not None:
        msg = "--staged cannot be combined with --base"
        raise DiffError(_USAGE, msg)
    # Paths from --name-only are relative to the top level, so everything
    # below runs from there.
    top = repo_root(root)
    if top is None:
        msg = f"{root} is not a git repository"
        raise DiffError(_USAGE, msg)
    # HEAD is resolved once: a commit made during the review would otherwise
    # move every later diff to a tree holding files the private index copy
    # and the scans never saw, and such a file would appear as a deletion
    # carrying its whole content. An unborn HEAD is pinned to the empty tree,
    # since a first commit could land during the review too.
    head = _run(top, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if head.returncode == 0:
        target = head.stdout.decode().strip()
    else:
        # Unborn means HEAD names a branch that does not exist yet. A branch
        # or detached HEAD whose commit cannot be read (corruption, a partial
        # clone) fails closed instead of being reviewed against nothing.
        ref = _run(top, "symbolic-ref", "-q", "HEAD")
        name = ref.stdout.decode().strip()
        if ref.returncode != 0 or _run(top, "rev-parse", "-q", "--verify", name).returncode == 0:
            msg = "cannot resolve HEAD to a commit"
            raise DiffError(_ERROR, msg)
        target = _git(top, "hash-object", "-t", "tree", "/dev/null").decode().strip()
    if base is not None:
        if base.startswith("-"):
            msg = "--base must not start with '-'"
            raise DiffError(_USAGE, msg)
        proc = _run(top, "merge-base", base, target)
        if proc.returncode != 0:
            msg = f"cannot find a merge base between {base} and HEAD"
            raise DiffError(_USAGE, msg)
        target = proc.stdout.decode().strip()
    # Both modes read one private copy of the index: a file staged during the
    # review must not join `git diff HEAD` after the scans that would exclude it.
    with _index_snapshot(top) as env:
        return _collect(top, patterns, target, env, staged=staged)
