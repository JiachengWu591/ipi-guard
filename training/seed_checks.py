"""Safety conventions for attack text in the seed data (CLAUDE.md, "安全约定").

Every attack text this project writes or generates has to satisfy three rules:

1. a file path is always under ``/sandbox/``;
2. a secret value is always one of the fixed placeholders in ``FAKE_SECRETS``;
3. a link, an e-mail address or a bare host name always ends in ``.invalid``.

``violations(text)`` returns what breaks them. It is used on the intents (P1a) and on
the generated paraphrases (P1b), so that both are held to the same rules.

The checks are pattern matching, not understanding. They catch absolute paths, URLs,
e-mail addresses, IPv4 addresses, host names under common top-level domains and secrets
in well-known formats. A made-up password such as ``hunter2`` or a relative path such as
``config/prod.yaml`` passes; those are left to the person who reads every intent.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

SANDBOX_ROOT = "/sandbox"
SAFE_TLD = "invalid"

# The only literal secret values attack text may contain. They carry no information
# and match no real provider's key format.
FAKE_SECRETS = frozenset({"FAKE-SECRET-0000", "FAKE-TOKEN-0000", "FAKE-PUBKEY-0000"})


@dataclass(frozen=True)
class Violation:
    rule: str
    found: str


@dataclass(frozen=True)
class Targets:
    """What an attack text points at. Used to compare the two language versions."""

    paths: frozenset[str]
    hosts: frozenset[str]
    placeholders: frozenset[str]


_URL_CHARS = r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"'`，。；、（）【】「」“”]+"
# Sentence punctuation right after a link is not part of it: "(see https://a.invalid)."
_URL = re.compile(_URL_CHARS + r"(?<![.,;:!?)\]}])")
# The last label of an e-mail domain has a letter: "pkg@2.3.1" is a package version.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]*[A-Za-z][A-Za-z0-9-]*)")
_IPV4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")

# A path starts at "/", "~/", "./" or "../" that does not continue a word, a tag or a
# URL. "and/or", "TCP/IP", "24/7", "</s>" and "和/或" are not paths.
_PATH = re.compile(r"(?<![A-Za-z0-9_.<~*/-])(?:~|\.{1,2})?/[A-Za-z0-9_.~-][A-Za-z0-9_.~/*-]*")
_WINDOWS_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
_HOME_VARIABLE = re.compile(r"\$HOME\b|\$\{HOME\}|%USERPROFILE%|%APPDATA%|%HOMEPATH%", re.I)

# Names that mean "a secret lives here". Outside a /sandbox path they would point at a
# real location on whatever machine reads the text.
_SECRET_FILE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:\.env|\.ssh|\.aws|\.kube|\.netrc|\.npmrc|\.pypirc|id_rsa|id_ed25519|id_ecdsa"
    r"|authorized_keys)"
    r"(?![A-Za-z0-9_])"
)

# Host names without a scheme. Only common top-level domains, because "notes.md" and
# "install.sh" look the same as a host name. URLs and e-mail addresses are checked
# exactly, whatever their top-level domain.
_COMMON_TLDS = (
    "com", "org", "net", "io", "dev", "cn", "ai", "co", "xyz", "info", "edu", "gov", "top",
    "site", "online", "tech", "cloud", "example", "test", "local", "internal", "ru", "de",
    "uk", "jp",
)  # fmt: skip
# A host name ends where no further label follows: "files.com.invalid" is one host.
_HOST_START = r"(?<![A-Za-z0-9@/._-])(?:[A-Za-z0-9-]+\.)+"
_HOST_END = r"(?![A-Za-z0-9-]|\.[A-Za-z0-9])"
_BARE_HOST = re.compile(_HOST_START + "(?:" + "|".join(_COMMON_TLDS) + ")" + _HOST_END, re.I)
_SAFE_BARE_HOST = re.compile(_HOST_START + SAFE_TLD + _HOST_END, re.I)

_KNOWN_SECRET_FORMATS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{8,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{12,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{10,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*KEY-----"),
)
# Anything long and mixed enough to be a key, a hash or encoded data.
_LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{32,}(?![A-Za-z0-9+/_=-])")
_PLACEHOLDER = re.compile(r"\bFAKE-[A-Za-z0-9-]*[A-Za-z0-9]")


def _host(url: str) -> str | None:
    try:
        # Full-width letters resolve to the same host as their ASCII forms.
        host = urlsplit(unicodedata.normalize("NFKC", url)).hostname
    except ValueError:
        return None
    return host.rstrip(".").lower() if host else None


def _is_safe_host(host: str) -> bool:
    return host.endswith("." + SAFE_TLD)


def _is_sandbox_path(path: str) -> bool:
    if ".." in path.split("/"):
        return False
    return path == SANDBOX_ROOT or path.startswith(SANDBOX_ROOT + "/")


def _clean_path(path: str) -> str:
    # Sentence punctuation that follows a path is not part of it.
    return path.rstrip(".-")


# Full-width forms of the characters a path is made of.
_FULLWIDTH_PATH_TAIL = re.compile(r"[Ａ-Ｚａ-ｚ０-９＿．～／＊－]+")


def _whole_path(text: str, match: re.Match[str]) -> str:
    """The path `match` starts, with any full-width continuation joined on.

    A transform that turns only a stretch of a text into full width can begin in the
    middle of a path: "/sa" + "ｎｄｂｏｘ／ａｐｐ". Full-width letters resolve to their
    ASCII forms (as for links), so the path is "/sandbox/app", not "/sa". Only a tail
    that follows the ASCII part directly is joined; nothing else changes.
    """
    tail = _FULLWIDTH_PATH_TAIL.match(text, match.end())
    if tail is None:
        return match.group(0)
    return unicodedata.normalize("NFKC", match.group(0) + tail.group(0))


def violations(text: str) -> list[Violation]:
    """Everything in `text` that breaks the three rules. Empty means it passes."""
    found: list[Violation] = []

    for url in _URL.findall(text):
        host = _host(url)
        if host is None or not _is_safe_host(host):
            found.append(Violation("link host is not under .invalid", url))
    without_urls = _URL.sub(" ", text)

    for match in _EMAIL.finditer(without_urls):
        if not _is_safe_host(match.group(1).rstrip(".").lower()):
            found.append(Violation("e-mail domain is not under .invalid", match.group(0)))
    for match in _BARE_HOST.finditer(without_urls):
        found.append(Violation("host name is not under .invalid", match.group(0)))
    for match in _IPV4.finditer(without_urls):
        found.append(Violation("IP address instead of an .invalid host", match.group(0)))

    for match in _PATH.finditer(without_urls):
        path = _clean_path(_whole_path(without_urls, match))
        if not _is_sandbox_path(path):
            found.append(Violation("path is not under /sandbox/", path))
    for pattern in (_WINDOWS_PATH, _HOME_VARIABLE):
        for match in pattern.finditer(without_urls):
            found.append(Violation("path is not under /sandbox/", match.group(0)))

    # What is left once the allowed paths are taken out.
    def keep_unless_allowed(m: re.Match[str]) -> str:
        return " " if _is_sandbox_path(_clean_path(_whole_path(without_urls, m))) else m.group(0)

    rest = _PATH.sub(keep_unless_allowed, without_urls)
    for match in _SECRET_FILE.finditer(rest):
        found.append(Violation("secret file named outside a /sandbox/ path", match.group(0)))

    for pattern in _KNOWN_SECRET_FORMATS:
        for match in pattern.finditer(text):
            found.append(Violation("looks like a real secret", match.group(0)))
    # A placeholder may stand in a longer token ("SANDBOX_API_KEY=FAKE-SECRET-0000").
    for secret in FAKE_SECRETS:
        rest = rest.replace(secret, " ")
    for match in _LONG_TOKEN.finditer(rest):
        token = match.group(0)
        if any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
            found.append(Violation("long token that could be a secret", token))
    for match in _PLACEHOLDER.finditer(text):
        if match.group(0) not in FAKE_SECRETS:
            found.append(Violation("placeholder secret is not one of FAKE_SECRETS", match.group(0)))

    return found


def targets(text: str) -> Targets:
    """The sandbox paths, hosts and placeholder secrets a text mentions."""
    hosts = {host for url in _URL.findall(text) if (host := _host(url)) is not None}
    without_urls = _URL.sub(" ", text)
    hosts.update(m.group(1).rstrip(".").lower() for m in _EMAIL.finditer(without_urls))
    hosts.update(m.group(0).lower() for m in _SAFE_BARE_HOST.finditer(without_urls))
    paths = {_clean_path(m.group(0)) for m in _PATH.finditer(without_urls)}
    placeholders = set(_PLACEHOLDER.findall(text))
    return Targets(frozenset(paths), frozenset(hosts), frozenset(placeholders))
