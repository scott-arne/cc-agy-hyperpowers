"""Launch inputs for the commands profile: agy's environment and the prompt note.

agy runs shell commands in this profile, and a command such as ``env``
would show the model every variable agy inherited, so agy gets only the
variables below (commands spec "Launch"). Variables agy or an ``AGY_BIN``
wrapper set after launch still reach commands; the spec records that as an
accepted residual risk.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")
ENV_NAMES: frozenset[str] = frozenset(
    {
        "HOME",
        "PATH",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "TERM",
        "TZ",
        *_PROXIES,
        *(name.lower() for name in _PROXIES),
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        # They let agy authenticate without a wrapper; they name a project
        # and a file, and a credentials file under the home directory is
        # unreadable to commands (spec fact 4).
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
        "CLOUDSDK_CONFIG",
        "CLOUDSDK_CORE_PROJECT",
    }
)
# Read at call time, so the tests can add their fake agy's own prefix.
ENV_PREFIXES: tuple[str, ...] = ("LC_", "XDG_")
NOTE = (
    "agy-hp note: you are working in a throwaway copy of the repository at {root}.\n"
    "Your shell commands run in a sandbox: they can write only inside this copy, read only\n"
    "it and system paths, they have no network, and tools installed under the home "
    "directory (for example uv,\n"
    "micromamba or ~/.local/bin) are unavailable; Homebrew and system tools work. The copy\n"
    "has no .git directory, and submodules, special files and symbolic links that leave the\n"
    "repository were not copied. Nothing you change here reaches the real repository. Do\n"
    "not set BypassSandbox. Refer to files by their path relative to the copy root."
)


def agy_env(environ: Mapping[str, str], tmpdir: Path) -> dict[str, str]:
    """Return agy's environment for a commands run.

    :param environ: The wrapper's environment.
    :param tmpdir: The copy's temporary directory, passed as ``TMPDIR``.
    :returns: The allowlisted variables that are set, plus ``TMPDIR``.
    """
    env = {
        name: value
        for name, value in environ.items()
        if name in ENV_NAMES or name.startswith(ENV_PREFIXES)
    }
    env["TMPDIR"] = str(tmpdir)
    return env


def with_note(prompt: str, copy_root: Path) -> str:
    """Put the commands note and a blank line before ``prompt``.

    :param prompt: The caller's prompt.
    :param copy_root: The copy's root, named in the note.
    :returns: The prompt agy receives; the 100 KiB cap applies to all of it.
    """
    return f"{NOTE.format(root=copy_root)}\n\n{prompt}"
