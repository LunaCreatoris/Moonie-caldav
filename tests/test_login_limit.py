"""The built-in limit on failed sign-ins: per client address, a 429 with Retry-After once an address has failed too
often, without checking its password; other addresses are unaffected; memory stays bounded; X-Forwarded-For counts
only from a trusted proxy."""

import ipaddress
import logging

import pytest
from conftest import CLIENT_PASSWORD, CLIENT_USER, basic, source_config

import app as caldav

HOME = "/dav/calendars/"
ATTACKER = "198.51.100.7"
FRIEND = "203.0.113.20"
PROXY = "203.0.113.250"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make_app(upstream, clock):
    def make(**settings):
        config = caldav.Settings(sources=(source_config(upstream, ["personal"]),), **settings)
        proxy = caldav.Proxy(config, CLIENT_USER, CLIENT_PASSWORD, clock=clock)
        return proxy, caldav.create_app(proxy).test_client()

    return make


def call(client, peer, headers=None, password=None):
    auth = basic(password=password) if password else basic()
    return client.open(
        HOME, method="PROPFIND", headers={"Depth": "0", **auth, **(headers or {})}, environ_base={"REMOTE_ADDR": peer}
    )


def fail(client, peer, times=1, headers=None):
    return [call(client, peer, headers, password="wrong").status_code for _ in range(times)]


# --- Through the app -----------------------------------------------------------------------------------------------


def test_after_five_failures_the_address_gets_429_and_others_still_sign_in(make_app):
    _, client = make_app()
    assert fail(client, ATTACKER, 5) == [401] * 5
    locked = call(client, ATTACKER, password="wrong")
    assert locked.status_code == 429
    assert int(locked.headers["Retry-After"]) == 300
    # The right password does not help a locked address: it is not even checked
    assert call(client, ATTACKER).status_code == 429
    assert call(client, FRIEND).status_code == 207


def test_a_locked_address_is_answered_without_checking_the_password(make_app, monkeypatch):
    proxy, client = make_app()
    fail(client, ATTACKER, 5)
    checked = []
    monkeypatch.setattr(proxy, "authorized", lambda: checked.append(1) or True)
    assert call(client, ATTACKER).status_code == 429
    assert checked == []


def test_the_lockout_ends_and_grows_when_the_failures_go_on(make_app, clock):
    _, client = make_app()
    fail(client, ATTACKER, 5)
    clock.now += 299
    assert call(client, ATTACKER).status_code == 429
    clock.now += 1
    assert fail(client, ATTACKER, 5) == [401] * 5
    assert int(call(client, ATTACKER).headers["Retry-After"]) == 600
    clock.now += 600
    fail(client, ATTACKER, 5)
    assert int(call(client, ATTACKER).headers["Retry-After"]) == 1200


def test_a_success_clears_the_failures_of_its_address(make_app):
    _, client = make_app()
    fail(client, ATTACKER, 4)
    assert call(client, ATTACKER).status_code == 207
    assert fail(client, ATTACKER, 4) == [401] * 4
    assert call(client, ATTACKER).status_code == 207


def test_a_probe_without_credentials_is_no_failure(make_app):
    _, client = make_app()
    for _ in range(10):
        response = client.open(HOME, method="PROPFIND", environ_base={"REMOTE_ADDR": ATTACKER})
        assert response.status_code == 401
    assert call(client, ATTACKER).status_code == 207


def test_health_and_well_known_are_never_limited(make_app):
    _, client = make_app()
    fail(client, ATTACKER, 5)
    assert client.get("/health", environ_base={"REMOTE_ADDR": ATTACKER}).status_code == 200
    assert client.get("/.well-known/caldav", environ_base={"REMOTE_ADDR": ATTACKER}).status_code == 301


def test_the_401_log_line_stays_and_a_lockout_is_logged(make_app, caplog):
    caplog.set_level(logging.INFO)
    _, client = make_app()
    fail(client, ATTACKER, 5)
    call(client, ATTACKER)
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "moonie-caldav")
    assert text.count(f"401 from {ATTACKER} (first X-Forwarded-For entry: -)") == 5
    assert f"sign-in locked for {ATTACKER} for 300 s after 5 failures" in text
    assert "PROPFIND home 429" in text
    assert CLIENT_PASSWORD not in text


def test_a_forged_forwarded_header_from_an_untrusted_peer_is_ignored(make_app):
    _, client = make_app(trusted_proxies=(ipaddress.ip_network("203.0.113.248/29"),))
    for n in range(5):
        # A new forged address each time: the peer's own address is what counts
        assert fail(client, ATTACKER, headers={"X-Forwarded-For": f"192.0.2.{n}"}) == [401]
    assert call(client, ATTACKER, {"X-Forwarded-For": "192.0.2.99"}).status_code == 429


def test_an_untrusted_forwarding_peer_is_warned_about_once(make_app, caplog):
    caplog.set_level(logging.WARNING)
    _, client = make_app()
    call(client, PROXY, {"X-Forwarded-For": ATTACKER})
    call(client, PROXY, {"X-Forwarded-For": ATTACKER})
    warnings = [r for r in caplog.records if r.name == "moonie-caldav" and "trusted_proxies" in r.getMessage()]
    assert len(warnings) == 1
    assert "not enforcing" in warnings[0].getMessage()


def test_forwarding_from_an_untrusted_peer_counts_failures_but_never_locks_out(make_app, caplog):
    # The default configuration behind a reverse proxy: every client shares the proxy's address, so a lockout of that
    # address would lock everyone out
    caplog.set_level(logging.WARNING)
    _, client = make_app()
    assert fail(client, PROXY, 5, {"X-Forwarded-For": ATTACKER}) == [401] * 5
    assert call(client, PROXY, {"X-Forwarded-For": FRIEND}).status_code == 207
    assert fail(client, PROXY, 5, {"X-Forwarded-For": ATTACKER}) == [401] * 5
    assert call(client, PROXY, {"X-Forwarded-For": FRIEND}).status_code == 207
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "moonie-caldav")
    assert f"sign-in limit reached for {PROXY}, not enforced" in text
    assert "sign-in locked for" not in text


def test_once_trusted_proxies_is_set_an_untrusted_forwarding_peer_is_locked_out(make_app):
    _, client = make_app(trusted_proxies=(ipaddress.ip_network("192.0.2.0/24"),))
    fail(client, PROXY, 5, {"X-Forwarded-For": ATTACKER})
    assert call(client, PROXY, {"X-Forwarded-For": FRIEND}).status_code == 429


def test_a_success_keeps_the_lockout_history_of_its_address(make_app, clock):
    # A legitimate client sharing the attacker's address must not wipe the doubling
    _, client = make_app()
    fail(client, ATTACKER, 5)
    clock.now += 300
    assert call(client, ATTACKER).status_code == 207
    fail(client, ATTACKER, 5)
    assert int(call(client, ATTACKER).headers["Retry-After"]) == 600


def test_the_attempt_that_reaches_the_limit_with_the_right_password_signs_in(make_app):
    _, client = make_app()
    fail(client, ATTACKER, 4)
    assert call(client, ATTACKER).status_code == 207
    assert call(client, ATTACKER).status_code == 207


def test_behind_a_trusted_proxy_each_forwarded_client_has_its_own_limit(make_app):
    _, client = make_app(trusted_proxies=(ipaddress.ip_network("203.0.113.248/29"),))
    fail(client, PROXY, 5, {"X-Forwarded-For": ATTACKER})
    assert call(client, PROXY, {"X-Forwarded-For": ATTACKER}).status_code == 429
    assert call(client, PROXY, {"X-Forwarded-For": FRIEND}).status_code == 207
    # The attacker prepends a forged entry: the trusted proxy appends the real one, and that is the one read
    forged = {"X-Forwarded-For": f"{FRIEND}, {ATTACKER}"}
    assert call(client, PROXY, forged).status_code == 429


def test_a_limit_of_zero_turns_the_limiter_off(make_app):
    _, client = make_app(login_failures=0)
    assert fail(client, ATTACKER, 20) == [401] * 20
    assert call(client, ATTACKER).status_code == 207


# --- The client address --------------------------------------------------------------------------------------------

TRUSTED = (ipaddress.ip_network("203.0.113.248/29"), ipaddress.ip_network("fd00::/8"))


@pytest.mark.parametrize(
    ("peer", "forwarded", "trusted", "key"),
    [
        (ATTACKER, [], (), ATTACKER),
        (ATTACKER, ["192.0.2.1"], (), ATTACKER),
        (ATTACKER, ["192.0.2.1"], TRUSTED, ATTACKER),
        (PROXY, ["192.0.2.1"], (), PROXY),
        (PROXY, ["192.0.2.1"], TRUSTED, "192.0.2.1"),
        (PROXY, ["192.0.2.1, 198.51.100.7"], TRUSTED, "198.51.100.7"),
        (PROXY, ["192.0.2.1", "198.51.100.7"], TRUSTED, "198.51.100.7"),
        # A chain of trusted proxies is walked from the right
        (PROXY, ["192.0.2.1, 203.0.113.249"], TRUSTED, "192.0.2.1"),
        # Only trusted hops: the leftmost one is the client
        (PROXY, ["203.0.113.251, 203.0.113.249"], TRUSTED, "203.0.113.251"),
        # Garbage written by a trusted hop: the last address that could be read
        (PROXY, ["<script>, 203.0.113.249"], TRUSTED, "203.0.113.249"),
        (PROXY, ["not-an-address"], TRUSTED, PROXY),
        (PROXY, [""], TRUSTED, PROXY),
        # IPv6: a whole /64 counts as one client, and a mapped IPv4 address as itself
        ("2001:db8:1:2:3:4:5:6", [], (), "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::1", [], (), "2001:db8:1:2::/64"),
        ("::ffff:198.51.100.7", [], (), ATTACKER),
        ("fd00::1", ["2001:db8::9"], TRUSTED, "2001:db8::/64"),
        ("fd00::1", ["[2001:db8::9]"], TRUSTED, "2001:db8::/64"),
        ("fd00::1", ["198.51.100.7:4711"], TRUSTED, ATTACKER),
        (None, [], (), "-"),
    ],
)
def test_client_key(peer, forwarded, trusted, key):
    assert caldav.client_key(peer, forwarded, trusted) == key


# --- The limiter itself --------------------------------------------------------------------------------------------


def test_failures_outside_the_window_are_forgotten(clock):
    limiter = caldav.LoginLimiter(failures=5, window=300, clock=clock)
    for _ in range(4):
        limiter.failed("a")
    clock.now += 301
    assert limiter.failed("a") == 0
    assert limiter.retry_after("a") == 0
    for _ in range(3):
        limiter.failed("a")
    assert limiter.failed("a") == 300
    assert limiter.retry_after("a") == 300


def test_the_lockout_is_capped(clock):
    limiter = caldav.LoginLimiter(failures=1, window=300, clock=clock)
    lockouts = []
    for _ in range(8):
        lockouts.append(limiter.failed("a"))
        clock.now += lockouts[-1]
    assert lockouts == [300, 600, 1200, 2400, 3600, 3600, 3600, 3600]


def test_the_strikes_are_forgotten_after_a_quiet_spell(clock):
    limiter = caldav.LoginLimiter(failures=1, window=300, clock=clock)
    assert limiter.failed("a") == 300
    clock.now += 300
    assert limiter.failed("a") == 600
    clock.now += 600 + caldav.LOGIN_LOCKOUT_MAX
    assert limiter.failed("a") == 300


def test_expired_entries_are_dropped(clock):
    limiter = caldav.LoginLimiter(failures=5, window=300, clock=clock)
    limiter.failed("a")
    limiter.failed("b")
    assert len(limiter) == 2
    clock.now += 301
    limiter.failed("c")
    limiter.sweep()
    assert len(limiter) == 1


def test_a_flood_of_addresses_cannot_grow_the_table_past_its_cap(clock):
    limiter = caldav.LoginLimiter(failures=5, window=300, max_entries=100, clock=clock)
    for n in range(10_000):
        limiter.failed(f"addr-{n}")
        assert len(limiter) <= 100
    # The newest addresses are the ones kept
    assert limiter.failed("addr-9999") == 0 and len(limiter) == 100


def test_a_full_table_keeps_a_locked_address_over_one_that_only_failed(clock):
    limiter = caldav.LoginLimiter(failures=2, window=300, max_entries=10, clock=clock)
    limiter.failed("locked")
    limiter.failed("locked")
    for n in range(50):
        limiter.failed(f"addr-{n}")
    assert limiter.retry_after("locked") == 300


def test_a_full_table_never_evicts_an_address_with_a_lockout(clock):
    limiter = caldav.LoginLimiter(failures=2, window=300, max_entries=10, clock=clock)
    for n in range(10):
        limiter.failed(f"locked-{n}")
        assert limiter.failed(f"locked-{n}") == 300
    for n in range(50):
        limiter.failed(f"new-{n}")
    assert all(limiter.retry_after(f"locked-{n}") == 300 for n in range(10))
    assert len(limiter) == 10


def test_new_addresses_share_one_budget_while_the_table_is_full_of_lockouts(clock):
    limiter = caldav.LoginLimiter(failures=2, window=300, max_entries=10, clock=clock)
    for n in range(10):
        limiter.failed(f"locked-{n}")
        limiter.failed(f"locked-{n}")
    assert limiter.failed("new-1") == 0
    assert limiter.failed("new-2") == 300
    # Every address the table cannot hold now waits, a new one included
    assert limiter.retry_after("new-3") == 300
    assert limiter.attempt("new-4").wait == 300
    # The budget's lockout doubles like an address's
    clock.now += 300
    limiter.failed("new-5")
    assert limiter.failed("new-6") == 600


def test_an_address_with_a_lockout_behind_it_is_not_evicted_either(clock):
    limiter = caldav.LoginLimiter(failures=2, window=300, max_entries=10, clock=clock)
    for n in range(10):
        limiter.failed(f"locked-{n}")
        limiter.failed(f"locked-{n}")
    clock.now += 300
    # The lockouts are over, but their history must survive a flood of new addresses
    for n in range(50):
        limiter.failed(f"new-{n}")
    limiter.failed("locked-0")
    assert limiter.failed("locked-0") == 600


class Untouchable(dict):
    """A table that refuses to be walked."""

    def __iter__(self):
        raise AssertionError("the locked entries were walked")

    def items(self):
        raise AssertionError("the locked entries were walked")

    def keys(self):
        raise AssertionError("the locked entries were walked")

    def values(self):
        raise AssertionError("the locked entries were walked")


def test_a_full_table_of_lockouts_admits_a_new_address_without_walking_them(clock):
    limiter = caldav.LoginLimiter(failures=2, window=300, max_entries=10, clock=clock)
    for n in range(10):
        limiter.failed(f"locked-{n}")
        limiter.failed(f"locked-{n}")
    limiter.sweep()
    limiter.marked = Untouchable(limiter.marked)
    for n in range(100):
        limiter.attempt(f"new-{n}")
        limiter.retry_after(f"locked-{n % 10}")


def test_attempts_in_flight_are_counted_before_the_password_is_checked(clock):
    # Parallel requests cannot all pass the check before any of them is counted
    limiter = caldav.LoginLimiter(failures=5, window=300, clock=clock)
    attempts = [limiter.attempt("a") for _ in range(5)]
    assert [a.wait for a in attempts] == [0] * 5
    assert attempts[-1].lockout == 300
    assert limiter.attempt("a").wait == 300


def test_a_successful_attempt_lifts_the_lockout_it_started(clock):
    limiter = caldav.LoginLimiter(failures=5, window=300, clock=clock)
    for _ in range(4):
        limiter.failed("a")
    attempt = limiter.attempt("a")
    assert attempt.lockout == 300
    limiter.succeeded(attempt)
    assert limiter.retry_after("a") == 0
    assert len(limiter) == 0


def test_a_successful_attempt_keeps_the_lockouts_before_it(clock):
    limiter = caldav.LoginLimiter(failures=1, window=300, clock=clock)
    assert limiter.failed("a") == 300
    clock.now += 300
    limiter.succeeded(limiter.attempt("a"))
    assert limiter.retry_after("a") == 0
    assert limiter.failed("a") == 600


def test_an_attempt_that_is_not_enforced_never_waits(clock):
    limiter = caldav.LoginLimiter(failures=2, window=300, clock=clock)
    limiter.attempt("a", enforce=False)
    assert limiter.attempt("a", enforce=False).lockout == 300
    assert limiter.attempt("a", enforce=False).wait == 0


def test_the_limiter_is_off_with_zero_failures(clock):
    limiter = caldav.LoginLimiter(failures=0, window=300, clock=clock)
    for _ in range(100):
        assert limiter.failed("a") == 0
    assert limiter.retry_after("a") == 0 and len(limiter) == 0


# --- Settings ------------------------------------------------------------------------------------------------------


def test_the_defaults():
    settings = caldav.Settings(sources=())
    assert (settings.login_failures, settings.login_window_seconds, settings.trusted_proxies) == (5, 300, ())


def write(tmp_path, extra: str):
    (tmp_path / "secrets").mkdir(exist_ok=True)
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    path = tmp_path / "config.yaml"
    path.write_text(
        extra
        + "sources:\n  - name: work\n    url: https://caldav.example.org/\n    username: me\n"
        + "    password_file: secrets/work\n    calendars: [personal]\n",
        "utf-8",
    )
    return path


def test_the_limit_settings_load(tmp_path):
    text = (
        "login_failures: 3\nlogin_window_seconds: 60\ntrusted_proxies: [203.0.113.250, '198.51.100.0/24', 'fd00::/8']\n"
    )
    settings = caldav.load_settings(write(tmp_path, text))
    assert settings.login_failures == 3 and settings.login_window_seconds == 60
    assert settings.trusted_proxies == tuple(
        ipaddress.ip_network(n) for n in ("203.0.113.250/32", "198.51.100.0/24", "fd00::/8")
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("login_failures: -1\n", "login_failures"),
        ("login_failures: 1001\n", "login_failures"),
        ("login_failures: yes\n", "login_failures"),
        ("login_window_seconds: 0\n", "login_window_seconds"),
        ("login_window_seconds: 86401\n", "login_window_seconds"),
        ("trusted_proxies: 203.0.113.250\n", "trusted_proxies"),
        ("trusted_proxies: [proxy.example.org]\n", "trusted_proxies"),
        ("trusted_proxies: [192.0.2.0/33]\n", "trusted_proxies"),
        ("trusted_proxies: [1]\n", "trusted_proxies"),
    ],
)
def test_bad_limit_settings_are_refused(tmp_path, text, message):
    with pytest.raises(caldav.ConfigError, match=message):
        caldav.load_settings(write(tmp_path, text))
