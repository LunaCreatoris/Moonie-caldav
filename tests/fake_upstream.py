"""A fake CalDAV server shaped like SabreDAV (the server most hosted CalDAV providers run), for the tests.

One account (`owner`), its principal, its calendar home and a few calendars: the owner's own, two colleagues'
shared into the home, a task list and the scheduling inbox and outbox that every Sabre home holds. It answers
PROPFIND, REPORT (calendar-query, calendar-multiget, sync-collection) and GET, and records every request it gets so
that a test can prove that a request never reached it. It also accepts writes, so that a test can prove the proxy
never sends one.
"""

import threading
import time
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit

from flask import Flask, Response, request
from lxml import etree
from werkzeug.serving import make_server

D = "DAV:"
C = "urn:ietf:params:xml:ns:caldav"
CS = "http://calendarserver.org/ns/"
ICAL = "http://apple.com/ns/ical/"
OC = "http://owncloud.org/ns"
NC = "http://nextcloud.org/ns"
NSMAP = {"d": D, "cal": C, "cs": CS, "x1": ICAL, "oc": OC, "nc": NC}
USER, PASSWORD = "owner", "upstream-password"
HOME = "/remote.php/dav/calendars/owner/"
PRINCIPAL = "/remote.php/dav/principals/owner/"


def q(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}"


def ics(uid: str, summary: str, day: int) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//fake//EN\r\nBEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nDTSTAMP:20261201T000000Z\r\nDTSTART:202612{day:02d}T090000Z\r\n"
        f"DTEND:202612{day:02d}T100000Z\r\nSUMMARY:{summary}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )


@dataclass
class FakeCalendar:
    displayname: str
    components: tuple[str, ...] = ("VEVENT",)
    events: dict[str, str] = field(default_factory=dict)
    token: int = 1
    deleted: dict[str, int] = field(default_factory=dict)

    def etag(self, name: str) -> str:
        return f'"{abs(hash(self.events[name])) % 10**8}"'


def default_calendars() -> dict[str, FakeCalendar]:
    return {
        "personal": FakeCalendar("Personal", events={"event-1.ics": ics("p1", "Dentist", 10)}),
        "alice-shared": FakeCalendar(
            "Alice",
            events={
                "a1.ics": ics("a1", "Alice standup", 14),
                "040000008200E0@example.org.ics": ics("a2", "Alice review", 15),
            },
        ),
        "bob-shared": FakeCalendar("Bob", events={"b1.ics": ics("b1", "Bob secret meeting", 16)}),
        "tasks": FakeCalendar("Tasks", components=("VTODO",)),
    }


class FakeUpstream:
    def __init__(self) -> None:
        self.reset()
        self.app = self.build()
        self.server = make_server("127.0.0.1", 0, self.app, threaded=True)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def reset(self) -> None:
        self.calendars = default_calendars()
        self.requests: list[tuple[str, str]] = []
        self.delay = 0.0
        self.absolute_hrefs = False
        self.down = False
        self.extra_response: bytes | None = None
        self.last_body = b""
        self.last_depth: str | None = None
        # Where the well-known redirect points, and a prefix (scheme and host) put before the calendar home's href
        self.well_known_location = "/remote.php/dav/"
        self.home_prefix = ""
        # The principal's href in the discovery answer, and one more response put in the home's listing
        self.principal_href = PRINCIPAL
        self.extra_home_response: bytes | None = None
        # The Content-Type of an event's GET
        self.event_content_type = "text/calendar"
        # Send calendar-data in a CDATA section, raw, as some servers do
        self.cdata = False
        # Request targets as sent on the wire, before any decoding
        self.raw_targets: list[str] = []

    def close(self) -> None:
        self.server.shutdown()

    # --- helpers --------------------------------------------------------------------------------------------------

    def href(self, path: str) -> str:
        return self.url + path if self.absolute_hrefs else path

    def writes(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p in self.requests if m not in ("PROPFIND", "REPORT", "GET", "HEAD", "OPTIONS")]

    def calendar_props(self, name: str) -> dict:
        calendar = self.calendars[name]
        comps = etree.Element(q(C, "supported-calendar-component-set"))
        for comp in calendar.components:
            etree.SubElement(comps, q(C, "comp"), name=comp)
        privileges = etree.Element(q(D, "current-user-privilege-set"))
        for priv in ("read", "write", "write-content", "write-properties", "bind", "unbind", "all"):
            etree.SubElement(etree.SubElement(privileges, q(D, "privilege")), q(D, priv))
        reports = etree.Element(q(D, "supported-report-set"))
        for report in (
            q(D, "expand-property"),
            q(D, "principal-property-search"),
            q(C, "calendar-query"),
            q(C, "calendar-multiget"),
            q(D, "sync-collection"),
            q(C, "free-busy-query"),
        ):
            etree.SubElement(
                etree.SubElement(etree.SubElement(reports, q(D, "supported-report")), q(D, "report")), report
            )
        invite = etree.Element(q(CS, "invite"))
        user = etree.SubElement(invite, q(CS, "user"))
        etree.SubElement(user, q(D, "href")).text = "mailto:colleague@example.org"
        return {
            q(D, "resourcetype"): [q(D, "collection"), q(C, "calendar")],
            q(D, "displayname"): calendar.displayname,
            q(CS, "getctag"): f"ctag-{calendar.token}",
            q(D, "sync-token"): f"http://sabre.io/ns/sync/{calendar.token}",
            q(ICAL, "calendar-color"): "#3366CCFF",
            q(C, "calendar-description"): f"Calendar of {calendar.displayname}",
            q(D, "owner"): ("href", PRINCIPAL),
            q(D, "current-user-principal"): ("href", PRINCIPAL),
            q(C, "schedule-default-calendar-URL"): ("href", HOME + "personal/"),
            # Nextcloud's own properties: the sharer's principal and name
            q(OC, "owner-principal"): "principals/users/owner",
            q(NC, "owner-displayname"): "Owner Person",
            "supported": comps,
            "reports": reports,
            "privileges": privileges,
            "invite": invite,
        }

    @staticmethod
    def fill(prop: etree._Element, tag: str, value) -> bool:
        if isinstance(value, list):
            child = etree.SubElement(prop, tag)
            for item in value:
                etree.SubElement(child, item)
        elif isinstance(value, tuple):
            etree.SubElement(etree.SubElement(prop, tag), q(D, "href")).text = value[1]
        elif isinstance(value, etree._Element):
            prop.append(value)
        else:
            etree.SubElement(prop, tag).text = value
        return True

    def response(self, href: str, props: dict, wanted: list[str] | None) -> etree._Element:
        elements = {}
        for key, value in props.items():
            tag = value.tag if isinstance(value, etree._Element) else key
            elements[tag] = value
        response = etree.Element(q(D, "response"))
        etree.SubElement(response, q(D, "href")).text = self.href(href)
        ok = etree.SubElement(response, q(D, "propstat"))
        found = etree.SubElement(ok, q(D, "prop"))
        missing = []
        for tag in wanted if wanted is not None else list(elements):
            if tag in elements:
                self.fill(found, tag, elements[tag])
            else:
                missing.append(tag)
        etree.SubElement(ok, q(D, "status")).text = "HTTP/1.1 200 OK"
        if missing:
            stat = etree.SubElement(response, q(D, "propstat"))
            prop = etree.SubElement(stat, q(D, "prop"))
            for tag in missing:
                etree.SubElement(prop, tag)
            etree.SubElement(stat, q(D, "status")).text = "HTTP/1.1 404 Not Found"
        return response

    def event_props(self, calendar: FakeCalendar, name: str, with_data: bool) -> dict:
        props = {
            q(D, "getetag"): calendar.etag(name),
            q(D, "getcontenttype"): "text/calendar; charset=utf-8; component=vevent",
            q(D, "resourcetype"): [],
            q(D, "owner"): ("href", PRINCIPAL),
            q(NC, "owner-displayname"): "Owner Person",
        }
        if with_data:
            data = calendar.events[name]
            props[q(C, "calendar-data")] = etree.CDATA(data) if self.cdata else data
        return props

    @staticmethod
    def multistatus(responses: list[etree._Element], token: str | None = None) -> Response:
        root = etree.Element(q(D, "multistatus"), nsmap=NSMAP)
        root.extend(responses)
        if token:
            etree.SubElement(root, q(D, "sync-token")).text = token
        return Response(etree.tostring(root, xml_declaration=True, encoding="utf-8"), 207, mimetype="application/xml")

    @staticmethod
    def wanted(root: etree._Element | None) -> list[str] | None:
        prop = root.find(q(D, "prop")) if root is not None else None
        return [child.tag for child in prop] if prop is not None else None

    # --- the server -----------------------------------------------------------------------------------------------

    def build(self) -> Flask:
        app = Flask("fake-upstream")
        app.url_map.merge_slashes = False
        methods = ["GET", "HEAD", "PROPFIND", "REPORT", "OPTIONS", "PUT", "DELETE", "PROPPATCH", "MKCOL", "POST"]

        @app.route("/", defaults={"path": ""}, methods=methods)
        @app.route("/<path:path>", methods=methods)
        def dav(path):
            path = request.path
            self.requests.append((request.method, path))
            self.raw_targets.append(request.environ.get("RAW_URI") or request.environ.get("REQUEST_URI") or "")
            self.last_depth = request.headers.get("Depth")
            self.last_body = request.get_data()
            if self.delay:
                time.sleep(self.delay)
            if self.down:
                return Response("down", 503)
            auth = request.authorization
            if auth is None or (auth.username, auth.password) != (USER, PASSWORD):
                return Response("auth", 401, {"WWW-Authenticate": 'Basic realm="fake"'})
            if path == "/.well-known/caldav":
                return Response("", 301, {"Location": self.well_known_location})
            if request.method not in ("GET", "HEAD", "PROPFIND", "REPORT"):
                return Response("", 204)
            body = request.get_data()
            root = etree.fromstring(body) if body.strip() else None
            wanted = self.wanted(root)
            if path == "/remote.php/dav/":
                props = {
                    q(D, "current-user-principal"): ("href", self.principal_href),
                    q(D, "resourcetype"): [q(D, "collection")],
                }
                return self.multistatus([self.response(path, props, wanted)])
            if path == PRINCIPAL:
                props = {
                    q(C, "calendar-home-set"): ("href", self.home_prefix + HOME),
                    q(D, "current-user-principal"): ("href", PRINCIPAL),
                    q(D, "displayname"): "Owner",
                }
                return self.multistatus([self.response(path, props, wanted)])
            if path == HOME and request.method == "PROPFIND":
                responses = [self.response(HOME, {q(D, "resourcetype"): [q(D, "collection")]}, wanted)]
                if request.headers.get("Depth") == "1":
                    for name in self.calendars:
                        responses.append(self.response(f"{HOME}{name}/", self.calendar_props(name), wanted))
                    inbox = {q(D, "resourcetype"): [q(D, "collection"), q(C, "schedule-inbox")]}
                    responses.append(self.response(HOME + "inbox/", inbox, wanted))
                    if self.extra_home_response is not None:
                        responses.append(etree.fromstring(self.extra_home_response))
                return self.multistatus(responses)
            name, _, event = path[len(HOME) :].partition("/") if path.startswith(HOME) else ("", "", "")
            calendar = self.calendars.get(name)
            if calendar is None:
                return Response("", 404)
            event = unquote(event)
            if event:
                if request.method == "PROPFIND" and event in calendar.events:
                    base = f"{HOME}{name}/"
                    props = self.event_props(calendar, event, False)
                    return self.multistatus([self.response(base + quote(event), props, wanted)])
                if request.method not in ("GET", "HEAD") or event not in calendar.events:
                    return Response("", 404 if event not in calendar.events else 405)
                etag = calendar.etag(event)
                if request.headers.get("If-None-Match") == etag:
                    return Response("", 304, {"ETag": etag})
                data = calendar.events[event] if request.method == "GET" else ""
                return Response(data, 200, {"ETag": etag}, content_type=self.event_content_type)
            base = f"{HOME}{name}/"
            if request.method == "PROPFIND":
                responses = [self.response(base, self.calendar_props(name), wanted)]
                if request.headers.get("Depth") == "1":
                    for item in calendar.events:
                        responses.append(
                            self.response(base + quote(item), self.event_props(calendar, item, False), wanted)
                        )
                    if self.extra_response is not None:
                        responses.append(etree.fromstring(self.extra_response))
                return self.multistatus(responses)
            if request.method == "REPORT":
                return self.report(root, calendar, base, wanted)
            return Response("", 405)

        return app

    def report(self, root, calendar: FakeCalendar, base: str, wanted) -> Response:
        data = wanted is not None and q(C, "calendar-data") in wanted
        if root.tag == q(C, "calendar-query"):
            responses = [
                self.response(base + quote(item), self.event_props(calendar, item, data), wanted)
                for item in calendar.events
            ]
            if self.extra_response is not None:
                responses.append(etree.fromstring(self.extra_response))
            return self.multistatus(responses)
        if root.tag == q(C, "calendar-multiget"):
            responses = []
            for node in root.findall(q(D, "href")):
                path = urlsplit(node.text).path
                item = unquote(path[len(base) :]) if path.startswith(base) else None
                if item in calendar.events:
                    responses.append(self.response(base + quote(item), self.event_props(calendar, item, data), wanted))
                else:
                    missing = etree.Element(q(D, "response"))
                    etree.SubElement(missing, q(D, "href")).text = node.text
                    etree.SubElement(missing, q(D, "status")).text = "HTTP/1.1 404 Not Found"
                    responses.append(missing)
            return self.multistatus(responses)
        if root.tag == q(D, "sync-collection"):
            token = (root.findtext(q(D, "sync-token")) or "").strip()
            current = f"http://sabre.io/ns/sync/{calendar.token}"
            if token and not token.startswith("http://sabre.io/ns/sync/"):
                error = etree.Element(q(D, "error"), nsmap=NSMAP)
                etree.SubElement(error, q(D, "valid-sync-token"))
                etree.SubElement(error, q(D, "message")).text = "secret upstream detail at " + base
                return Response(etree.tostring(error), 403, mimetype="application/xml")
            since = int(token.rsplit("/", 1)[1]) if token else 0
            responses = []
            if since < calendar.token:
                responses = [
                    self.response(base + quote(item), self.event_props(calendar, item, data), wanted)
                    for item in calendar.events
                ]
                for item, when in calendar.deleted.items():
                    if when > since:
                        gone = etree.Element(q(D, "response"))
                        etree.SubElement(gone, q(D, "href")).text = self.href(base + quote(item))
                        etree.SubElement(gone, q(D, "status")).text = "HTTP/1.1 404 Not Found"
                        responses.append(gone)
            return self.multistatus(responses, current)
        error = etree.Element(q(D, "error"), nsmap=NSMAP)
        etree.SubElement(error, q(D, "supported-report"))
        return Response(etree.tostring(error), 403, mimetype="application/xml")
