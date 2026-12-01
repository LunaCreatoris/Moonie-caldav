"""The proxy against a fake SabreDAV-shaped upstream: discovery, selection, href rewriting, read-only, security."""

import dataclasses
import hashlib
import logging
import socket
import threading
import time
from urllib.parse import urlsplit

import pytest
from conftest import CLIENT_PASSWORD, basic, source_config
from fake_upstream import HOME, PASSWORD, FakeCalendar, FakeUpstream, ics
from lxml import etree
from urllib3.util import parse_url

import app as caldav

D, C, CS = caldav.D, caldav.C, caldav.CS
NS = {"d": D, "c": C, "cs": CS}
PERSONAL = "/dav/calendars/work--personal/"
ALICE = "/dav/calendars/work--alice-shared/"


def propfind(client, path, props=(), depth="1", headers=None):
    body = caldav.propfind_body(*props) if props else b""
    return client.open(path, method="PROPFIND", data=body, headers={"Depth": depth, **basic(), **(headers or {})})


def report(client, path, body: bytes, depth="1"):
    return client.open(path, method="REPORT", data=body, headers={"Depth": depth, **basic()})


def tree(response):
    assert response.status_code == 207, response.data
    return etree.fromstring(response.data)


def hrefs(root) -> list[str]:
    return [node.text for node in root.findall("d:response/d:href", NS)]


def prop(root, href, path):
    for response in root.findall("d:response", NS):
        if response.findtext("d:href", namespaces=NS) == href:
            return response.find(f"d:propstat[d:status='HTTP/1.1 200 OK']/d:prop/{path}", NS)
    raise AssertionError(f"{href} not in the multistatus")


def missing(root, href) -> set[str]:
    for response in root.findall("d:response", NS):
        if response.findtext("d:href", namespaces=NS) == href:
            stat = response.find("d:propstat[d:status='HTTP/1.1 404 Not Found']/d:prop", NS)
            return {child.tag for child in stat} if stat is not None else set()
    raise AssertionError(href)


def warm(client, upstream):
    """Run discovery once, then forget the requests it made."""
    assert propfind(client, "/dav/calendars/", depth="0").status_code == 207
    client.open("/dav/calendars/work--personal/", method="PROPFIND", headers={"Depth": "0", **basic()})
    upstream.requests.clear()


# --- Discovery and selection ---------------------------------------------------------------------------------------


def test_the_home_lists_only_the_selected_calendars(make_client, upstream):
    root = tree(propfind(make_client(), "/dav/calendars/", [caldav.q(D, "displayname")]))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL, ALICE]
    assert prop(root, ALICE, "d:displayname").text == "Alice"
    assert "Bob" not in propfind(make_client(), "/dav/calendars/").get_data(as_text=True)


def test_discovery_follows_the_well_known_redirect(make_client, upstream):
    propfind(make_client(), "/dav/calendars/", depth="1")
    paths = [path for _, path in upstream.requests]
    assert paths[:4] == ["/.well-known/caldav", "/remote.php/dav/", "/remote.php/dav/principals/owner/", HOME]


def test_discovery_starts_from_a_full_url_too(make_client, upstream):
    source = source_config(upstream, ["personal"], url=upstream.url + "/remote.php/dav/")
    root = tree(propfind(make_client(sources=[source]), "/dav/calendars/"))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL]
    assert upstream.requests[0][1] == "/remote.php/dav/"


def test_an_unselected_calendar_is_never_reachable(make_client, upstream):
    client = make_client()
    warm(client, upstream)
    for path in ("/dav/calendars/work--bob-shared/", "/dav/calendars/work--bob-shared/b1.ics"):
        for method in ("PROPFIND", "GET", "REPORT"):
            assert client.open(path, method=method, headers=basic()).status_code == 404
    assert not [p for _, p in upstream.requests if "bob" in p]


def test_a_selector_matching_nothing_is_logged_by_position_only(make_client, upstream, caplog):
    caplog.set_level(logging.WARNING)
    propfind(make_client(["personal", "Nobody Such"]), "/dav/calendars/")
    assert "calendar selector 2 matches no calendar" in caplog.text
    assert "Nobody" not in caplog.text


def test_the_calendar_list_is_cached(make_client, upstream):
    client = make_client()
    propfind(client, "/dav/calendars/")
    propfind(client, "/dav/calendars/")
    propfind(client, PERSONAL, depth="0")
    assert [p for _, p in upstream.requests].count("/remote.php/dav/principals/owner/") == 1


def test_an_expired_cache_discovers_again(make_client, upstream):
    client = make_client(cache=0)
    propfind(client, "/dav/calendars/")
    propfind(client, "/dav/calendars/")
    assert [p for _, p in upstream.requests].count("/remote.php/dav/principals/owner/") == 2


def test_the_display_name_override(make_client, upstream):
    root = tree(
        propfind(make_client([("alice-shared", "Alice (work)")]), "/dav/calendars/", [caldav.q(D, "displayname")])
    )
    assert prop(root, ALICE, "d:displayname").text == "Alice (work)"
    root = tree(propfind(make_client([("alice-shared", "Alice (work)")]), ALICE, [caldav.q(D, "displayname")], "0"))
    assert prop(root, ALICE, "d:displayname").text == "Alice (work)"


def test_two_sources_merge_into_one_home(make_client, upstream):
    sources = [source_config(upstream, ["personal"]), source_config(upstream, ["alice-shared"], name="school")]
    root = tree(propfind(make_client(sources=sources), "/dav/calendars/"))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL, "/dav/calendars/school--alice-shared/"]


def test_a_selector_matches_the_segment_only(make_client, upstream):
    # "Alice" is a display name, not a segment: it keeps nothing
    root = tree(propfind(make_client(["personal", "Alice"]), "/dav/calendars/"))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL]


def test_an_ambiguous_selector_keeps_none(make_client, upstream, caplog):
    caplog.set_level(logging.WARNING)
    # Another calendar whose address also ends in `personal`
    upstream.calendars["shared/personal"] = FakeCalendar("Personal copy")
    root = tree(propfind(make_client(["personal", "alice-shared"]), "/dav/calendars/"))
    assert hrefs(root) == ["/dav/calendars/", ALICE]
    assert "source work: calendar selector 1 matches 2 calendars, none kept" in caplog.text


def upstream_hash(upstream, name: str) -> str:
    return hashlib.sha256(f"{upstream.url}{HOME}{name}/".encode()).hexdigest()[:8]


def test_colliding_slugs_get_a_suffix_from_their_address(upstream):
    upstream.calendars["Personal"] = upstream.calendars.pop("bob-shared")
    source = caldav.Source(source_config(upstream, ["Personal", "personal", "tasks"]), caldav.Settings(sources=()))
    source.refresh()
    expected = {
        f"work--personal-{upstream_hash(upstream, 'Personal')}",
        f"work--personal-{upstream_hash(upstream, 'personal')}",
        "work--tasks",
    }
    assert {c.id for c in source.calendars} == expected
    # The server listing its calendars in another order changes nothing
    upstream.calendars = dict(reversed(list(upstream.calendars.items())))
    source.refresh()
    assert {c.id for c in source.calendars} == expected


@pytest.mark.parametrize(
    ("segment", "slug"),
    [("personal", "personal"), ("Alice Shared!", "alice-shared"), ("..", "calendar"), ("é", "calendar")],
)
def test_slugify(segment, slug):
    assert caldav.slugify(segment) == slug


def local_url(upstream) -> str:
    """The fake upstream under another host name: the same server, another origin."""
    return upstream.url.replace("127.0.0.1", "localhost") + "/"


def test_a_home_on_another_host_is_refused_without_allowed_hosts(make_client, upstream, caplog):
    caplog.set_level(logging.WARNING)
    upstream.home_prefix = upstream.url
    client = make_client(sources=[source_config(upstream, ["personal"], url=local_url(upstream))])
    assert propfind(client, "/dav/calendars/").status_code == 503
    # The credentials never went to the other host: the home was never asked for
    assert HOME not in [path for _, path in upstream.requests]
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "moonie-caldav")
    assert "source work: a request off the source's origin was refused" in text
    assert upstream.url not in text and "127.0.0.1" not in text and "localhost" not in text


@pytest.mark.parametrize("allowed", ["127.0.0.1", "*.0.0.1"])
def test_a_home_on_a_listed_host_is_followed(make_client, upstream, allowed):
    # iCloud-shaped: the account lives on one host, its calendar home on another
    upstream.home_prefix = upstream.url
    source = source_config(upstream, ["personal"], url=local_url(upstream), allowed_hosts=[allowed])
    root = tree(propfind(make_client(sources=[source]), "/dav/calendars/"))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL]


def test_a_home_that_parsers_read_differently_never_reaches_the_other_host(make_client, upstream):
    # urlsplit reads the source's own host, urllib3 would connect to the other server with the source's account
    other = FakeUpstream()
    try:
        own = local_url(upstream).rstrip("/").removeprefix("http://")
        upstream.home_prefix = f"http://127.0.0.1:{other.server.server_port}\\@{own}"
        client = make_client(sources=[source_config(upstream, ["personal"], url=local_url(upstream))])
        assert propfind(client, "/dav/calendars/").status_code == 503
        assert other.requests == []
        assert HOME not in [path for _, path in upstream.requests]
    finally:
        other.close()


def test_a_redirect_off_the_origin_is_never_followed(make_client, upstream):
    upstream.well_known_location = upstream.url + "/remote.php/dav/"
    client = make_client(sources=[source_config(upstream, ["personal"], url=local_url(upstream))])
    assert propfind(client, "/dav/calendars/").status_code == 503
    assert "/remote.php/dav/" not in [path for _, path in upstream.requests]


def test_a_malformed_redirect_is_an_upstream_error(upstream, monkeypatch):
    source = caldav.Source(source_config(upstream, ["personal"]), caldav.Settings(sources=()))
    moved = caldav.Upstream(301, {"Location": "http://[oops/"}, b"")
    monkeypatch.setattr(source, "request", lambda *args, **kwargs: moved)
    with pytest.raises(caldav.UpstreamError):
        source.propfind(upstream.url + "/", b"", "0", time.monotonic() + 5)


@pytest.mark.parametrize("place", ["principal", "home"])
def test_a_malformed_discovery_href_fails_the_source_not_the_proxy(make_client, upstream, capsys, place):
    if place == "principal":
        upstream.principal_href = "http://[oops/principal/"
    else:
        upstream.home_prefix = "http://[oops"
    client = make_client()
    assert propfind(client, "/dav/calendars/").status_code == 503
    assert propfind(client, ALICE).status_code == 503
    settings = caldav.Settings(sources=(source_config(upstream, ["alice-shared"]),))
    assert caldav.list_calendars(settings) == 1
    assert "discovery failed" in capsys.readouterr().out


def test_a_calendar_with_a_malformed_href_is_left_out_alone(make_client, upstream, caplog, capsys):
    caplog.set_level(logging.WARNING)
    upstream.extra_home_response = (
        b'<d:response xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:href>http://[oops/cal/</d:href>'
        b"<d:propstat><d:prop><d:resourcetype><d:collection/><c:calendar/></d:resourcetype></d:prop>"
        b"<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
    )
    root = tree(propfind(make_client(), "/dav/calendars/"))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL, ALICE]
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "moonie-caldav")
    assert "source work: 1 calendars with a malformed address left out" in text
    assert "oops" not in text
    settings = caldav.Settings(sources=(source_config(upstream, ["alice-shared"]),))
    assert caldav.list_calendars(settings) == 0
    assert "* alice-shared | Alice | VEVENT" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://dav.example.org/x", True),
        ("http://dav.example.org/x", False),
        ("https://dav.example.org:8443/x", True),
        ("https://p12-caldav.example.net/x", True),
        ("http://p12-caldav.example.net/x", False),
        ("https://example.net/x", False),
        ("https://evil.example.org/x", False),
        ("https://dav.example.org.evil.test/x", False),
        ("ftp://dav.example.org/x", False),
        ("http://[oops/x", False),
        ("https://DAV.Example.ORG/x", True),
        ("https://dav.example.org./x", False),
        ("https://\uff44\uff41\uff56.example.org/x", False),
        ("https://dav.example.org:99999/x", False),
        # Parsed one way by urlsplit, another by urllib3 (which sends the request): refused either way round
        ("https://evil.example\\@dav.example.org/x/", False),
        ("https://dav.example.org:443\\@evil.example/", False),
        ("https://dav.example.org\\x", False),
        ("https://evil.example#@dav.example.org/", False),
        ("https://evil.example?@dav.example.org/", False),
        ("https://dav.example.org/x#@evil.example/", True),
        ("https://dav.example.org/x?@evil.example/", True),
        ("https://me@dav.example.org/x", False),
        ("https://me:pw@dav.example.org/x", False),
        ("https://:@dav.example.org/x", False),
        ("https://dav.example.org/x y", False),
        ("https://dav.example.org/x\ty", False),
        ("https://dav.example.org/x\x00", False),
        ("https://dav.example.org/x\x7f", False),
        ("https://dav.example.org/x\u3000", False),
        (" https://dav.example.org/x", False),
        # Only a plain hostname or an IP literal reaches the wildcard match
        ("https://p12.example.net/x", True),
        ("https://evil.example%2f.example.net/x", False),
        ("https://evil.example|.example.net/x", False),
        ("https://evil_host.example.net/x", True),
        ("https://_evil.example.net/x", False),
        ("https://evil_.example.net/x", False),
        ("https://-evil.example.net/x", False),
        ("https://evil..example.net/x", False),
        # A port is 1 to 65535, written without a leading zero
        ("https://dav.example.org:443/x", True),
        ("https://dav.example.org:0/x", False),
        ("https://dav.example.org:/x", False),
        ("https://dav.example.org:0443/x", False),
        ("https://dav.example.org:65535/x", True),
        ("https://p12.example.net:08443/x", False),
    ],
)
def test_allowed_targets(url, allowed):
    config = caldav.SourceConfig(
        "work", "https://dav.example.org/", "me", "pw", True, (), allowed_hosts=("*.example.net",)
    )
    assert caldav.Source(config, caldav.Settings(sources=())).allowed(url) is allowed


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://[fe80::1]/x", True),
        ("https://[FE80::1]:8443/x", True),
        ("https://[fe80::1%25eth0]/x", False),
        ("https://[fe80::1]:0/x", False),
    ],
)
def test_allowed_ip_literal_targets(url, allowed):
    config = caldav.SourceConfig("work", "https://[fe80::1]/", "me", "pw", True, ())
    assert caldav.Source(config, caldav.Settings(sources=())).allowed(url) is allowed


@pytest.mark.parametrize(
    "url", ["http://caldav_server:5232/x", "http://dav_1.example_net:5232/x", "https://caldav_server/x"]
)
def test_an_underscore_host_reads_the_same_to_both_parsers(url):
    # Docker service and container names use `_`: urlsplit and urllib3 (which sends the request) agree on them
    assert urlsplit(url).hostname == parse_url(url).host
    assert urlsplit(url).port == parse_url(url).port
    config = caldav.SourceConfig("work", url.removesuffix("x"), "me", "pw", True, ())
    assert caldav.Source(config, caldav.Settings(sources=())).allowed(url)


def test_a_source_on_a_docker_service_name_works_end_to_end(make_client, upstream, monkeypatch):
    # The fake upstream answers as `caldav_server`, the way a compose service would
    real = socket.getaddrinfo

    def resolve(host, *args, **kwargs):
        return real("127.0.0.1" if host == "caldav_server" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    url = upstream.url.replace("127.0.0.1", "caldav_server") + "/"
    upstream.home_prefix = upstream.url.replace("127.0.0.1", "caldav_server")
    root = tree(propfind(make_client(sources=[source_config(upstream, ["personal"], url=url)]), "/dav/calendars/"))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL]


# --- Synthesized resources -----------------------------------------------------------------------------------------


def test_the_principal_points_at_the_home(make_client, upstream):
    props = [caldav.q(C, "calendar-home-set"), caldav.q(D, "current-user-principal"), caldav.q(C, "nope")]
    root = tree(propfind(make_client(), "/dav/principal/", props, "0"))
    assert prop(root, "/dav/principal/", "c:calendar-home-set/d:href").text == "/dav/calendars/"
    assert prop(root, "/dav/principal/", "d:current-user-principal/d:href").text == "/dav/principal/"
    assert missing(root, "/dav/principal/") == {caldav.q(C, "nope")}
    assert upstream.requests == []


@pytest.mark.parametrize("path", ["/", "/dav/", "/dav"])
def test_the_root_names_the_principal(make_client, path):
    root = tree(propfind(make_client(), path, [caldav.q(D, "current-user-principal")], "0"))
    assert root.findtext(".//d:current-user-principal/d:href", namespaces=NS) == "/dav/principal/"


def test_well_known_redirects_to_dav(make_client):
    response = make_client().open("/.well-known/caldav", method="PROPFIND")
    assert response.status_code == 301
    assert response.headers["Location"] == "/dav/"


def test_options_advertise_caldav_and_reads_only(make_client):
    response = make_client().open(PERSONAL, method="OPTIONS", headers=basic())
    assert response.status_code == 200
    assert "calendar-access" in response.headers["DAV"]
    assert response.headers["Allow"] == "OPTIONS, GET, HEAD, PROPFIND, REPORT"


def test_depth_infinity_is_served_as_one(make_client, upstream):
    root = tree(propfind(make_client(), "/dav/calendars/", depth="infinity"))
    assert PERSONAL in hrefs(root)


# --- Read-only -----------------------------------------------------------------------------------------------------


def privileges(root, href) -> set[str]:
    node = prop(root, href, "d:current-user-privilege-set")
    return {child.tag for child in node.iterfind("d:privilege/*", NS)}


def test_every_calendar_and_event_is_read_only(make_client):
    client = make_client()
    want = [caldav.q(D, "current-user-privilege-set"), caldav.q(D, "owner")]
    readonly = {caldav.q(D, "read"), caldav.q(D, "read-current-user-privilege-set")}
    root = tree(propfind(client, "/dav/calendars/", want))
    assert privileges(root, PERSONAL) == readonly
    assert prop(root, PERSONAL, "d:owner/d:href").text == "/dav/principal/"
    root = tree(propfind(client, PERSONAL, want))
    assert privileges(root, PERSONAL) == readonly
    assert privileges(root, PERSONAL + "event-1.ics") == readonly
    assert privileges(tree(propfind(client, "/dav/principal/", want, "0")), "/dav/principal/") == readonly


@pytest.mark.parametrize("method", caldav.WRITE_METHODS)
def test_writes_are_refused_and_never_forwarded(make_client, upstream, method):
    client = make_client()
    for path in (PERSONAL, PERSONAL + "event-1.ics", PERSONAL + "new.ics", "/dav/calendars/", "/"):
        if method == "PROPPATCH" and path == PERSONAL:
            continue  # answered with a 207 of refusals, see below
        response = client.open(path, method=method, data=ics("x", "x", 1), headers=basic())
        assert response.status_code == 403
        assert client.open(path, method=method).status_code == 401
    assert upstream.writes() == []


PROPPATCH = b"""<d:propertyupdate xmlns:d="DAV:" xmlns:x="http://apple.com/ns/ical/">
  <d:set><d:prop><x:calendar-color>#FF0000FF</x:calendar-color><x:calendar-order>3</x:calendar-order></d:prop></d:set>
  <d:remove><d:prop><d:displayname/></d:prop></d:remove>
</d:propertyupdate>"""


def test_proppatch_on_a_kept_calendar_refuses_each_property_in_a_207(make_client, upstream):
    client = make_client()
    warm(client, upstream)
    response = client.open(ALICE, method="PROPPATCH", data=PROPPATCH, headers=basic())
    root = tree(response)
    assert hrefs(root) == [ALICE]
    stats = root.findall("d:response/d:propstat", NS)
    assert [s.findtext("d:status", namespaces=NS) for s in stats] == ["HTTP/1.1 403 Forbidden"]
    assert [child.tag for child in stats[0].find("d:prop", NS)] == [
        caldav.q(caldav.ICAL, "calendar-color"),
        caldav.q(caldav.ICAL, "calendar-order"),
        caldav.q(D, "displayname"),
    ]
    assert b"#FF0000FF" not in response.data
    assert upstream.requests == []


def test_proppatch_elsewhere_stays_403(make_client, upstream):
    client = make_client()
    warm(client, upstream)
    for path in (ALICE + "a1.ics", "/dav/calendars/", "/dav/principal/", "/"):
        assert client.open(path, method="PROPPATCH", data=PROPPATCH, headers=basic()).status_code == 403
    for body in (b"", b"<d:propfind xmlns:d='DAV:'/>", b"<d:propertyupdate xmlns:d='DAV:'/>"):
        assert client.open(ALICE, method="PROPPATCH", data=body, headers=basic()).status_code == 400
    assert client.open(ALICE, method="PROPPATCH", data=PROPPATCH).status_code == 401
    assert upstream.requests == []


def test_propfind_on_an_event_is_forwarded_with_depth_zero(make_client, upstream):
    client = make_client()
    warm(client, upstream)
    for depth in ("0", "1"):
        root = tree(propfind(client, ALICE + "a1.ics", [caldav.q(D, "getetag")], depth))
        assert hrefs(root) == [ALICE + "a1.ics"]
        assert prop(root, ALICE + "a1.ics", "d:getetag").text.startswith('"')
        assert upstream.requests[-1] == ("PROPFIND", HOME + "alice-shared/a1.ics")
        assert upstream.last_depth == "0"
    assert propfind(client, ALICE + "nope.ics", [caldav.q(D, "getetag")], "0").status_code == 404


def test_the_principal_has_an_address_set_and_a_report_set(make_client, upstream):
    want = [caldav.q(C, "calendar-user-address-set"), caldav.q(D, "supported-report-set")]
    root = tree(propfind(make_client(), "/dav/principal/", want, "0"))
    assert len(prop(root, "/dav/principal/", "c:calendar-user-address-set")) == 0
    assert len(prop(root, "/dav/principal/", "d:supported-report-set")) == 0


def test_a_calendar_reports_only_the_forwarded_reports(make_client, upstream):
    root = tree(propfind(make_client(), ALICE, [caldav.q(D, "supported-report-set")], "0"))
    reports = prop(root, ALICE, "d:supported-report-set").iterfind("d:supported-report/d:report/*", NS)
    assert {node.tag for node in reports} == set(caldav.REPORT_TAGS)


NEXTCLOUD_PROPS = ["{http://owncloud.org/ns}owner-principal", "{http://nextcloud.org/ns}owner-displayname"]


def test_only_allowlisted_properties_come_back(make_client, upstream):
    client = make_client()
    for path, depth in (("/dav/calendars/", "1"), (ALICE, "1"), (ALICE + "a1.ics", "0")):
        text = propfind(client, path, depth=depth).get_data(as_text=True)
        assert "owner-principal" not in text and "owner-displayname" not in text and "Owner Person" not in text
        assert "invite" not in text and "schedule-default-calendar-URL" not in text
    root = tree(propfind(client, ALICE, NEXTCLOUD_PROPS + [caldav.q(D, "displayname")]))
    assert missing(root, ALICE) == set(NEXTCLOUD_PROPS)
    assert missing(root, ALICE + "a1.ics") == set(NEXTCLOUD_PROPS + [caldav.q(D, "displayname")])
    assert prop(root, ALICE, "d:displayname").text == "Alice"
    root = tree(propfind(client, "/dav/calendars/", NEXTCLOUD_PROPS))
    assert missing(root, ALICE) == set(NEXTCLOUD_PROPS)
    assert "Owner Person" not in report(client, ALICE, CALENDAR_QUERY).get_data(as_text=True)


# --- Authentication ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        basic(password="wrong"),
        basic(user="other"),
        basic(password=CLIENT_PASSWORD + "x"),
        basic(password=CLIENT_PASSWORD * 40),
        basic(user=CLIENT_PASSWORD, password="reader"),
        {"Authorization": "Bearer " + CLIENT_PASSWORD},
    ],
)
def test_a_client_without_the_account_gets_401(make_client, upstream, headers):
    response = make_client().open(PERSONAL, method="PROPFIND", headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith('Basic realm="Moonie CalDAV"')
    assert upstream.requests == []


def test_the_proxy_keeps_only_digests_of_the_account():
    proxy = caldav.Proxy(caldav.Settings(sources=()), "reader", CLIENT_PASSWORD)
    assert CLIENT_PASSWORD.encode() not in repr(vars(proxy)).encode()


def test_a_failed_sign_in_logs_the_peer_and_the_first_forwarded_address(make_client, caplog):
    caplog.set_level(logging.WARNING)
    client = make_client()
    forged = {"X-Forwarded-For": "203.0.113.9 <forged>\t%0A, 198.51.100.2"}
    client.open(PERSONAL, method="PROPFIND", headers={**forged, **basic(password="wrong")})
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "moonie-caldav")
    assert "401 from 127.0.0.1 (first X-Forwarded-For entry: 203.0.113.9forged0A)" in text
    client.open(PERSONAL, method="PROPFIND", headers={"Authorization": "Bearer x"})
    assert "401 from 127.0.0.1 (first X-Forwarded-For entry: -)" in caplog.text


def test_a_bare_probe_without_credentials_logs_below_warning(make_client, caplog):
    # Clients ask once without credentials to learn the realm: that is no failed sign-in
    caplog.set_level(logging.DEBUG)
    make_client().open(PERSONAL, method="PROPFIND")
    records = [r for r in caplog.records if r.name == "moonie-caldav" and "401 from" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.DEBUG]


def test_health_needs_no_account_and_no_upstream(make_client, upstream):
    response = make_client().get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}
    assert upstream.requests == []


# --- Forwarded PROPFIND and REPORT ---------------------------------------------------------------------------------


def test_calendar_propfind_rewrites_every_href(make_client, upstream):
    root = tree(propfind(make_client(), ALICE, [caldav.q(D, "getetag"), caldav.q(CS, "getctag")]))
    assert hrefs(root) == [ALICE, ALICE + "a1.ics", ALICE + "040000008200E0@example.org.ics"]
    assert prop(root, ALICE, "cs:getctag").text == "ctag-1"
    assert prop(root, ALICE + "a1.ics", "d:getetag").text.startswith('"')


def test_absolute_upstream_hrefs_are_rewritten_too(make_client, upstream):
    upstream.absolute_hrefs = True
    client = make_client()
    assert hrefs(tree(propfind(client, "/dav/calendars/")))[1:] == [PERSONAL, ALICE]
    assert hrefs(tree(propfind(client, ALICE)))[1] == ALICE + "a1.ics"
    assert upstream.url not in propfind(client, ALICE).get_data(as_text=True)


def test_hrefs_outside_the_kept_calendars_never_come_back(make_client, upstream):
    client = make_client(["personal", "alice-shared"])
    upstream.extra_response = (
        b'<d:response xmlns:d="DAV:"><d:href>' + (HOME + "bob-shared/b1.ics").encode() + b"</d:href>"
        b"<d:propstat><d:prop><d:getetag>x</d:getetag></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        b"</d:response>"
    )
    text = propfind(client, ALICE).get_data(as_text=True)
    assert "b1.ics" not in text and "bob" not in text
    # A property holding an outside href (sharing invites) is left out; one pointing at a kept calendar is mapped
    root = tree(propfind(client, ALICE, [caldav.q(CS, "invite"), caldav.q(C, "schedule-default-calendar-URL")], "0"))
    assert "mailto" not in etree.tostring(root).decode()
    assert caldav.q(CS, "invite") in missing(root, ALICE)
    # Not on the property allowlist, although its href maps to a kept calendar
    assert caldav.q(C, "schedule-default-calendar-URL") in missing(root, ALICE)


def test_dropped_upstream_hrefs_are_counted_in_the_log(make_client, upstream, caplog):
    caplog.set_level(logging.INFO)
    upstream.extra_response = (
        b'<d:response xmlns:d="DAV:"><d:href>' + (HOME + "bob-shared/b1.ics").encode() + b"</d:href>"
        b"<d:propstat><d:prop><d:getetag>x</d:getetag></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        b"</d:response>"
    )
    propfind(make_client(), ALICE)
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "moonie-caldav")
    assert "source work: 1 upstream responses outside the calendar left out" in text
    assert "bob" not in text


def test_upstream_principal_hrefs_never_leak(make_client, upstream):
    text = propfind(make_client(), ALICE).get_data(as_text=True)
    assert "remote.php" not in text and "owner" not in text.replace("d:owner", "")


CALENDAR_QUERY = b"""<?xml version="1.0"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/><c:calendar-data/></d:prop>
  <c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
    <c:time-range start="20261201T000000Z" end="20261231T000000Z"/>
  </c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>"""


def test_calendar_query_is_forwarded_and_rewritten(make_client, upstream):
    root = tree(report(make_client(), ALICE, CALENDAR_QUERY))
    assert hrefs(root) == [ALICE + "a1.ics", ALICE + "040000008200E0@example.org.ics"]
    assert "Alice standup" in prop(root, ALICE + "a1.ics", "c:calendar-data").text
    assert b"time-range" in upstream.last_body


def multiget(*targets: str) -> bytes:
    inner = "".join(f"<d:href>{target}</d:href>" for target in targets)
    return (
        '<c:calendar-multiget xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        f"<d:prop><d:getetag/><c:calendar-data/></d:prop>{inner}</c:calendar-multiget>"
    ).encode()


def test_multiget_hrefs_are_rewritten_both_ways(make_client, upstream):
    body = multiget(
        ALICE + "a1.ics", "http://localhost" + ALICE + "040000008200E0%40example.org.ics", ALICE + "gone.ics"
    )
    root = tree(report(make_client(), ALICE, body))
    assert hrefs(root) == [ALICE + "a1.ics", ALICE + "040000008200E0@example.org.ics", ALICE + "gone.ics"]
    gone = [r for r in root.findall("d:response", NS) if r.findtext("d:status", namespaces=NS)]
    assert [r.findtext("d:href", namespaces=NS) for r in gone] == [ALICE + "gone.ics"]
    sent = etree.fromstring(upstream.last_body)
    assert [n.text for n in sent.iter(caldav.q(D, "href"))] == [
        HOME + "alice-shared/a1.ics",
        HOME + "alice-shared/040000008200E0@example.org.ics",
        HOME + "alice-shared/gone.ics",
    ]


@pytest.mark.parametrize(
    "target",
    [
        PERSONAL + "event-1.ics",
        "/dav/calendars/work--bob-shared/b1.ics",
        ALICE + "../work--bob-shared/b1.ics",
        ALICE + "%2e%2e/work--bob-shared/b1.ics",
        ALICE + "a%2Fb.ics",
        ALICE,
        HOME + "bob-shared/b1.ics",
        "http://evil.example.org" + ALICE + "a1.ics",
        "file:///etc/passwd",
        ALICE + "a1.ics?x=1",
    ],
)
def test_multiget_refuses_hrefs_outside_the_calendar(make_client, upstream, target):
    client = make_client()
    warm(client, upstream)
    response = report(client, ALICE, multiget(ALICE + "a1.ics", target))
    assert response.status_code == 403
    assert not [m for m, _ in upstream.requests if m == "REPORT"]


def sync(token: str = "") -> bytes:
    return (
        '<d:sync-collection xmlns:d="DAV:"><d:sync-token>'
        + token
        + "</d:sync-token><d:sync-level>1</d:sync-level><d:prop><d:getetag/></d:prop></d:sync-collection>"
    ).encode()


def test_sync_collection_passes_the_token_through(make_client, upstream):
    client = make_client()
    root = tree(report(client, ALICE, sync(), "0"))
    assert hrefs(root) == [ALICE + "a1.ics", ALICE + "040000008200E0@example.org.ics"]
    token = root.findtext("d:sync-token", namespaces=NS)
    assert token == "http://sabre.io/ns/sync/1"
    upstream.calendars["alice-shared"].token = 2
    upstream.calendars["alice-shared"].deleted["old.ics"] = 2
    root = tree(report(client, ALICE, sync(token), "0"))
    gone = [r for r in root.findall("d:response", NS) if r.findtext("d:status", namespaces=NS)]
    assert [r.findtext("d:href", namespaces=NS) for r in gone] == [ALICE + "old.ics"]
    assert root.findtext("d:sync-token", namespaces=NS) == "http://sabre.io/ns/sync/2"


def test_sync_collection_is_always_sent_with_depth_zero(make_client, upstream):
    tree(report(make_client(), ALICE, sync(), "1"))
    assert upstream.last_depth == "0"


def test_calendar_query_keeps_the_client_depth(make_client, upstream):
    tree(report(make_client(), ALICE, CALENDAR_QUERY, "1"))
    assert upstream.last_depth == "1"


def test_an_invalid_sync_token_keeps_its_precondition_only(make_client, upstream):
    response = report(make_client(), ALICE, sync("bogus"), "0")
    assert response.status_code == 403
    root = etree.fromstring(response.data)
    assert root.find("d:valid-sync-token", NS) is not None
    assert b"secret" not in response.data and b"remote.php" not in response.data


def test_an_unknown_report_is_refused(make_client, upstream):
    body = b'<c:free-busy-query xmlns:c="urn:ietf:params:xml:ns:caldav"/>'
    assert report(make_client(), ALICE, body).status_code == 403
    assert report(make_client(), "/dav/principal/", CALENDAR_QUERY).status_code == 403
    assert not [m for m, _ in upstream.requests if m == "REPORT"]


@pytest.mark.parametrize("target", ["http://[oops" + ALICE + "a1.ics", "http://localhost:99999" + ALICE + "a1.ics"])
def test_a_malformed_multiget_href_is_refused_not_a_crash(make_client, upstream, target):
    client = make_client()
    warm(client, upstream)
    assert report(client, ALICE, multiget(ALICE + "a1.ics", target)).status_code == 403
    assert not [m for m, _ in upstream.requests if m == "REPORT"]


@pytest.mark.parametrize("href", ["http://[oops/x.ics", "http://127.0.0.1:99999/x.ics"])
def test_a_malformed_upstream_href_is_dropped_not_a_crash(make_client, upstream, href):
    upstream.extra_response = (
        b'<d:response xmlns:d="DAV:"><d:href>' + href.encode() + b"</d:href>"
        b"<d:propstat><d:prop><d:getetag>x</d:getetag></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        b"</d:response>"
    )
    root = tree(propfind(make_client(), ALICE))
    assert hrefs(root) == [ALICE, ALICE + "a1.ics", ALICE + "040000008200E0@example.org.ics"]
    mapper = caldav.Mapper(upstream.url + HOME, [])
    assert mapper.to_local(href) is None


def test_event_names_keep_no_path_parameter_separators(make_client, upstream):
    assert ";" not in caldav.URL_SAFE and "=" not in caldav.URL_SAFE
    client = make_client()
    warm(client, upstream)
    client.get(ALICE + "..;", headers=basic())
    client.get(ALICE + "a=b;c.ics", headers=basic())
    assert upstream.raw_targets[-2].endswith("/alice-shared/..%3B")
    assert upstream.raw_targets[-1].endswith("/alice-shared/a%3Db%3Bc.ics")


def test_event_names_with_spaces_and_non_ascii_both_ways(make_client, upstream):
    events = upstream.calendars["alice-shared"].events
    events["team meeting.ics"] = ics("t1", "Team meeting", 20)
    events["réunion.ics"] = ics("r1", "Réunion", 21)
    client = make_client()
    listed = hrefs(tree(propfind(client, ALICE)))
    assert ALICE + "team%20meeting.ics" in listed and ALICE + "r%C3%A9union.ics" in listed
    for local in ("team%20meeting.ics", "r%C3%A9union.ics"):
        assert client.get(ALICE + local, headers=basic()).status_code == 200
    root = tree(report(client, ALICE, multiget(ALICE + "team%20meeting.ics", ALICE + "r%C3%A9union.ics")))
    assert hrefs(root) == [ALICE + "team%20meeting.ics", ALICE + "r%C3%A9union.ics"]
    assert "Réunion" in prop(root, ALICE + "r%C3%A9union.ics", "c:calendar-data").text
    sent = etree.fromstring(upstream.last_body)
    assert [n.text for n in sent.iter(caldav.q(D, "href"))] == [
        HOME + "alice-shared/team%20meeting.ics",
        HOME + "alice-shared/r%C3%A9union.ics",
    ]


def test_two_sources_on_one_host_never_cross_map(make_client, upstream):
    school_alice = "/dav/calendars/school--alice-shared/"
    sources = [source_config(upstream, ["personal"]), source_config(upstream, ["alice-shared"], name="school")]
    client = make_client(sources=sources)
    # An answer for school's calendar naming work's event: dropped, never mapped to work's calendar
    upstream.extra_response = (
        b'<d:response xmlns:d="DAV:"><d:href>' + (HOME + "personal/event-1.ics").encode() + b"</d:href>"
        b"<d:propstat><d:prop><d:getetag>x</d:getetag></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
        b"</d:response>"
    )
    text = propfind(client, school_alice).get_data(as_text=True)
    assert "event-1" not in text and "work--" not in text
    assert report(client, school_alice, multiget(PERSONAL + "event-1.ics")).status_code == 403
    assert report(client, PERSONAL, multiget(school_alice + "a1.ics")).status_code == 403


def test_an_upstream_error_keeps_dav_and_caldav_elements_only():
    body = (
        b'<d:error xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:s="http://sabredav.org/ns">'
        b"<d:valid-sync-token/><c:valid-filter/><s:exception>Sabre\\DAV\\Exception</s:exception>"
        b"<s:message>at /secret/path</s:message></d:error>"
    )
    response = caldav.dav_error(403, body)
    root = etree.fromstring(response.data)
    assert [child.tag for child in root] == [caldav.q(D, "valid-sync-token"), caldav.q(C, "valid-filter")]
    assert b"sabredav" not in response.data and b"secret" not in response.data


@pytest.mark.parametrize("path", ["/dav/calendars/", PERSONAL, PERSONAL + "event-1.ics", "/health"])
def test_an_unknown_method_lists_only_read_methods(make_client, path):
    response = make_client().open(path, method="FROBNICATE", headers=basic())
    assert response.status_code == 405
    assert response.headers["Allow"] in ("OPTIONS, GET, HEAD, PROPFIND, REPORT", "GET, HEAD")


# --- GET -----------------------------------------------------------------------------------------------------------


def test_get_an_event(make_client, upstream):
    client = make_client()
    response = client.get(ALICE + "040000008200E0@example.org.ics", headers=basic())
    assert response.status_code == 200
    assert "Alice review" in response.get_data(as_text=True)
    assert response.headers["Content-Type"].startswith("text/calendar")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    etag = response.headers["ETag"]
    assert (
        client.get(ALICE + "040000008200E0@example.org.ics", headers={"If-None-Match": etag, **basic()}).status_code
        == 304
    )
    head = client.head(ALICE + "a1.ics", headers=basic())
    assert head.status_code == 200 and head.data == b""
    assert client.get(ALICE + "nope.ics", headers=basic()).status_code == 404


@pytest.mark.parametrize("upstream_type", ["text/html; charset=utf-8", "application/xhtml+xml", "image/svg+xml"])
def test_get_always_answers_text_calendar(make_client, upstream, upstream_type):
    upstream.event_content_type = upstream_type
    for method in ("GET", "HEAD"):
        response = make_client().open(ALICE + "a1.ics", method=method, headers=basic())
        assert response.status_code == 200
        assert response.headers["Content-Type"] == "text/calendar; charset=utf-8"


# --- Hostile input -------------------------------------------------------------------------------------------------

XXE = b"""<?xml version="1.0"?>
<!DOCTYPE d:propfind [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<d:propfind xmlns:d="DAV:"><d:prop><d:displayname>&xxe;</d:displayname></d:prop></d:propfind>"""

LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">]>
<d:propfind xmlns:d="DAV:"><d:prop><d:displayname>&lol3;</d:displayname></d:prop></d:propfind>"""


@pytest.mark.parametrize(
    "body",
    [XXE, LAUGHS, XXE.decode().replace('"1.0"', '"1.0" encoding="UTF-16"').encode("utf-16"), b"<d:propfind", b"\xff"],
)
def test_hostile_or_broken_xml_is_refused(make_client, upstream, body):
    client = make_client()
    warm(client, upstream)
    for path in (ALICE, "/dav/calendars/", "/dav/principal/"):
        response = client.open(path, method="PROPFIND", data=body, headers=basic())
        assert response.status_code == 400
        assert b"root:" not in response.data
    assert report(client, ALICE, body).status_code == 400
    assert upstream.requests == []


def test_parse_xml_refuses_entities():
    for body in (XXE, LAUGHS):
        with pytest.raises(caldav.BadXml):
            caldav.parse_xml(body)


def test_upstream_answers_skip_the_doctype_byte_scan_but_keep_the_parser_checks():
    event = b'<d:multistatus xmlns:d="DAV:"><d:response><d:href>/x</d:href></d:response><![CDATA[<!DOCTYPE html>]]>'
    assert caldav.parse_upstream(event + b"</d:multistatus>").tag == f"{{{D}}}multistatus"
    for body in (XXE, LAUGHS, XXE.decode().replace('"1.0"', '"1.0" encoding="UTF-16"').encode("utf-16")):
        with pytest.raises(caldav.BadXml):
            caldav.parse_upstream(body)


def test_an_event_holding_a_doctype_in_cdata_is_served(make_client, upstream):
    text = "<!DOCTYPE html><!ENTITY x 'y'><p>agenda</p>"
    upstream.calendars["alice-shared"].events["a1.ics"] = ics("a1", "Alice standup", 14).replace(
        "SUMMARY:", f"DESCRIPTION:{text}\r\nSUMMARY:"
    )
    upstream.cdata = True
    client = make_client()
    root = tree(report(client, ALICE, CALENDAR_QUERY))
    assert text in prop(root, ALICE + "a1.ics", "c:calendar-data").text
    sync = b'<d:sync-collection xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:sync-token/>'
    sync += b"<d:prop><c:calendar-data/></d:prop></d:sync-collection>"
    assert text in prop(tree(report(client, ALICE, sync, depth="0")), ALICE + "a1.ics", "c:calendar-data").text


def test_a_large_body_is_refused(make_client, upstream):
    client = make_client(max_body=1024)
    response = client.open(ALICE, method="REPORT", data=b"<a>" + b"x" * 2048 + b"</a>", headers=basic())
    assert response.status_code == 413
    assert upstream.requests == []


@pytest.mark.parametrize(
    "path",
    [
        "/dav/calendars/work--alice-shared/../work--bob-shared/b1.ics",
        "/dav/calendars/work--alice-shared/a\\b.ics",
        "/dav/calendars/work--alice-shared/a\x00b.ics",
        "/dav/calendars/work--alice-shared/a\x7fb.ics",
        "/dav/calendars/work--alice-shared/a1.ics/",
        "/dav/calendars/work--alice-shared/%2e%2e",
        "/dav/calendars/work--alice-shared/a%2fb",
        "/dav/calendars/work--alice-shared/x/y.ics",
        "/dav/calendars/work--nope/",
        "/dav/calendars/alice-shared/",
        "/remote.php/dav/calendars/owner/bob-shared/",
        "/dav/calendars//work--alice-shared/",
        "/dav/principal/../calendars/",
        "/elsewhere",
    ],
)
def test_odd_paths_are_404_without_any_upstream_call(make_client, upstream, path):
    client = make_client()
    warm(client, upstream)
    for method in ("PROPFIND", "GET", "REPORT"):
        assert client.open(path, method=method, data=CALENDAR_QUERY, headers=basic()).status_code == 404
    assert upstream.requests == []


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "a%2e", "a\nb", "x" * 256])
def test_valid_name_refuses(name):
    assert not caldav.valid_name(name)


# --- Upstream failures ---------------------------------------------------------------------------------------------


def test_a_slow_upstream_gives_502(make_client, upstream):
    client = make_client(timeout=1)
    warm(client, upstream)
    upstream.delay = 1.5
    response = propfind(client, ALICE)
    assert response.status_code == 502
    assert upstream.url.encode() not in response.data and b"Traceback" not in response.data
    assert client.get(ALICE + "a1.ics", headers=basic()).status_code == 502


def test_a_failing_upstream_gives_502(make_client, upstream):
    client = make_client()
    warm(client, upstream)
    upstream.down = True
    assert propfind(client, ALICE).status_code == 502
    assert report(client, ALICE, CALENDAR_QUERY).status_code == 502


def test_the_home_serves_the_last_list_while_a_source_is_down(make_client, upstream):
    client = make_client(cache=0)
    want = [caldav.q(D, "displayname"), caldav.q(D, "current-user-privilege-set")]
    tree(propfind(client, "/dav/calendars/", want))
    upstream.down = True
    root = tree(propfind(client, "/dav/calendars/", want))
    assert hrefs(root) == ["/dav/calendars/", PERSONAL, ALICE]
    assert prop(root, ALICE, "d:displayname").text == "Alice"
    assert caldav.q(D, "read") in privileges(root, ALICE)


def test_wrong_upstream_credentials_never_give_401(make_client, upstream):
    source = source_config(upstream, ["personal"], password="wrong")
    client = make_client(sources=[source])
    assert propfind(client, "/dav/calendars/").status_code == 503
    assert propfind(client, PERSONAL).status_code == 503


def test_a_source_never_discovered_answers_503_until_it_is(make_client, upstream):
    upstream.down = True
    client = make_client(cache=0)
    for path in ("/dav/calendars/", PERSONAL, PERSONAL + "event-1.ics", "/dav/calendars/work--anything/"):
        response = client.open(path, method="PROPFIND", headers={"Depth": "1", **basic()})
        assert response.status_code == 503, path
        assert response.headers["Retry-After"] == str(caldav.FAILED_RETRY_SECONDS)
    assert client.get(PERSONAL + "event-1.ics", headers=basic()).status_code == 503
    # The home without its listing, and an id of no source, need no discovery
    assert propfind(client, "/dav/calendars/", depth="0").status_code == 207
    assert propfind(client, "/dav/calendars/nope--x/").status_code == 404
    upstream.down = False
    assert hrefs(tree(propfind(client, "/dav/calendars/"))) == ["/dav/calendars/", PERSONAL, ALICE]


def test_one_source_down_at_start_gives_503_not_a_partial_list(make_client, upstream):
    other = FakeUpstream()
    try:
        other.down = True
        sources = [source_config(upstream, ["personal"]), source_config(other, ["alice-shared"], name="school")]
        response = propfind(make_client(sources=sources), "/dav/calendars/")
        assert response.status_code == 503
        assert b"work--personal" not in response.data
    finally:
        other.close()


def test_a_stale_list_is_served_while_one_thread_refreshes(upstream):
    source = caldav.Source(source_config(upstream, ["personal"]), caldav.Settings(sources=(), timeout_seconds=5))
    assert [c.id for c in source.current()] == ["work--personal"]
    source.expires = 0
    upstream.delay = 1.0
    refresher = threading.Thread(target=source.current)
    refresher.start()
    time.sleep(0.2)
    started = time.monotonic()
    assert [c.id for c in source.current()] == ["work--personal"]
    assert time.monotonic() - started < 0.3
    refresher.join()
    # Only the claiming thread went upstream: one discovery, its four requests
    assert [p for _, p in upstream.requests].count("/remote.php/dav/principals/owner/") == 2


def test_a_refresh_between_lookup_and_forward_keeps_every_response(upstream):
    # Another thread swaps in a freshly discovered list (equal calendars, new objects) while a request is served
    settings = caldav.Settings(sources=(source_config(upstream, ["personal", "alice-shared"]),))
    proxy = caldav.Proxy(settings, "reader", CLIENT_PASSWORD)
    client = caldav.create_app(proxy).test_client()
    sync = b'<d:sync-collection xmlns:d="DAV:"><d:sync-token/><d:prop><d:getetag/></d:prop></d:sync-collection>'
    expected = (hrefs(tree(propfind(client, ALICE))), hrefs(tree(report(client, ALICE, sync, depth="0"))))
    assert len(expected[0]) == 3 and len(expected[1]) == 2
    looked_up = proxy.calendar

    def calendar_then_refresh(ident):
        found = looked_up(ident)
        source = found.source
        source.calendars = [dataclasses.replace(item) for item in source.calendars]
        return found

    proxy.calendar = calendar_then_refresh
    assert (hrefs(tree(propfind(client, ALICE))), hrefs(tree(report(client, ALICE, sync, depth="0")))) == expected


def test_a_whole_discovery_is_capped_by_the_timeout(upstream):
    source = caldav.Source(source_config(upstream, ["personal"]), caldav.Settings(sources=(), timeout_seconds=1))
    upstream.delay = 0.4
    started = time.monotonic()
    with pytest.raises(caldav.UpstreamError):
        source.refresh()
    assert time.monotonic() - started < 1.3


def test_sources_are_listed_concurrently(make_client, upstream):
    other = FakeUpstream()
    try:
        sources = [source_config(upstream, ["personal"]), source_config(other, ["alice-shared"], name="school")]
        client = make_client(sources=sources)
        assert propfind(client, "/dav/calendars/").status_code == 207
        upstream.delay = other.delay = 1.0
        started = time.monotonic()
        root = tree(propfind(client, "/dav/calendars/"))
        assert time.monotonic() - started < 1.8
        assert hrefs(root) == ["/dav/calendars/", PERSONAL, "/dav/calendars/school--alice-shared/"]
    finally:
        other.close()


def test_logs_never_carry_urls_or_secrets(make_client, upstream, caplog):
    caplog.set_level(logging.DEBUG)
    client = make_client(timeout=1)
    propfind(client, "/dav/calendars/")
    report(client, ALICE, CALENDAR_QUERY)
    client.get(ALICE + "a1.ics", headers=basic())
    upstream.delay = 1.5
    propfind(client, ALICE)
    # The fake upstream's own server logs in this process too: only the proxy's records count
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "moonie-caldav")
    assert "REPORT calendar 207" in text
    for secret in (upstream.url, "127.0.0.1", PASSWORD, CLIENT_PASSWORD, "alice", "Alice", "remote.php"):
        assert secret not in text, secret


# --- Configuration -------------------------------------------------------------------------------------------------


def write_config(tmp_path, text: str):
    path = tmp_path / "config.yaml"
    path.write_text(text, "utf-8")
    return path


GOOD = """
cache_seconds: 60
sources:
  - name: work
    url: https://caldav.example.org/
    username: me
    password_file: secrets/work
    calendars:
      - alice-shared
      - match: personal
        name: Mine
"""


def test_load_settings(tmp_path):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    settings = caldav.load_settings(write_config(tmp_path, GOOD))
    assert settings.cache_seconds == 60 and settings.timeout_seconds == 20
    source = settings.sources[0]
    assert source.password == "s3cret" and source.verify_tls is True
    assert source.selectors == (caldav.Selector("alice-shared"), caldav.Selector("personal", "Mine"))
    assert "s3cret" not in repr(source)
    assert source.allowed_hosts == ()
    text = GOOD.replace(
        "    username: me\n", "    username: me\n    allowed_hosts: [p01-caldav.example.net, '*.example.com']\n"
    )
    hosts = caldav.load_settings(write_config(tmp_path, text)).sources[0].allowed_hosts
    assert hosts == ("p01-caldav.example.net", "*.example.com")


@pytest.mark.parametrize(
    "url", ["http://caldav_server:5232/", "https://caldav.example.org:8443/dav/", "http://[fe80::1]:5232/"]
)
def test_a_plain_source_url_loads_and_is_allowed_on_its_own_paths(tmp_path, url):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    text = GOOD.replace("https://caldav.example.org/", f"'{url}'").replace(
        "    username: me\n", "    username: me\n    allowed_hosts: [caldav_home.example.net, '*.example_net']\n"
    )
    settings = caldav.load_settings(write_config(tmp_path, text))
    source = caldav.Source(settings.sources[0], settings)
    assert source.allowed(url + "calendars/me/") and source.allowed(url)


def test_a_password_from_the_environment_is_refused(tmp_path, monkeypatch):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    monkeypatch.setenv("WORK_PASSWORD", "from-env")
    text = GOOD.replace("password_file: secrets/work", "password_env: WORK_PASSWORD")
    with pytest.raises(caldav.ConfigError, match="unknown keys"):
        caldav.load_settings(write_config(tmp_path, text))


def test_the_upstream_size_cap_defaults_to_4_mib(tmp_path):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    assert caldav.Settings(sources=()).max_upstream_bytes == 4 << 20
    assert caldav.load_settings(write_config(tmp_path, GOOD)).max_upstream_bytes == 4 << 20


def test_waitress_caps_the_body_and_keeps_it_in_memory(tmp_path, monkeypatch):
    import waitress

    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    (tmp_path / "client").write_text(CLIENT_PASSWORD + "\n", "utf-8")
    monkeypatch.setenv("MOONIE_CALDAV_CONFIG", str(write_config(tmp_path, GOOD)))
    monkeypatch.setenv("MOONIE_CALDAV_USER", "reader")
    monkeypatch.setenv("MOONIE_CALDAV_PASSWORD_FILE", str(tmp_path / "client"))
    monkeypatch.setenv("MOONIE_HTTP_MAX_BODY_BYTES", "4096")
    seen = {}
    monkeypatch.setattr(waitress, "serve", lambda app, **kwargs: seen.update(kwargs))
    assert caldav.main(["app.py"]) == 0
    assert seen["max_request_body_size"] == 4096 and seen["inbuf_overflow"] == 4096


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("name: work", "name: Work"), "name must be"),
        (("name: work", "name: a--b"), "name must be"),
        (("https://caldav.example.org/", "ftp://caldav.example.org/"), "url must be"),
        (("https://caldav.example.org/", "https://u:p@caldav.example.org/"), "url must be"),
        (("password_file: secrets/work", "password_file: secrets/missing"), "cannot read the secret file"),
        (("password_file: secrets/work", "password_env: UNSET_VARIABLE_X"), "unknown keys"),
        (("    password_file: secrets/work\n", ""), "password_file"),
        (("      - alice-shared\n", "      - {match: ''}\n"), "a calendar is"),
        (("cache_seconds: 60", "cache_seconds: -1"), "cache_seconds"),
        (("cache_seconds: 60", "colour: red"), "the configuration holds"),
        (("    username: me\n", "    username: me\n    verify_tls: maybe\n"), "verify_tls"),
        (("    username: me\n", "    username: me\n    allowed_hosts: [Evil Host]\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: evil.example.org\n"), "allowed_hosts"),
        # A source url allowed() would refuse: it would load, then refuse every request as off-origin
        (("https://caldav.example.org/", "https://caldav.example.org./"), "url must be"),
        (("https://caldav.example.org/", "https://caldav.example.org:0443/"), "url must be"),
        (("https://caldav.example.org/", "https://caldav.example.org:0/"), "url must be"),
        (("https://caldav.example.org/", "https://caldav.example.org:/"), "url must be"),
        (("https://caldav.example.org/", "https://[fe80::1%25eth0]/"), "url must be"),
        (("https://caldav.example.org/", "https://caldav%2f.example.org/"), "url must be"),
        (("https://caldav.example.org/", "https://-caldav.example.org/"), "url must be"),
        (("https://caldav.example.org/", "https://caldav..example.org/"), "url must be"),
        (("https://caldav.example.org/", "'https://caldav.example.org\\@evil.example/'"), "url must be"),
        (("    username: me\n", "    username: me\n    allowed_hosts: [dav.example.org.]\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: ['*.example.org.']\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: ['*.']\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: ['a.*.example.org']\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: ['evil%2f.example.org']\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: ['dav.example.org:443']\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: ['-dav.example.org']\n"), "allowed_hosts"),
        (("    username: me\n", "    username: me\n    allowed_hosts: ['a..example.org']\n"), "allowed_hosts"),
    ],
)
def test_bad_settings_are_refused(tmp_path, change, message):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    with pytest.raises(caldav.ConfigError, match=message):
        caldav.load_settings(write_config(tmp_path, GOOD.replace(*change)))


def test_two_sources_cannot_share_a_name(tmp_path):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    text = GOOD + GOOD.split("sources:\n", 1)[1]
    with pytest.raises(caldav.ConfigError, match="share a name"):
        caldav.load_settings(write_config(tmp_path, text))


def test_the_example_configuration_loads(tmp_path, monkeypatch):
    # The example names the container's secrets folder: point it at a test folder instead
    example = (caldav.Path(caldav.__file__).parent / "config.example.yaml").read_text("utf-8")
    example = example.replace("/run/secrets/", "secrets/")
    (tmp_path / "secrets").mkdir()
    for line in example.splitlines():
        if "password_file:" in line:
            target = tmp_path / line.split("password_file:", 1)[1].strip()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x", "utf-8")
    assert len(caldav.load_settings(write_config(tmp_path, example)).sources) == 2


def test_main_refuses_a_short_client_password(tmp_path, monkeypatch):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "work").write_text("s3cret\n", "utf-8")
    (tmp_path / "client").write_text("short\n", "utf-8")
    monkeypatch.setenv("MOONIE_CALDAV_CONFIG", str(write_config(tmp_path, GOOD)))
    monkeypatch.setenv("MOONIE_CALDAV_USER", "reader")
    monkeypatch.setenv("MOONIE_CALDAV_PASSWORD_FILE", str(tmp_path / "client"))
    assert caldav.main(["app.py"]) == 2
    monkeypatch.setenv("MOONIE_CALDAV_USER", "a:b")
    assert caldav.main(["app.py"]) == 2


def test_the_calendars_command_lists_every_calendar(upstream, capsys):
    settings = caldav.Settings(sources=(source_config(upstream, ["alice-shared"]),))
    assert caldav.list_calendars(settings) == 0
    out = capsys.readouterr().out
    assert "* alice-shared | Alice | VEVENT" in out
    assert "  bob-shared | Bob | VEVENT" in out
    assert "  tasks | Tasks | VTODO" in out
    assert "inbox" not in out


def test_the_calendars_command_reports_a_failed_source(upstream, capsys):
    settings = caldav.Settings(sources=(source_config(upstream, ["alice-shared"], password="wrong"),))
    assert caldav.list_calendars(settings) == 1
    assert "discovery failed" in capsys.readouterr().out
