# Copyright (C) 2026 LunaCreatoris
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Moonie CalDAV: a read-only CalDAV proxy that shows a chosen few calendars from several CalDAV servers as one
account.

- Each source (config.yaml) is discovered the standard way (RFC 6764 / RFC 4791): current-user-principal, then
  calendar-home-set, then the calendars of the home. Only the calendars its selectors name are kept.
- Clients see one principal `/dav/principal/` and one calendar home `/dav/calendars/` holding the kept calendars as
  `/dav/calendars/<source>--<slug>/`. PROPFIND and REPORT on a calendar, and GET on its events, are forwarded live
  to the upstream calendar, with every href rewritten both ways. Nothing is stored.
- Read-only everywhere: the privileges say read, and every write method answers 403 without reaching a source.
- One client account (HTTP Basic). Only mapped calendars are ever forwarded: any other path is a 404 that never
  reaches a source.
- Failed sign-ins are counted per client address: an address that fails too often gets 429 for a while, without its
  password being checked. X-Forwarded-For only counts from a trusted proxy.

Everything is in this one file on purpose. Logs never carry a URL, a calendar name, a user name or a password.
"""

import hashlib
import hmac
import ipaddress
import logging
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

import requests
import yaml
from flask import Flask, Response, request
from lxml import etree
from urllib3.util import parse_url
from werkzeug.exceptions import MethodNotAllowed, RequestEntityTooLarge

VERSION = "1.1.0"
USER_AGENT = f"moonie-caldav/{VERSION}"
log = logging.getLogger("moonie-caldav")

D = "DAV:"
C = "urn:ietf:params:xml:ns:caldav"
CS = "http://calendarserver.org/ns/"
ICAL = "http://apple.com/ns/ical/"
NSMAP = {"d": D, "c": C, "cs": CS, "ical": ICAL}

DEFAULT_CONFIG = "/config/config.yaml"
DEFAULT_PASSWORD_FILE = "/run/secrets/client_password"
CLIENT_PASSWORD_MIN = 16
MAX_REDIRECTS = 5
FAILED_RETRY_SECONDS = 30
REALM = "Moonie CalDAV"
# Failed sign-ins: the longest lockout, and how long strikes are remembered after a lockout ends
LOGIN_LOCKOUT_MAX = 3600
# Addresses the login limiter tracks at most: about 200 bytes each, so some 2 MiB when full
LOGIN_MAX_ENTRIES = 10_000

READ_METHODS = ("OPTIONS", "GET", "HEAD", "PROPFIND", "REPORT")
# Every write method of HTTP, WebDAV (RFC 4918, 3253, 3744, 5842) and CalDAV: refused, never forwarded
WRITE_METHODS = (
    "PUT",
    "DELETE",
    "POST",
    "PATCH",
    "MKCOL",
    "MKCALENDAR",
    "PROPPATCH",
    "MOVE",
    "COPY",
    "LOCK",
    "UNLOCK",
    "ACL",
    "BIND",
    "UNBIND",
    "REBIND",
    "ORDERPATCH",
    "MKWORKSPACE",
    "VERSION-CONTROL",
    "CHECKOUT",
    "CHECKIN",
    "UNCHECKOUT",
)
# Upstream statuses whose DAV:error body a client needs (an expired sync token, a bad filter), passed on sanitized
PASSED_STATUSES = (400, 403, 404, 409, 412, 415, 507)

SOURCE_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.A)
# A plain host name: dot-separated labels of letters, digits, `-` and `_` (Docker service names use it), each
# starting and ending with a letter or digit; no trailing dot. An IP literal is checked apart
HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9_-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9_-]*[a-z0-9])?)*", re.A)
# An explicit port: 1 to 65535 (urlsplit refuses the larger ones), without a leading zero
PORT = re.compile(r"[1-9][0-9]{0,4}", re.A)
CONTROLS = re.compile(r"[\x00-\x1f\x7f]")
# What urlsplit and urllib3 may read differently in a URL: a backslash, a space or a control character
AMBIGUOUS_URL = re.compile(r"[\x00-\x20\x7f\\]")
SLUG_JUNK = re.compile(r"[^a-z0-9._-]+", re.A)
# What an address in a log line may hold: a client-sent X-Forwarded-For cannot forge a line or carry text
ADDRESS_JUNK = re.compile(r"[^0-9A-Za-z.:\[\]-]+", re.A)
DOCTYPE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.I)
# Characters kept as they are in an event's URL; everything else is percent-encoded. No `;` or `=`: some servers
# read `..;x` as a path parameter after `..`
URL_SAFE = "@:+!$&'()*,-._~"


def q(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}"


# The only reports forwarded
REPORT_TAGS = (q(C, "calendar-query"), q(C, "calendar-multiget"), q(D, "sync-collection"))


# --- Safe XML ------------------------------------------------------------------------------------------------------


class BadXml(Exception):
    """A body that is not plain, safe XML."""


def xml_parser() -> etree.XMLParser:
    # No DTD, no entity expansion, no network: a body that declares one is refused before it gets here anyway
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )


def parse_xml(data: bytes) -> etree._Element:
    """A client's body: any DOCTYPE or ENTITY declaration in its bytes is refused before parsing, then the checks of
    parse_upstream apply."""
    if DOCTYPE.search(data):
        raise BadXml("doctype")
    return parse_upstream(data)


def parse_upstream(data: bytes) -> etree._Element:
    """A source's answer. No byte scan: an event may carry `<!DOCTYPE html` in a CDATA section, and refusing it
    would fail its calendar for good. The hardened parser and the doctype and entity checks below still apply."""
    try:
        root = etree.fromstring(data, parser=xml_parser())
    except (etree.XMLSyntaxError, ValueError) as error:
        raise BadXml("syntax") from error
    # Catches a declaration hidden from the byte scan (UTF-16, for example)
    docinfo = root.getroottree().docinfo
    if docinfo.doctype or docinfo.internalDTD is not None:
        raise BadXml("doctype")
    if any(isinstance(node, etree._Entity) for node in root.iter()):
        raise BadXml("entity")
    return root


def serialize(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="utf-8")


# --- Configuration -------------------------------------------------------------------------------------------------


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Selector:
    match: str
    name: str | None = None


@dataclass(frozen=True)
class SourceConfig:
    name: str
    url: str
    username: str
    password: str = field(repr=False)
    verify_tls: bool
    selectors: tuple[Selector, ...]
    # Hosts besides the url's own that the source may send us to (iCloud keeps the calendar home on another host)
    allowed_hosts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Settings:
    sources: tuple[SourceConfig, ...]
    cache_seconds: int = 300
    timeout_seconds: float = 20.0
    # 4 MiB. An answer is held whole, then parsed: the lxml tree takes about six times the raw bytes, and the
    # rewritten copy adds more, so one answer at the cap costs some 40 to 60 MiB. Eight threads all at the cap at
    # once could still pass the container's 256 MiB; real answers are far smaller (clients fetch events in multiget
    # batches). Raise the cap only with mem_limit.
    max_upstream_bytes: int = 4 << 20
    # Failed sign-ins an address may make in login_window_seconds before it is locked out (0 turns the limit off)
    login_failures: int = 5
    login_window_seconds: int = 300
    # Peers whose X-Forwarded-For is believed: the reverse proxies in front of the app. None by default
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()


def read_secret(path: Path) -> str:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise ConfigError(f"cannot read the secret file {path.name} ({type(error).__name__})") from None
    if not value:
        raise ConfigError(f"the secret file {path.name} is empty")
    return value


def number(raw: dict, key: str, default, low, high, kind=int):
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise ConfigError(f"{key} must be a number from {low} to {high}")
    return kind(value)


def parse_selector(raw, where: str) -> Selector:
    if isinstance(raw, str) and raw.strip():
        return Selector(raw.strip())
    if isinstance(raw, dict) and set(raw) <= {"match", "name"} and isinstance(raw.get("match"), str):
        name = raw.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip() or CONTROLS.search(name)):
            raise ConfigError(f"{where}: name must be a non-empty text")
        if raw["match"].strip():
            return Selector(raw["match"].strip(), name.strip() if name else None)
    raise ConfigError(f"{where}: a calendar is a text, or a mapping with `match` and an optional `name`")


def parse_source(raw, index: int, base: Path) -> SourceConfig:
    where = f"sources[{index}]"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a mapping")
    known = {"name", "url", "username", "password_file", "verify_tls", "calendars", "allowed_hosts"}
    if set(raw) - known:
        raise ConfigError(f"{where}: unknown keys {sorted(set(raw) - known)}")
    name = raw.get("name")
    if not isinstance(name, str) or not SOURCE_NAME.fullmatch(name) or len(name) > 32:
        raise ConfigError(f"{where}: name must be lowercase letters and digits joined by single dashes, 32 at most")
    url = raw.get("url")
    # The same host and port rules as allowed(): a url it would refuse would load, then refuse every request
    parts = urlsplit(url) if isinstance(url, str) and plain_host(url) else None
    if not parts or parts.scheme not in ("http", "https") or parts.query:
        raise ConfigError(
            f"{where}: url must be an http(s) URL without credentials or query, on a plain host name (letters, "
            "digits, `-` and `_`, no trailing dot) or an IP address without a zone, with an optional port 1 to 65535 "
            "written without a leading zero"
        )
    username = raw.get("username")
    if not isinstance(username, str) or not username:
        raise ConfigError(f"{where}: username is required")
    # A file only: an environment variable shows in `docker inspect` and in every child process
    if not isinstance(raw.get("password_file"), str) or not raw["password_file"]:
        raise ConfigError(f"{where}: password_file must be the path of the file holding the password")
    password = read_secret(base / raw["password_file"])
    verify = raw.get("verify_tls", True)
    if not isinstance(verify, bool):
        raise ConfigError(f"{where}: verify_tls must be true or false")
    hosts = raw.get("allowed_hosts", [])
    if not isinstance(hosts, list) or not all(
        isinstance(h, str) and HOSTNAME.fullmatch(h.removeprefix("*.")) for h in hosts
    ):
        raise ConfigError(
            f"{where}: allowed_hosts lists lowercase plain host names (letters, digits, `-` and `_`, no trailing dot "
            "and no port), or *. and such a domain"
        )
    calendars = raw.get("calendars")
    if not isinstance(calendars, list) or not calendars:
        raise ConfigError(f"{where}: calendars must list at least one calendar")
    selectors = tuple(parse_selector(item, f"{where}.calendars[{n}]") for n, item in enumerate(calendars))
    return SourceConfig(name, url, username, password, verify, selectors, tuple(hosts))


def parse_networks(raw) -> tuple:
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ConfigError("trusted_proxies lists IP addresses or networks (203.0.113.7, 2001:db8::/64)")
    try:
        return tuple(ipaddress.ip_network(item.strip(), strict=False) for item in raw)
    except ValueError:
        raise ConfigError("trusted_proxies lists IP addresses or networks (203.0.113.7, 2001:db8::/64)") from None


SETTINGS_KEYS = {
    "sources",
    "cache_seconds",
    "timeout_seconds",
    "max_upstream_bytes",
    "login_failures",
    "login_window_seconds",
    "trusted_proxies",
}


def load_settings(path: Path) -> Settings:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read the configuration file ({type(error).__name__})") from None
    except yaml.YAMLError:
        raise ConfigError("the configuration file is not valid YAML") from None
    if not isinstance(raw, dict) or set(raw) - SETTINGS_KEYS:
        raise ConfigError(f"the configuration holds {', '.join(sorted(SETTINGS_KEYS))} only")
    sources = raw.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ConfigError("sources must list at least one source")
    parsed = tuple(parse_source(item, n, path.parent) for n, item in enumerate(sources))
    names = [source.name for source in parsed]
    if len(set(names)) != len(names):
        raise ConfigError("two sources share a name")
    return Settings(
        sources=parsed,
        cache_seconds=number(raw, "cache_seconds", 300, 0, 86400),
        timeout_seconds=number(raw, "timeout_seconds", 20, 1, 300, float),
        max_upstream_bytes=number(raw, "max_upstream_bytes", 4 << 20, 1 << 20, 1 << 30),
        login_failures=number(raw, "login_failures", 5, 0, 1000),
        login_window_seconds=number(raw, "login_window_seconds", 300, 1, 86400),
        trusted_proxies=parse_networks(raw.get("trusted_proxies", [])),
    )


# --- Failed sign-ins -----------------------------------------------------------------------------------------------


def parse_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """An address as a peer or an X-Forwarded-For entry gives it (`[v6]:port` and `v4:port` too), or None."""
    text = text.strip()
    if text.startswith("["):
        text = text[1:].partition("]")[0]
    elif text.count(":") == 1:
        text = text.partition(":")[0]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def client_key(peer: str | None, forwarded: list[str], trusted: tuple) -> str:
    """The address a failed sign-in is counted against.

    The peer, unless it is a trusted proxy: then X-Forwarded-For is walked from the right, past every trusted hop, to
    the first address a trusted hop vouches for. Entries left of it are the client's own and may be forged. An IPv6
    client counts as its /64, the block one subscriber usually holds."""
    address = parse_ip(peer or "")
    if address is None:
        return ADDRESS_JUNK.sub("", peer or "")[:64] or "-"

    def is_trusted(ip) -> bool:
        return any(ip in network for network in trusted)

    if is_trusted(address):
        entries = [entry for value in forwarded for entry in value.split(",")]
        for entry in reversed(entries):
            hop = parse_ip(entry)
            if hop is None:
                break
            address = hop
            if not is_trusted(hop):
                break
    if isinstance(address, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


@dataclass
class Strikes:
    failures: int = 0
    window_start: float = 0.0
    lockouts: int = 0
    locked_until: float = 0.0

    def expires(self, window: float) -> float:
        if self.lockouts:
            return max(self.window_start + window, self.locked_until + LOGIN_LOCKOUT_MAX)
        return self.window_start + window


@dataclass
class Attempt:
    """One sign-in attempt, counted as a failed one before its password is checked (see LoginLimiter.attempt)."""

    key: str
    # Seconds the address stays locked out: the attempt is refused, and not counted
    wait: int = 0
    # Seconds of the lockout this attempt started, else 0
    lockout: int = 0
    # The strikes it was counted on (the address's own, or the shared budget), None when not counted
    strikes: Strikes | None = None
    locked_until: float = 0.0


class LoginLimiter:
    """Failed sign-ins per client address, in a bounded table.

    `failures` failures within `window` seconds lock the address out for `window` seconds, doubled at each new
    lockout up to LOGIN_LOCKOUT_MAX (or the window, if longer). An address is forgotten once its window has passed and,
    after a lockout, LOGIN_LOCKOUT_MAX more seconds.

    An attempt is counted as a failure when it starts, under the same lock as the lockout check, and a success takes
    it back: parallel requests cannot all pass the check before any of them is counted. A success resets the failures
    of its address but keeps its lockouts, so a client sharing an attacker's address does not wipe the doubling.

    Addresses that never had a lockout sit in `fresh`, least recently failed first; addresses with a lockout, current
    or past, sit in `marked` and are never evicted, else an attacker with more addresses than the table holds would
    wipe its own history. A full table drops expired entries (at most once a second), then the head of `fresh`. When
    every entry is marked, the addresses the table cannot hold share one budget, `overflow`, counted like one
    address: once it is locked out, so is every address the table does not hold."""

    def __init__(self, failures=5, window=300, max_entries=LOGIN_MAX_ENTRIES, clock=time.monotonic) -> None:
        self.failures = failures
        self.window = window
        self.max_entries = max_entries
        self.clock = clock
        self.fresh: OrderedDict[str, Strikes] = OrderedDict()
        self.marked: dict[str, Strikes] = {}
        self.overflow = Strikes()
        self.lock = threading.Lock()
        self.swept = float("-inf")

    def __len__(self) -> int:
        return len(self.fresh) + len(self.marked)

    def strikes(self, key: str) -> Strikes | None:
        entry = self.fresh.get(key)
        return entry if entry is not None else self.marked.get(key)

    def forget(self, key: str) -> None:
        self.fresh.pop(key, None)
        self.marked.pop(key, None)

    def retry_after(self, key: str) -> int:
        """Seconds the address stays locked out, 0 when it may sign in."""
        if not self.failures:
            return 0
        with self.lock:
            now = self.clock()
            entry = self.strikes(key)
            until = (entry if entry is not None else self.overflow).locked_until
            return math.ceil(until - now) if until > now else 0

    def attempt(self, key: str, enforce: bool = True) -> Attempt:
        """Check the address and count a sign-in attempt as failed, in one step.

        A locked out address gets its wait and is not counted. With enforce False the wait is never given: the
        attempt is counted while the address is not locked out, and passes anyway."""
        if not self.failures:
            return Attempt(key)
        with self.lock:
            now = self.clock()
            entry = self.strikes(key)
            if entry is not None and entry.expires(self.window) <= now:
                self.forget(key)
                entry = None
            if entry is None:
                if self.overflow.lockouts and self.overflow.expires(self.window) <= now:
                    self.overflow = Strikes()
                if self.overflow.locked_until <= now and self.make_room(now):
                    entry = self.fresh[key] = Strikes(window_start=now)
                else:
                    entry = self.overflow
            if entry.locked_until > now:
                return Attempt(key, wait=math.ceil(entry.locked_until - now) if enforce else 0)
            if key in self.fresh:
                self.fresh.move_to_end(key)
            if entry.failures == 0 or now - entry.window_start >= self.window:
                entry.failures, entry.window_start = 0, now
            entry.failures += 1
            attempt = Attempt(key, strikes=entry)
            if entry.failures < self.failures:
                return attempt
            entry.lockouts += 1
            longest = max(LOGIN_LOCKOUT_MAX, self.window)
            lockout = min(self.window * 2 ** min(entry.lockouts - 1, 32), longest)
            entry.failures, entry.locked_until = 0, now + lockout
            if key in self.fresh:
                self.marked[key] = self.fresh.pop(key)
            attempt.lockout, attempt.locked_until = lockout, entry.locked_until
            return attempt

    def failed(self, key: str) -> int:
        """Count a failed sign-in. Returns the seconds of the lockout it starts, else 0."""
        return self.attempt(key).lockout

    def succeeded(self, attempt: Attempt) -> None:
        """The attempt signed in: take back its count, and reset the failures of its address."""
        entry = attempt.strikes
        if entry is None:
            return
        with self.lock:
            lifted = attempt.lockout and entry.locked_until == attempt.locked_until
            if lifted:
                # The attempt that reached the limit had the right password: the lockout it started is lifted
                entry.locked_until = 0.0
                entry.lockouts -= 1
            if entry is self.overflow:
                # Shared with every address the table cannot hold: only this attempt's own count is taken back
                entry.failures = self.failures - 1 if lifted else max(entry.failures - 1, 0)
                return
            if self.strikes(attempt.key) is not entry:
                return
            entry.failures = 0
            if not entry.lockouts:
                self.forget(attempt.key)

    def sweep(self) -> None:
        with self.lock:
            self.drop_expired(self.clock())

    def drop_expired(self, now: float) -> None:
        self.swept = now
        for table in (self.fresh, self.marked):
            for key in [k for k, entry in table.items() if entry.expires(self.window) <= now]:
                del table[key]

    def make_room(self, now: float) -> bool:
        """Room for one more address: False when every entry has a lockout, which is never evicted."""
        if len(self) < self.max_entries:
            return True
        # A full sweep at most once a second: a flood of new addresses must not cost a full scan each
        if now - self.swept >= 1:
            self.drop_expired(now)
        if len(self) < self.max_entries:
            return True
        if self.fresh:
            self.fresh.popitem(last=False)
            return True
        return False


# --- Upstream sources ----------------------------------------------------------------------------------------------


class UpstreamError(Exception):
    """A source that failed: unreachable, too slow, refused our account or answered nonsense. Never shown."""


class Unavailable(Exception):
    """A source never discovered yet: its calendars are unknown, so a client must retry rather than see them gone."""


@dataclass
class Upstream:
    status: int
    headers: dict
    content: bytes


@dataclass
class Calendar:
    id: str
    source: "Source"
    url: str
    name_override: str | None
    # The calendar's D:response from the last discovery, served when the source is down
    snapshot: bytes


@dataclass
class Listed:
    url: str
    displayname: str
    segment: str
    components: tuple[str, ...]
    response: etree._Element


DISCOVERY_PROPS = (
    q(D, "resourcetype"),
    q(D, "displayname"),
    q(C, "supported-calendar-component-set"),
    q(CS, "getctag"),
    q(D, "sync-token"),
    q(ICAL, "calendar-color"),
    q(C, "calendar-description"),
    q(C, "calendar-timezone"),
)


def propfind_body(*tags: str) -> bytes:
    root = etree.Element(q(D, "propfind"), nsmap=NSMAP)
    prop = etree.SubElement(root, q(D, "prop"))
    for tag in tags:
        etree.SubElement(prop, tag)
    return serialize(root)


def origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    default = {"http": 80, "https": 443}.get(parts.scheme.lower())
    return parts.scheme.lower(), (parts.hostname or "").lower(), parts.port or default


def join(base: str, href: str) -> str:
    """An upstream href made absolute; a malformed one (a bad IPv6 literal) is the source's error, not ours."""
    try:
        return urljoin(base, href)
    except ValueError:
        raise UpstreamError("malformed href") from None


def first_href(root: etree._Element, prop: str) -> str | None:
    node = root.find(f".//{q(D, 'prop')}/{prop}/{q(D, 'href')}")
    return node.text.strip() if node is not None and node.text and node.text.strip() else None


def slugify(segment: str) -> str:
    slug = SLUG_JUNK.sub("-", segment.lower()).strip("-.")[:48].strip("-.")
    return slug or "calendar"


def valid_name(name: str) -> bool:
    """An event's resource name, already percent-decoded: one path segment, nothing that could walk out of it."""
    return (
        0 < len(name) <= 255
        and name not in (".", "..")
        and not CONTROLS.search(name)
        and not any(char in name for char in "/\\%")
    )


def is_ip_literal(host: str) -> bool:
    """An IPv4 or IPv6 address, without an IPv6 zone (`%eth0`), which names an interface of this machine."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return "%" not in host


def plain_host(url: str) -> str | None:
    """The lowercase host of a URL whose authority urlsplit and urllib3 read the same and that holds only a plain host
    name or an IP literal (no zone) and an optional port 1 to 65535 without a leading zero; else None.

    The host is checked with urlsplit but the request is sent by urllib3, and the two read some URLs differently
    (`https://evil\\@good/` is good to one, evil to the other). So a URL either could misread is refused: a
    backslash, whitespace, a control character, user info, a non-ASCII host, or any disagreement between the two on
    the host or the port. allowed() and the configuration's url check share it."""
    if AMBIGUOUS_URL.search(url) or any(char.isspace() for char in url):
        return None
    try:
        parts = urlsplit(url)
        sent = parse_url(url)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if "@" in parts.netloc or not host.isascii() or sent.port != port:
        return None
    if not (HOSTNAME.fullmatch(host) or is_ip_literal(host)):
        return None
    # The text after the host: "" without a port, ":443" with one ("host:" and ":0443" are refused)
    after_host = parts.netloc.rpartition("]")[2] if parts.netloc.startswith("[") else parts.netloc
    if ":" in after_host and not PORT.fullmatch(after_host.partition(":")[2]):
        return None
    if (sent.host or "").lower().removeprefix("[").removesuffix("]") != host:
        return None
    return host


class Source:
    def __init__(self, config: SourceConfig, settings: Settings) -> None:
        self.config = config
        self.settings = settings
        self.session = requests.Session()
        self.session.auth = (config.username, config.password)
        self.session.verify = config.verify_tls
        # No proxy variables and no .netrc: the configuration alone says where requests go
        self.session.trust_env = False
        self.session.headers["User-Agent"] = USER_AGENT
        self.lock = threading.Lock()
        # The last host refused as off-origin, shown by `just calendars` only (never logged)
        self.refused_host: str | None = None
        self.calendars: list[Calendar] = []
        self.home: str | None = None
        self.expires = 0.0
        # True once a discovery succeeded; one thread at a time refreshes, the others serve the last list
        self.discovered = False
        self.refreshing = False

    @property
    def name(self) -> str:
        return self.config.name

    def allowed(self, url: str) -> bool:
        """A URL a source may send us to, with its credentials: the configured url's host (any port) or one of
        allowed_hosts, over https, or http when the configured url is http itself (never a downgrade).

        The host and port must pass plain_host(), before any comparison with the configured host or a wildcard."""
        host = plain_host(url)
        if host is None:
            return False
        scheme = urlsplit(url).scheme.lower()
        if scheme != "https" and not (scheme == "http" and urlsplit(self.config.url).scheme == "http"):
            return False
        if host == (urlsplit(self.config.url).hostname or "").lower():
            return True
        return any(
            host == pattern or (pattern.startswith("*.") and host.endswith(pattern[1:]))
            for pattern in self.config.allowed_hosts
        )

    def request(
        self,
        method: str,
        url: str,
        body: bytes | None = None,
        headers: dict | None = None,
        deadline: float | None = None,
    ) -> Upstream:
        """One upstream request, bounded in time as a whole: by `deadline`, else by timeout_seconds from now."""
        if not self.allowed(url):
            # The source's name only: the refused address may name a person or a deployment
            log.warning("source %s: a request off the source's origin was refused", self.name)
            try:
                self.refused_host = urlsplit(url).hostname
            except ValueError:
                self.refused_host = None
            raise UpstreamError("off origin")
        if deadline is None:
            deadline = time.monotonic() + self.settings.timeout_seconds
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UpstreamError("timeout")
        sent = dict(headers or {})
        if body is not None:
            sent["Content-Type"] = "application/xml; charset=utf-8"
        try:
            with self.session.request(
                method,
                url,
                data=body,
                headers=sent,
                timeout=remaining,
                allow_redirects=False,
                stream=True,
            ) as response:
                chunks, size = [], 0
                for chunk in response.iter_content(65536):
                    size += len(chunk)
                    if size > self.settings.max_upstream_bytes:
                        raise UpstreamError("too large")
                    if time.monotonic() > deadline:
                        raise UpstreamError("timeout")
                    chunks.append(chunk)
                return Upstream(response.status_code, dict(response.headers), b"".join(chunks))
        except requests.RequestException as error:
            raise UpstreamError(type(error).__name__) from None

    def propfind(self, url: str, body: bytes, depth: str, deadline: float) -> tuple[str, etree._Element]:
        """A discovery PROPFIND, following redirects (the method kept): the final URL and the multistatus."""
        for _ in range(MAX_REDIRECTS + 1):
            answer = self.request("PROPFIND", url, body, {"Depth": depth}, deadline)
            if answer.status in (301, 302, 303, 307, 308) and answer.headers.get("Location"):
                url = join(url, answer.headers["Location"])
                continue
            if answer.status != 207:
                raise UpstreamError(f"status {answer.status}")
            try:
                root = parse_upstream(answer.content)
            except BadXml:
                raise UpstreamError("xml") from None
            if root.tag != q(D, "multistatus"):
                raise UpstreamError("not a multistatus")
            return url, root
        raise UpstreamError("redirects")

    def discover(self) -> tuple[str, list[Listed]]:
        """The calendar home and every calendar in it. The whole discovery fits in timeout_seconds."""
        deadline = time.monotonic() + self.settings.timeout_seconds
        start = self.config.url
        candidates = [start]
        if urlsplit(start).path in ("", "/"):
            candidates.insert(0, urljoin(start, "/.well-known/caldav"))
        principal = None
        for candidate in candidates:
            try:
                url, root = self.propfind(candidate, propfind_body(q(D, "current-user-principal")), "0", deadline)
            except UpstreamError:
                continue
            href = first_href(root, q(D, "current-user-principal"))
            if href:
                principal = join(url, href)
                break
        if principal is None:
            raise UpstreamError("no principal")
        url, root = self.propfind(principal, propfind_body(q(C, "calendar-home-set")), "0", deadline)
        href = first_href(root, q(C, "calendar-home-set"))
        if not href:
            raise UpstreamError("no calendar home")
        home, root = self.propfind(join(url, href), propfind_body(*DISCOVERY_PROPS), "1", deadline)
        listed, malformed = [], 0
        for response in root.findall(q(D, "response")):
            href_node = response.find(q(D, "href"))
            ok = [p for p in response.findall(q(D, "propstat")) if " 200 " in (p.findtext(q(D, "status")) or "")]
            props = [prop for propstat in ok for prop in propstat.findall(q(D, "prop"))]
            if href_node is None or not href_node.text:
                continue
            if not any(prop.find(f"{q(D, 'resourcetype')}/{q(C, 'calendar')}") is not None for prop in props):
                continue
            try:
                calendar_url = join(home, href_node.text.strip())
            except UpstreamError:
                # This calendar only: the others of the home are still served
                malformed += 1
                continue
            if not calendar_url.endswith("/"):
                calendar_url += "/"
            if not self.allowed(calendar_url):
                log.warning("source %s: a calendar off the source's origin was left out", self.name)
                continue
            path = unquote(urlsplit(calendar_url).path)
            displayname = next(
                (p.findtext(q(D, "displayname")) for p in props if p.find(q(D, "displayname")) is not None), ""
            )
            components = tuple(
                comp.get("name", "")
                for prop in props
                for comp in prop.iterfind(f"{q(C, 'supported-calendar-component-set')}/{q(C, 'comp')}")
            )
            listed.append(
                Listed(
                    calendar_url, (displayname or "").strip(), path.rstrip("/").rsplit("/", 1)[-1], components, response
                )
            )
        if malformed:
            log.warning("source %s: %d calendars with a malformed address left out", self.name, malformed)
        return home, listed

    def select(self, listed: list[Listed]) -> list[tuple[Listed, str | None]]:
        """The calendars the selectors name, by the last segment of their address only: a display name can be
        renamed or shared by several calendars. A selector matching several calendars keeps none of them."""
        kept: dict[str, tuple[Listed, str | None]] = {}
        for number, selector in enumerate(self.config.selectors, 1):
            matches = [item for item in listed if item.segment == selector.match]
            # The selector's text may be a person's name: only its position is logged
            if not matches:
                log.warning("source %s: calendar selector %d matches no calendar", self.name, number)
            elif len(matches) > 1:
                log.warning(
                    "source %s: calendar selector %d matches %d calendars, none kept", self.name, number, len(matches)
                )
            else:
                kept.setdefault(matches[0].url, (matches[0], selector.name))
        return list(kept.values())

    def refresh(self) -> None:
        home, listed = self.discover()
        kept = self.select(listed)
        # An id is its slug, or, when two kept calendars share a slug, the slug and a short hash of the calendar's
        # address: it never depends on the order the server lists calendars in, or on the other calendars' ids
        slugs = {item.url: f"{self.name}--{slugify(item.segment)}" for item, _ in kept}
        ids = {
            url: slug
            if list(slugs.values()).count(slug) == 1
            else f"{slug}-{hashlib.sha256(url.encode()).hexdigest()[:8]}"
            for url, slug in slugs.items()
        }
        calendars = [
            Calendar(ids[item.url], self, item.url, override, etree.tostring(item.response)) for item, override in kept
        ]
        with self.lock:
            self.home, self.calendars, self.discovered = home, calendars, True
        log.info("source %s: %d calendars kept of %d", self.name, len(calendars), len(listed))

    def current(self) -> list[Calendar]:
        """The kept calendars, discovered again once the cache has expired. One thread refreshes while the others
        serve the last list; a failed discovery keeps it. Raises Unavailable while no discovery ever succeeded."""
        with self.lock:
            claimed = time.monotonic() >= self.expires and not self.refreshing
            if claimed:
                self.refreshing = True
        if claimed:
            wait = min(FAILED_RETRY_SECONDS, self.settings.cache_seconds)
            try:
                self.refresh()
                wait = self.settings.cache_seconds
            except UpstreamError as error:
                log.warning("source %s: discovery failed (%s)", self.name, error)
            finally:
                with self.lock:
                    self.refreshing = False
                    self.expires = time.monotonic() + wait
        with self.lock:
            if not self.discovered:
                raise Unavailable(self.name)
            return list(self.calendars)


# --- Href mapping and multistatus rewriting ------------------------------------------------------------------------

PRINCIPAL = "/dav/principal/"
HOME = "/dav/calendars/"


def local_calendar(calendar: Calendar) -> str:
    return f"{HOME}{calendar.id}/"


class Mapper:
    """Upstream hrefs of some calendars to local ones, and back. Anything else maps to nothing."""

    def __init__(self, base: str, calendars: list[Calendar]) -> None:
        self.base = base
        self.calendars = calendars

    def to_local(self, href: str) -> tuple[str, Calendar, str | None] | None:
        """(local href, its calendar, the event's name or None for the calendar itself). A malformed href (a bad
        IPv6 literal or port) maps to nothing, like a foreign one."""
        try:
            return self.map(href)
        except ValueError:
            return None

    def map(self, href: str) -> tuple[str, Calendar, str | None] | None:
        url = urljoin(self.base, href.strip())
        parts = urlsplit(url)
        if parts.query or parts.fragment:
            return None
        path = unquote(parts.path)
        for calendar in self.calendars:
            if origin(url) != origin(calendar.url):
                continue
            root = unquote(urlsplit(calendar.url).path)
            if path in (root, root.rstrip("/")):
                return local_calendar(calendar), calendar, None
            if path.startswith(root) and valid_name(path[len(root) :]):
                name = path[len(root) :]
                return local_calendar(calendar) + quote(name, safe=URL_SAFE), calendar, name
        return None


# The only properties of a calendar or an event taken from a source; any other is left out, or answered 404 when
# asked for. owner, current-user-principal and current-user-privilege-set are the proxy's own (common_props).
UPSTREAM_PROPS = {
    q(D, "resourcetype"),
    q(D, "displayname"),
    q(CS, "getctag"),
    q(D, "sync-token"),
    q(D, "getetag"),
    q(D, "getcontenttype"),
    q(D, "getlastmodified"),
    q(D, "getcontentlength"),
    q(C, "calendar-data"),
    q(C, "supported-calendar-component-set"),
    q(ICAL, "calendar-color"),
    q(ICAL, "calendar-order"),
    q(C, "calendar-description"),
    q(C, "calendar-timezone"),
    q(D, "supported-report-set"),
    q(C, "schedule-calendar-transp"),
}


def privilege_set() -> etree._Element:
    element = etree.Element(q(D, "current-user-privilege-set"), nsmap=NSMAP)
    for name in ("read", "read-current-user-privilege-set"):
        etree.SubElement(etree.SubElement(element, q(D, "privilege")), q(D, name))
    return element


def href_prop(tag: str, href: str) -> etree._Element:
    element = etree.Element(tag, nsmap=NSMAP)
    etree.SubElement(element, q(D, "href")).text = href
    return element


def text_prop(tag: str, text: str) -> etree._Element:
    element = etree.Element(tag, nsmap=NSMAP)
    element.text = text
    return element


def resourcetype(*tags: str) -> etree._Element:
    element = etree.Element(q(D, "resourcetype"), nsmap=NSMAP)
    for tag in tags:
        etree.SubElement(element, tag)
    return element


def common_props() -> dict[str, etree._Element]:
    return {
        q(D, "current-user-principal"): href_prop(q(D, "current-user-principal"), PRINCIPAL),
        q(D, "owner"): href_prop(q(D, "owner"), PRINCIPAL),
        q(D, "current-user-privilege-set"): privilege_set(),
    }


class Wanted:
    """The properties a PROPFIND or REPORT asks for: a list, all of them, or only their names."""

    def __init__(self, mode: str, tags: tuple[str, ...] = ()) -> None:
        self.mode, self.tags = mode, tags

    @classmethod
    def of(cls, root: etree._Element | None) -> "Wanted":
        if root is None:
            return cls("allprop")
        if root.find(q(D, "propname")) is not None:
            return cls("propname")
        prop = root.find(q(D, "prop"))
        if prop is not None:
            return cls("prop", tuple(child.tag for child in prop if isinstance(child.tag, str)))
        return cls("allprop")

    def wants(self, tag: str) -> bool:
        return self.mode == "allprop" or tag in self.tags


def propstat(status: str, props: list[etree._Element]) -> etree._Element:
    element = etree.Element(q(D, "propstat"), nsmap=NSMAP)
    prop = etree.SubElement(element, q(D, "prop"))
    for item in props:
        prop.append(item)
    etree.SubElement(element, q(D, "status")).text = f"HTTP/1.1 {status}"
    return element


def build_response(href: str, found: list[etree._Element], wanted: Wanted, others=()) -> etree._Element:
    """A D:response: the found props in 200, the wanted ones missing in 404, plus other propstats kept as they are."""
    if wanted.mode == "propname":
        found = [etree.Element(item.tag, nsmap=NSMAP) for item in found]
    response = etree.Element(q(D, "response"), nsmap=NSMAP)
    etree.SubElement(response, q(D, "href")).text = href
    groups = {status: list(group) for status, group in others}
    present = {item.tag for item in found} | {item.tag for group in groups.values() for item in group}
    missing = [etree.Element(tag, nsmap=NSMAP) for tag in wanted.tags if tag not in present]
    if wanted.mode == "prop" and missing:
        # Joined to the source's own 404 propstat when it has one: one propstat per status
        groups.setdefault("404 Not Found", []).extend(missing)
    if found:
        response.append(propstat("200 OK", found))
    for status, group in groups.items():
        response.append(propstat(status, group))
    return response


def synthesized(href: str, props: dict[str, etree._Element], wanted: Wanted) -> etree._Element:
    return build_response(href, [prop for tag, prop in props.items() if wanted.wants(tag)], wanted)


def rewrite_response(
    response: etree._Element, mapper: Mapper, wanted: Wanted, only: Calendar | None = None
) -> etree._Element | None:
    """One upstream D:response with local hrefs and read-only privileges, or None when its href is not ours (or not
    in `only`, the calendar a request was sent to)."""
    mapped = [mapper.to_local(node.text or "") for node in response.findall(q(D, "href"))]
    mapped = [item for item in mapped if item and (only is None or item[1] is only)]
    if not mapped:
        return None
    href, calendar, name = mapped[0]
    status = response.findtext(q(D, "status"))
    if status is not None and response.find(q(D, "propstat")) is None:
        out = etree.Element(q(D, "response"), nsmap=NSMAP)
        for local, _, _ in mapped:
            etree.SubElement(out, q(D, "href")).text = local
        etree.SubElement(out, q(D, "status")).text = status.strip()
        return out
    found: list[etree._Element] = []
    others: dict[str, list[etree._Element]] = {}
    for stat in response.findall(q(D, "propstat")):
        code = (stat.findtext(q(D, "status")) or "").strip().removeprefix("HTTP/1.1 ").removeprefix("HTTP/1.0 ")
        for prop in stat.iterfind(f"{q(D, 'prop')}/*"):
            if not isinstance(prop.tag, str) or prop.tag not in UPSTREAM_PROPS:
                continue
            if name is None and calendar.name_override and prop.tag == q(D, "displayname"):
                continue
            prop = rewrite_hrefs(prop, mapper)
            if prop is None:
                continue
            if prop.tag == q(D, "supported-report-set"):
                prop = forwarded_reports(prop)
            if code.startswith("200"):
                found.append(prop)
            elif code and CONTROLS.search(code) is None:
                others.setdefault(code[:64], []).append(prop)
    extra = common_props()
    if name is None and calendar.name_override:
        extra[q(D, "displayname")] = text_prop(q(D, "displayname"), calendar.name_override)
    for tag, prop in extra.items():
        # A listed property is answered when asked; allprop and propname only get the display name override
        if (tag in wanted.tags) if wanted.mode == "prop" else tag == q(D, "displayname"):
            found.append(prop)
    return build_response(href, found, wanted, list(others.items()))


def forwarded_reports(prop: etree._Element) -> etree._Element:
    """A supported-report-set keeping only the reports the proxy forwards."""
    for item in prop.findall(q(D, "supported-report")):
        if not any(node.tag in REPORT_TAGS for node in item.iterfind(f"{q(D, 'report')}/*")):
            prop.remove(item)
    return prop


def rewrite_hrefs(prop: etree._Element, mapper: Mapper) -> etree._Element | None:
    """A copy of a property with its hrefs made local, or None when one of them points outside the kept calendars."""
    copy = etree.fromstring(etree.tostring(prop), parser=xml_parser())
    for node in copy.iter(q(D, "href")):
        mapped = mapper.to_local(node.text or "")
        if mapped is None:
            return None
        node.text = mapped[0]
    return copy


def rewrite_multistatus(
    root: etree._Element, mapper: Mapper, wanted: Wanted, only: Calendar | None = None
) -> list[etree._Element]:
    if root.tag != q(D, "multistatus"):
        raise UpstreamError("not a multistatus")
    out = [rewrite_response(response, mapper, wanted, only) for response in root.findall(q(D, "response"))]
    return [item for item in out if item is not None]


# --- HTTP ----------------------------------------------------------------------------------------------------------


def multistatus(responses: list[etree._Element], sync_token: str | None = None) -> Response:
    root = etree.Element(q(D, "multistatus"), nsmap=NSMAP)
    for item in responses:
        root.append(item)
    if sync_token is not None:
        etree.SubElement(root, q(D, "sync-token")).text = sync_token
    return Response(serialize(root), 207, content_type="application/xml; charset=utf-8")


def plain(status: int, text: str, **headers) -> Response:
    return Response(text + "\n", status, content_type="text/plain; charset=utf-8", headers=headers)


def dav_error(status: int, upstream: bytes) -> Response:
    """An upstream error passed on with only its precondition names, never its text."""
    root = etree.Element(q(D, "error"), nsmap=NSMAP)
    try:
        parsed = parse_upstream(upstream) if upstream.strip() else None
    except BadXml:
        parsed = None
    if parsed is not None and parsed.tag == q(D, "error"):
        for child in parsed:
            # Standard preconditions only: a server's own elements (Sabre's exception and message) say too much
            if isinstance(child.tag, str) and etree.QName(child).namespace in (D, C):
                etree.SubElement(root, child.tag)
    return Response(serialize(root), status, content_type="application/xml; charset=utf-8")


class Proxy:
    def __init__(self, settings: Settings, user: str, password: str, clock=time.monotonic) -> None:
        self.settings = settings
        self.limiter = LoginLimiter(settings.login_failures, settings.login_window_seconds, clock=clock)
        self.warned_untrusted_forwarding = False
        self.sources = [Source(config, settings) for config in settings.sources]
        # Digests only: compared in constant time whatever the lengths, and no password kept in memory as it is
        self.user = hashlib.sha256(user.encode("utf-8")).digest()
        self.password = hashlib.sha256(password.encode("utf-8")).digest()

    def calendar(self, ident: str) -> Calendar | None:
        prefix = ident.split("--", 1)[0]
        for source in self.sources:
            if source.name == prefix:
                return next((c for c in source.current() if c.id == ident), None)
        return None

    def client(self) -> tuple[str, bool]:
        """The current request's client, as the login limiter counts it, and whether its lockouts are enforced.

        X-Forwarded-For from a peer not in trusted_proxies, while trusted_proxies is empty, is most likely the
        reverse proxy of a setup that has not listed it yet: every client behind it shares the proxy's address, and
        one guesser would lock them all out. Its failures are counted and logged, but never locked out, until
        trusted_proxies is set. Once it is set, such a peer is a client like any other."""
        forwarded = request.headers.getlist("X-Forwarded-For")
        trusted = self.settings.trusted_proxies
        enforced = True
        if forwarded:
            peer = parse_ip(request.remote_addr or "")
            if peer is None or not any(peer in network for network in trusted):
                enforced = bool(trusted)
                if not self.warned_untrusted_forwarding:
                    self.warned_untrusted_forwarding = True
                    if enforced:
                        log.warning(
                            "X-Forwarded-For from a peer not in trusted_proxies: the login limit counts that peer, "
                            "so every client behind it shares one limit. List your reverse proxy in trusted_proxies"
                        )
                    else:
                        log.warning(
                            "X-Forwarded-For from a peer not in trusted_proxies: the login limit is not enforcing "
                            "lockouts for it, since every client behind it would share one limit. List your reverse "
                            "proxy in trusted_proxies"
                        )
        return client_key(request.remote_addr, forwarded, trusted), enforced

    def authorized(self) -> bool:
        auth = request.authorization
        if auth is None or auth.type != "basic":
            return False
        user = hashlib.sha256((auth.username or "").encode("utf-8")).digest()
        password = hashlib.sha256((auth.password or "").encode("utf-8")).digest()
        # Both compared every time, in constant time
        same_user = hmac.compare_digest(user, self.user)
        same_password = hmac.compare_digest(password, self.password)
        return same_user and same_password


def route(path: str) -> tuple[str, str | None, str | None]:
    """(kind, calendar id, event name) of a decoded request path. Anything unexpected is ("missing", None, None)."""
    missing = ("missing", None, None)
    if CONTROLS.search(path) or "\\" in path:
        return missing
    if path in ("/", "/dav", "/dav/"):
        return "root", None, None
    if path in ("/dav/principal", PRINCIPAL):
        return "principal", None, None
    if path in ("/dav/calendars", HOME):
        return "home", None, None
    if not path.startswith(HOME):
        return missing
    rest = path[len(HOME) :]
    ident, slash, name = rest.partition("/")
    if not ident or "--" not in ident:
        return missing
    if not name:
        return "calendar", ident, None
    if not valid_name(name):
        return missing
    return "event", ident, name


def depth_of(default: str = "1") -> str:
    """The Depth header: 0 or 1. Infinity, or no header, is served as 1, like SabreDAV does."""
    value = (request.headers.get("Depth") or default).strip().lower()
    return "0" if value == "0" else "1"


def request_xml() -> etree._Element | None:
    data = request.get_data(cache=False)
    if not data.strip():
        return None
    return parse_xml(data)


def create_app(proxy: Proxy, max_body_bytes: int = 1 << 20) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = max_body_bytes
    app.url_map.merge_slashes = False
    app.url_map.strict_slashes = False
    methods = list(READ_METHODS + WRITE_METHODS)

    def unauthorized() -> Response:
        return plain(401, "authentication required", **{"WWW-Authenticate": f'Basic realm="{REALM}", charset="UTF-8"'})

    def options() -> Response:
        return Response(
            b"",
            200,
            headers={"DAV": "1, 3, calendar-access", "Allow": ", ".join(READ_METHODS), "Content-Length": "0"},
        )

    def synthesized_props(kind: str, href: str) -> dict[str, etree._Element]:
        props = common_props()
        if kind == "principal":
            props[q(D, "resourcetype")] = resourcetype(q(D, "collection"), q(D, "principal"))
            props[q(D, "displayname")] = text_prop(q(D, "displayname"), "Moonie CalDAV")
            props[q(D, "principal-URL")] = href_prop(q(D, "principal-URL"), PRINCIPAL)
            props[q(C, "calendar-home-set")] = href_prop(q(C, "calendar-home-set"), HOME)
            # No scheduling address and no principal report: the account only reads
            props[q(C, "calendar-user-address-set")] = etree.Element(q(C, "calendar-user-address-set"), nsmap=NSMAP)
            props[q(D, "supported-report-set")] = etree.Element(q(D, "supported-report-set"), nsmap=NSMAP)
        elif kind == "home":
            props[q(D, "resourcetype")] = resourcetype(q(D, "collection"))
            props[q(D, "displayname")] = text_prop(q(D, "displayname"), "Calendars")
        else:
            props[q(D, "resourcetype")] = resourcetype(q(D, "collection"))
            props[q(D, "displayname")] = text_prop(q(D, "displayname"), "Moonie CalDAV")
            props[q(C, "calendar-home-set")] = href_prop(q(C, "calendar-home-set"), HOME)
        return props

    def source_listing(source: Source, wanted: Wanted, body: bytes) -> list[etree._Element]:
        """A source's kept calendars, their properties read live from its home; the last snapshot when it is down."""
        calendars = source.current()
        if not calendars:
            return []
        out = []
        mapper = Mapper(source.home or calendars[0].url, calendars)
        listed: dict[str, etree._Element] = {}
        try:
            answer = source.request("PROPFIND", source.home, body, {"Depth": "1"})
            if answer.status != 207:
                raise UpstreamError(f"status {answer.status}")
            for item in rewrite_multistatus(parse_upstream(answer.content), mapper, wanted):
                listed[item.findtext(q(D, "href"))] = item
        except (UpstreamError, BadXml) as error:
            log.warning("source %s: calendar list failed, last known one served (%s)", source.name, error)
        for calendar in calendars:
            href = local_calendar(calendar)
            if href not in listed:
                snapshot = etree.fromstring(calendar.snapshot, parser=xml_parser())
                listed[href] = rewrite_response(snapshot, mapper, wanted)
            out.append(listed[href])
        return out

    def home_listing(wanted: Wanted, body: bytes) -> list[etree._Element]:
        """Every source at once, so that slow sources cost the slowest one, not their sum. Raises Unavailable when
        one was never discovered: a partial list would make clients delete that source's calendars."""
        with ThreadPoolExecutor(max_workers=len(proxy.sources)) as pool:
            lists = list(pool.map(lambda source: source_listing(source, wanted, body), proxy.sources))
        return [item for items in lists for item in items]

    def forward(
        calendar: Calendar, method: str, body: bytes, wanted: Wanted, depth: str, name: str | None = None
    ) -> Response:
        """A PROPFIND or REPORT on a calendar, or with `name` a PROPFIND on one of its events, answered with the
        responses of that calendar (that event) only."""
        source = calendar.source
        url = calendar.url + quote(name, safe=URL_SAFE) if name is not None else calendar.url
        answer = source.request(method, url, body, {"Depth": depth})
        if answer.status != 207:
            return upstream_status(answer)
        try:
            root = parse_upstream(answer.content)
        except BadXml:
            raise UpstreamError("xml") from None
        token = root.findtext(q(D, "sync-token"))
        # Properties may point at any kept calendar of the source; the responses must belong to this one. A refresh
        # may have swapped in new Calendar objects since the request looked this one up: the mapper holds this very
        # object first, so `only` (an identity check) still matches it, and the others come from the current list
        with source.lock:
            others = [item for item in source.calendars if item.url != calendar.url]
        mapper = Mapper(calendar.url, [calendar, *others])
        responses = rewrite_multistatus(root, mapper, wanted, only=calendar)
        dropped = len(root.findall(q(D, "response"))) - len(responses)
        if dropped:
            # A count only: the hrefs may name other people's calendars
            log.info("source %s: %d upstream responses outside the calendar left out", source.name, dropped)
        if name is not None:
            event = local_calendar(calendar) + quote(name, safe=URL_SAFE)
            responses = [item for item in responses if item.findtext(q(D, "href")) == event]
        return multistatus(responses, token.strip() if token is not None else None)

    def upstream_status(answer: Upstream) -> Response:
        if answer.status in PASSED_STATUSES:
            return dav_error(answer.status, answer.content)
        raise UpstreamError(f"status {answer.status}")

    def propfind(kind: str, calendar: Calendar | None, path: str, name: str | None = None) -> Response:
        root = request_xml()
        if root is not None and root.tag != q(D, "propfind"):
            return plain(400, "a PROPFIND body is a DAV:propfind")
        wanted = Wanted.of(root)
        depth = depth_of()
        if kind in ("root", "principal", "home"):
            href = {"principal": PRINCIPAL, "home": HOME}.get(kind, path if path.endswith("/") else path + "/")
            responses = [synthesized(href, synthesized_props(kind, href), wanted)]
            if kind == "home" and depth == "1":
                body = serialize(root) if root is not None else propfind_body(*DISCOVERY_PROPS)
                responses += home_listing(wanted, body)
            return multistatus(responses)
        body = serialize(root if root is not None else allprop())
        if kind == "event":
            # An event has no members: Depth 0 whatever the client sent
            return forward(calendar, "PROPFIND", body, wanted, "0", name)
        return forward(calendar, "PROPFIND", body, wanted, depth)

    def proppatch(calendar: Calendar) -> Response:
        """Apple sends its colour and order: each property is refused in a 207 (RFC 4918 9.2), nothing forwarded."""
        root = request_xml()
        if root is None or root.tag != q(D, "propertyupdate"):
            return plain(400, "a PROPPATCH body is a DAV:propertyupdate")
        tags = [
            child.tag
            for action in root
            if action.tag in (q(D, "set"), q(D, "remove"))
            for prop in action.iterfind(q(D, "prop"))
            for child in prop
            if isinstance(child.tag, str)
        ]
        if not tags:
            return plain(400, "a PROPPATCH body names at least one property")
        response = etree.Element(q(D, "response"), nsmap=NSMAP)
        etree.SubElement(response, q(D, "href")).text = local_calendar(calendar)
        response.append(propstat("403 Forbidden", [etree.Element(tag, nsmap=NSMAP) for tag in tags]))
        return multistatus([response])

    def report(kind: str, calendar: Calendar | None) -> Response:
        root = request_xml()
        if root is None or calendar is None:
            return dav_report_unsupported()
        if root.tag not in REPORT_TAGS:
            return dav_report_unsupported()
        if root.tag == q(C, "calendar-multiget"):
            for node in root.iter(q(D, "href")):
                target = local_to_upstream(node.text or "", calendar)
                if target is None:
                    return plain(403, "a multiget href is outside this calendar")
                node.text = target
        # RFC 6578 wants Depth 0 on sync-collection, whatever the client sent
        depth = "0" if root.tag == q(D, "sync-collection") else depth_of("0")
        return forward(calendar, "REPORT", serialize(root), Wanted.of(root), depth)

    def dav_report_unsupported() -> Response:
        root = etree.Element(q(D, "error"), nsmap=NSMAP)
        etree.SubElement(root, q(D, "supported-report"))
        return Response(serialize(root), 403, content_type="application/xml; charset=utf-8")

    def local_to_upstream(href: str, calendar: Calendar) -> str | None:
        """A client's href as the upstream path, or None when it is not an event of this calendar (or malformed)."""
        try:
            parts = urlsplit(href.strip())
        except ValueError:
            return None
        if parts.query or parts.fragment:
            return None
        if parts.scheme or parts.netloc:
            if parts.scheme not in ("http", "https") or parts.netloc.lower() != request.host.lower():
                return None
        path = unquote(parts.path)
        prefix = local_calendar(calendar)
        if not path.startswith(prefix) or not valid_name(path[len(prefix) :]):
            return None
        return urlsplit(calendar.url).path + quote(path[len(prefix) :], safe=URL_SAFE)

    def get_event(calendar: Calendar, name: str, method: str) -> Response:
        headers = {
            key: request.headers[key] for key in ("If-None-Match", "If-Modified-Since") if key in request.headers
        }
        answer = calendar.source.request(method, calendar.url + quote(name, safe=URL_SAFE), None, headers)
        if answer.status not in (200, 304):
            if answer.status in (403, 404):
                return plain(answer.status, "not found" if answer.status == 404 else "forbidden")
            raise UpstreamError(f"status {answer.status}")
        response = Response(answer.content if method == "GET" else b"", answer.status)
        # Always iCalendar, whatever the source says: a source's text/html or SVG would run in a browser
        response.headers["Content-Type"] = "text/calendar; charset=utf-8"
        for key in ("ETag", "Last-Modified"):
            if key in answer.headers:
                response.headers[key] = answer.headers[key]
        if method == "HEAD" and "Content-Length" in answer.headers:
            response.headers["Content-Length"] = answer.headers["Content-Length"]
        return response

    @app.route("/", defaults={"path": ""}, methods=methods)
    @app.route("/<path:path>", methods=methods)
    def dav(path: str) -> Response:
        path = request.path
        method = request.method
        if path == "/health":
            if method in ("GET", "HEAD"):
                return Response(b'{"status": "ok"}\n', 200, content_type="application/json")
            return plain(405, "method not allowed", Allow="GET, HEAD")
        if path.rstrip("/") == "/.well-known/caldav":
            return Response(b"", 301, headers={"Location": "/dav/"})
        client, enforced = proxy.client()
        # A failed sign-in only with credentials: clients first ask without them to learn the realm
        failed = "Authorization" in request.headers
        # Counted before the password is checked, so parallel guesses cannot pass the limit (a success takes it back)
        attempt = proxy.limiter.attempt(client, enforced) if failed else None
        wait = attempt.wait if attempt else proxy.limiter.retry_after(client) if enforced else 0
        if wait:
            # Locked out: the password is not even checked, so guesses learn nothing until the lockout ends
            return plain(429, "too many failed sign-ins", **{"Retry-After": str(wait)})
        if not proxy.authorized():
            # For a ban at the reverse proxy: the peer, and the first X-Forwarded-For entry, which the client may forge
            forwarded = ADDRESS_JUNK.sub("", (request.headers.get("X-Forwarded-For") or "").split(",")[0])[:64]
            level = logging.WARNING if failed else logging.DEBUG
            log.log(level, "401 from %s (first X-Forwarded-For entry: %s)", request.remote_addr, forwarded or "-")
            lockout = attempt.lockout if attempt else 0
            if lockout and enforced:
                log.warning("sign-in locked for %s for %d s after %d failures", client, lockout, proxy.limiter.failures)
            elif lockout:
                log.warning(
                    "sign-in limit reached for %s, not enforced: X-Forwarded-For from a peer not in trusted_proxies",
                    client,
                )
            return unauthorized()
        if attempt:
            proxy.limiter.succeeded(attempt)
        kind, ident, name = route(path)
        # PROPPATCH on a kept calendar gets a 207 of refusals (below); every other write stops here
        if method in WRITE_METHODS and not (method == "PROPPATCH" and kind == "calendar"):
            return plain(403, "this CalDAV account is read-only")
        if (request.content_length or 0) > max_body_bytes:
            return plain(413, "the body is too large")
        if kind == "missing":
            return plain(404, "not found")
        try:
            calendar = None
            if ident is not None:
                # Only a kept calendar is ever forwarded: any other id stops here, before any upstream call
                calendar = proxy.calendar(ident)
                if calendar is None:
                    return plain(404, "not found")
            if method == "OPTIONS":
                return options()
            if method == "PROPPATCH":
                return proppatch(calendar)
            if kind == "event":
                if method in ("GET", "HEAD"):
                    return get_event(calendar, name, method)
                if method == "PROPFIND":
                    return propfind(kind, calendar, path, name)
                return plain(405, "method not allowed", Allow="OPTIONS, GET, HEAD, PROPFIND")
            if method == "PROPFIND":
                return propfind(kind, calendar, path)
            if method == "REPORT":
                return report(kind, calendar)
            return plain(405, "method not allowed", Allow="OPTIONS, PROPFIND, REPORT")
        except BadXml:
            return plain(400, "the body is not plain XML")
        except Unavailable:
            return plain(503, "a calendar server has not answered yet", **{"Retry-After": str(FAILED_RETRY_SECONDS)})
        except UpstreamError as error:
            log.warning("%s %s: upstream failed (%s)", method, kind, error)
            return plain(502, "the calendar server did not answer properly")

    @app.errorhandler(MethodNotAllowed)
    def unknown_method(_error) -> Response:
        return plain(405, "method not allowed", Allow=", ".join(READ_METHODS))

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_error) -> Response:
        return plain(413, "the body is too large")

    @app.after_request
    def stamp(response: Response) -> Response:
        response.headers.setdefault("DAV", "1, 3, calendar-access")
        response.headers["Cache-Control"] = "no-store"
        # An event's body is the source's: never let a browser guess it is HTML
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.path != "/health":
            # Only the method, the kind of path and the status: never a calendar id or a name
            log.info("%s %s %d", request.method, route(request.path)[0], response.status_code)
        return response

    return app


def allprop() -> etree._Element:
    root = etree.Element(q(D, "propfind"), nsmap=NSMAP)
    etree.SubElement(root, q(D, "allprop"))
    return root


# --- Entry points --------------------------------------------------------------------------------------------------


def list_calendars(settings: Settings, out=None) -> int:
    """Print every calendar of every source, and whether the configuration keeps it. Returns the exit code."""
    out = out or sys.stdout
    failed = 0
    for config in settings.sources:
        source = Source(config, settings)
        print(f"source {config.name}", file=out)
        try:
            _, listed = source.discover()
        except UpstreamError as error:
            print(f"  discovery failed ({error})", file=out)
            if source.refused_host:
                print(
                    f"  refused host {source.refused_host}: add it to allowed_hosts if it is the provider's", file=out
                )
            failed = 1
            continue
        kept = {item.url for item, _ in source.select(listed)}
        for item in listed:
            mark = "*" if item.url in kept else " "
            components = ",".join(item.components) or "-"
            print(f"  {mark} {item.segment} | {item.displayname or '-'} | {components}", file=out)
    print("(segment | display name | contents; * = kept. Select a calendar by its segment)", file=out)
    return failed


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("waitress").setLevel(logging.WARNING)
    try:
        settings = load_settings(Path(os.environ.get("MOONIE_CALDAV_CONFIG") or DEFAULT_CONFIG))
        if argv[1:] == ["calendars"]:
            return list_calendars(settings)
        if argv[1:]:
            print("usage: app.py [calendars]", file=sys.stderr)
            return 2
        user = os.environ.get("MOONIE_CALDAV_USER", "")
        if not user or CONTROLS.search(user) or ":" in user:
            raise ConfigError("MOONIE_CALDAV_USER must be a user name without ':'")
        password = read_secret(Path(os.environ.get("MOONIE_CALDAV_PASSWORD_FILE") or DEFAULT_PASSWORD_FILE))
        if len(password) < CLIENT_PASSWORD_MIN:
            raise ConfigError(f"the client password needs {CLIENT_PASSWORD_MIN} characters or more")
        max_body = int(os.environ.get("MOONIE_HTTP_MAX_BODY_BYTES") or 1 << 20)
        port = int(os.environ.get("MOONIE_HTTP_PORT") or 8080)
    except (ConfigError, ValueError) as error:
        log.error("configuration: %s", error)
        return 2
    from waitress import serve

    proxy = Proxy(settings, user, password)
    log.info("moonie-caldav %s: %d sources", VERSION, len(proxy.sources))
    # waitress caps the body itself, and keeps it in memory: the root file system is read-only
    serve(
        create_app(proxy, max_body),
        host="0.0.0.0",
        port=port,
        threads=8,
        ident="moonie-caldav",
        max_request_body_size=max_body,
        inbuf_overflow=max_body,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
