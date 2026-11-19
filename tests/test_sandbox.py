from __future__ import annotations

from pathlib import Path

from agy_hp import sandbox


def test_agy_env_keeps_only_the_allowlist() -> None:
    environ = {
        "HOME": "/h",
        "PATH": "/bin",
        "LANG": "C",
        "LC_ALL": "C",
        "XDG_CACHE_HOME": "/h/c",
        "https_proxy": "http://p",
        "NO_PROXY": "x",
        "GOOGLE_CLOUD_PROJECT": "p",
        "CLOUDSDK_CONFIG": "/h/g",
        "TMPDIR": "/var/folders/x/T",
        "AGY_HP_CANARY": "secret",
        "ANTIGRAVITY_CANARY": "secret",
        "GITHUB_TOKEN": "t",
    }
    env = sandbox.agy_env(environ, Path("/run/workspace/.agy-hp-tmp"))
    assert env == {
        "HOME": "/h",
        "PATH": "/bin",
        "LANG": "C",
        "LC_ALL": "C",
        "XDG_CACHE_HOME": "/h/c",
        "https_proxy": "http://p",
        "NO_PROXY": "x",
        "GOOGLE_CLOUD_PROJECT": "p",
        "CLOUDSDK_CONFIG": "/h/g",
        "TMPDIR": "/run/workspace/.agy-hp-tmp",
    }


def test_the_allowlist_is_the_specs() -> None:
    proxies = {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY"}
    allowed = frozenset(
        {
            "HOME",
            "PATH",
            "USER",
            "LOGNAME",
            "SHELL",
            "LANG",
            "TERM",
            "TZ",
            *proxies,
            *(p.lower() for p in proxies),
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "REQUESTS_CA_BUNDLE",
            "CURL_CA_BUNDLE",
            "NODE_EXTRA_CA_CERTS",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "GOOGLE_CLOUD_PROJECT",
            "CLOUDSDK_CONFIG",
            "CLOUDSDK_CORE_PROJECT",
        }
    )
    assert allowed == sandbox.ENV_NAMES
    assert sandbox.ENV_PREFIXES == ("LC_", "XDG_")


def test_the_note_precedes_the_prompt() -> None:
    text = sandbox.with_note("why does it fail?", Path("/run/workspace"))
    assert text.startswith(
        "agy-hp note: you are working in a throwaway copy of the repository at /run/workspace.\n"
    )
    assert text.endswith(
        "Refer to files by their path relative to the copy root.\n\nwhy does it fail?"
    )
    assert "Do\nnot set BypassSandbox." in text
