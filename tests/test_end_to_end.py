"""End to end: the proxy served by waitress, as in production, driven by the python `caldav` client library (the one
Home Assistant's CalDAV integration uses) and by raw HTTP, over the fake upstream."""

import http.client
import threading
from datetime import UTC, datetime

import caldav as caldav_client
import pytest
from conftest import CLIENT_PASSWORD, CLIENT_USER, basic, source_config
from waitress.server import create_server

import app as caldav


@pytest.fixture(scope="session")
def waitress_server():
    """One waitress server for the whole run, serving whichever app the current test sets. It is never closed:
    closing waitress while its loop runs raises in the loop's thread, and the thread dies with the run anyway."""
    holder = {}
    server = create_server(lambda environ, start: holder["app"](environ, start), host="127.0.0.1", port=0, threads=4)
    threading.Thread(target=server.run, daemon=True).start()
    return holder, f"http://127.0.0.1:{server.effective_port}"


@pytest.fixture
def proxy_url(upstream, waitress_server):
    holder, url = waitress_server
    settings = caldav.Settings(sources=(source_config(upstream, ["personal", ("alice-shared", "Alice (work)")]),))
    holder["app"] = caldav.create_app(caldav.Proxy(settings, CLIENT_USER, CLIENT_PASSWORD))
    return url


def client(url: str, password: str = CLIENT_PASSWORD) -> caldav_client.DAVClient:
    return caldav_client.DAVClient(url=url, username=CLIENT_USER, password=password)


@pytest.mark.parametrize("start", ["/dav/", "/"])
def test_a_caldav_client_walks_principal_calendars_and_events(proxy_url, upstream, start):
    with client(proxy_url + start) as dav:
        principal = dav.principal()
        calendars = principal.calendars()
        names = sorted(calendar.get_display_name() for calendar in calendars)
        assert names == ["Alice (work)", "Personal"]
        alice = next(c for c in calendars if c.get_display_name() == "Alice (work)")
        assert str(alice.url).endswith("/dav/calendars/work--alice-shared/")
        assert "VEVENT" in alice.get_supported_components()
        summaries = sorted(str(event.icalendar_component["SUMMARY"]) for event in alice.events())
        assert summaries == ["Alice review", "Alice standup"]
        found = alice.search(
            start=datetime(2026, 12, 1, tzinfo=UTC),
            end=datetime(2026, 12, 31, tzinfo=UTC),
            event=True,
            expand=True,
        )
        assert len(found) == 2
    assert upstream.writes() == []
    assert not [path for _, path in upstream.requests if "bob" in path]


def test_a_caldav_client_cannot_write(proxy_url, upstream):
    with client(proxy_url + "/dav/") as dav:
        personal = next(c for c in dav.principal().calendars() if c.get_display_name() == "Personal")
        with pytest.raises(caldav_client.lib.error.DAVError):
            personal.save_event(
                dtstart=datetime(2026, 12, 20, 9, tzinfo=UTC),
                dtend=datetime(2026, 12, 20, 10, tzinfo=UTC),
                summary="Should never land",
            )
        event = personal.events()[0]
        with pytest.raises(caldav_client.lib.error.DAVError):
            event.delete()
    assert upstream.writes() == []


def test_a_caldav_client_with_a_wrong_password_is_refused(proxy_url, upstream):
    with (
        client(proxy_url + "/dav/", "wrong-password-here") as dav,
        pytest.raises(caldav_client.lib.error.AuthorizationError),
    ):
        dav.principal()


def test_sync_tokens_work_through_the_proxy(proxy_url, upstream):
    with client(proxy_url + "/dav/") as dav:
        alice = next(c for c in dav.principal().calendars() if c.get_display_name() == "Alice (work)")
        first = alice.objects_by_sync_token(load_objects=True)
        assert len(list(first)) == 2
        again = alice.objects_by_sync_token(sync_token=first.sync_token)
        assert list(again) == []


@pytest.mark.parametrize(
    "raw",
    [
        "/dav/calendars/work--alice-shared/..%2Fwork--bob-shared/b1.ics",
        "/dav/calendars/work--alice-shared/%2e%2e/work--bob-shared/b1.ics",
        "/dav/calendars/work--alice-shared/%2E%2E%2F%2E%2E%2Fbob-shared/b1.ics",
        "/dav/calendars/work--alice-shared/a%00b.ics",
        "/dav/calendars/work--alice-shared/a%5Cb.ics",
        "/dav/calendars/work--alice-shared/%252e%252e/b1.ics",
        "/dav/calendars/work--alice-shared/a1.ics%2F",
        "/dav/calendars/work--bob-shared/b1.ics",
        "/dav/calendars/work--alice-shared/../work--bob-shared/b1.ics",
        "//evil.example.org/dav/calendars/",
    ],
)
def test_raw_traversal_paths_never_reach_upstream(proxy_url, upstream, raw):
    host, port = proxy_url.removeprefix("http://").split(":")
    connection = http.client.HTTPConnection(host, int(port), timeout=5)
    # Discovery first, so that any later upstream request would be the traversal's
    connection.request("PROPFIND", "/dav/calendars/", headers={"Depth": "1", **basic()})
    assert connection.getresponse().read()
    upstream.requests.clear()
    connection.request("GET", raw, headers=basic())
    response = connection.getresponse()
    response.read()
    assert response.status == 404
    assert upstream.requests == []


def test_repeated_wrong_passwords_lock_the_address_with_a_429(proxy_url, upstream):
    host, port = proxy_url.removeprefix("http://").split(":")
    connection = http.client.HTTPConnection(host, int(port), timeout=5)
    statuses = []
    for _ in range(6):
        connection.request("PROPFIND", "/dav/", headers={"Depth": "0", **basic(password="wrong-password-here")})
        response = connection.getresponse()
        response.read()
        statuses.append(response.status)
    assert statuses == [401] * 5 + [429]
    assert int(response.getheader("Retry-After")) > 0
    # The caldav client gets the same answer with the right password, until the lockout ends
    with client(proxy_url + "/dav/") as dav, pytest.raises(caldav_client.lib.error.DAVError):
        dav.principal()
