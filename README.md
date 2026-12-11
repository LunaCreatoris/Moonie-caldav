# Moonie CalDAV

[![ci](https://github.com/LunaCreatoris/Moonie-caldav/actions/workflows/ci.yml/badge.svg)](https://github.com/LunaCreatoris/Moonie-caldav/actions/workflows/ci.yml)

Moonie CalDAV shows a chosen few calendars from one or more CalDAV servers as a single, read-only CalDAV account.
Point your calendar apps at it, and they see only the calendars you picked, from every server, side by side, and
cannot change them.

It is a live proxy: nothing is stored. Each request from a client goes to the server that holds the calendar, and
the answer comes back with its addresses rewritten. One Python file (`app.py`): Flask and waitress serve the
clients, `requests` talks to the servers, `lxml` reads and writes the XML.

**Requirements**: a host with Docker and Docker Compose, a reverse proxy that terminates TLS in front of it, and an
account on each CalDAV server (an app password where the server offers them).

**Guide**: a step-by-step user guide, from the first start (with Docker Compose, Portainer or just) to
troubleshooting and the setups actually tried, is in [English](wiki/guide/en/index.md) and in
[French](wiki/guide/fr/index.md). This README is the technical reference.

## Install

The image is published for linux/amd64 and linux/arm64 on GitHub's registry, `ghcr.io/lunacreatoris/moonie-caldav`:

```sh
git clone https://github.com/LunaCreatoris/Moonie-caldav.git && cd Moonie-caldav
docker pull ghcr.io/lunacreatoris/moonie-caldav:1.1.0
cp .env.example .env && cp config.example.yaml config.yaml   # set the user, list your sources
# write secrets/client_password and each source's password file, readable by uid 10001 (see .env.example)
docker compose up -d   # the published image; `docker compose up -d --build` builds this checkout instead
```

Every step, Portainer and the reverse proxy included, is in [Deploying](#deploying) and in the guide.

## What it does

- **Discovers** each source the standard way (RFC 6764, RFC 4791): `/.well-known/caldav` when the URL is a bare host,
  then `current-user-principal`, `calendar-home-set` and the calendars of the home. The list is kept
  `cache_seconds` (300 by default), then read again by one request while the others are served the last list; a
  whole discovery fits in `timeout_seconds`. A source that cannot be read keeps its last list; one that has never
  been read makes the calendar list and its calendars answer `503` with `Retry-After`, so that clients retry rather
  than delete its calendars. The sources are listed concurrently.
- **Selects** the calendars `config.yaml` names, by the last segment of their address only: a display name can be
  renamed on the server or shared by several calendars. A selector that matches nothing, or several calendars (it
  then keeps none), is logged by its position, never by its text.
- **Serves one account**: principal `/dav/principal/`, calendar home `/dav/calendars/`, each kept calendar at
  `/dav/calendars/<source>--<slug>/` (the slug comes from the calendar's address, made safe; when two kept calendars
  share a slug, each gets a short hash of its address too, so an id never depends on the others), its events under
  it. `/.well-known/caldav` redirects to `/dav/`.
- **Forwards** PROPFIND on a calendar or an event, the `calendar-query`, `calendar-multiget` and `sync-collection` REPORTs, and
  GET or HEAD on an event to the calendar's server, live. Every href is rewritten both ways: a multiget's hrefs are
  checked to belong to that calendar before they leave, and an answer's hrefs that point anywhere else are left
  out. Sync tokens, ETags and ctags pass through untouched.
- **Read-only everywhere**: `current-user-privilege-set` is always `read` and `read-current-user-privilege-set`, so
  clients show the calendars as not editable. Every write method (PUT, DELETE, POST, PATCH, MKCOL, MKCALENDAR,
  PROPPATCH, MOVE, COPY, LOCK, UNLOCK, ACL and the other WebDAV ones) is refused and never reaches a server: 403,
  or for a PROPPATCH on a calendar a 207 refusing each property.
- **One client account**: HTTP Basic, the SHA-256 digests of the user and password compared in constant time;
  anything else gets 401. `/.well-known/caldav` and
  `/health` need no account and never reach a server.
- **Limits failed sign-ins** per client address: after `login_failures` (5) failures within `login_window_seconds`
  (300), the address gets `429` with `Retry-After` for that long, without its password being checked; each new
  lockout doubles, up to an hour. Other addresses are not affected. See [Security](#security).

Logs carry the method, the kind of path (`home`, `calendar`, `event`…) and the status only: never a URL, a
calendar's name, a user name or a password. A 401 also logs the peer's address and the first `X-Forwarded-For`
entry, marked as such since a client can forge it, so that the reverse proxy can rate-limit or ban, and a lockout
logs the address it locks; a forwarded
request whose answer held hrefs outside its calendar logs how many were left out.

## Protocol details

| Request | Answer |
|---|---|
| `OPTIONS` | `DAV: 1, 3, calendar-access`, `Allow: OPTIONS, GET, HEAD, PROPFIND, REPORT` |
| `PROPFIND` on `/`, `/dav/`, `/dav/principal/`, `/dav/calendars/` | Answered by the proxy; Depth 1 on the home lists the kept calendars with their live properties |
| `PROPFIND` on a calendar | Forwarded to its server, hrefs rewritten, privileges made read-only |
| `PROPFIND` on an event | Forwarded with Depth `0`, answered for that event only |
| `REPORT` on a calendar | `calendar-query`, `calendar-multiget`, `sync-collection` forwarded; any other report 403 `DAV:supported-report` |
| `GET`, `HEAD` on an event | Forwarded with `If-None-Match` and `If-Modified-Since`; `ETag` and `Last-Modified` passed back, `Content-Type` always `text/calendar; charset=utf-8`; a 403 or 404 passed on, anything else but 200 or 304 gives 502 |
| `PROPPATCH` on a calendar | 207, each property refused with `403` (RFC 4918, 9.2), never forwarded: Apple Calendar sends its colour and order |
| Any other write method, or `PROPPATCH` elsewhere | 403 |
| Any other path | 404, without reaching a server |
| An unknown method | 405, `Allow` listing the read methods only |

- **Depth**: `0` or `1`. `infinity`, or no Depth header, is served as `1`, as SabreDAV does. `sync-collection` is
  always sent with Depth `0`.
- **Properties**: on calendars and events, only `resourcetype`, `displayname`, `getctag`, `sync-token`, `getetag`,
  `getcontenttype`, `getlastmodified`, `getcontentlength`, `calendar-data`, `supported-calendar-component-set`,
  `calendar-color`, `calendar-order`, `calendar-description`, `calendar-timezone`, `supported-report-set` (cut to the
  three forwarded reports) and `schedule-calendar-transp` come from the server. `current-user-privilege-set`, `owner`
  and `current-user-principal` are the proxy's own. Any other property (sharing details, the sharer's name, ACLs) is
  left out, and reported in a `404` propstat when asked for. The principal has an empty
  `calendar-user-address-set` and an empty `supported-report-set`.
- **Errors from a server**: a 400, 403, 404, 409, 412, 415 or 507 is passed on with only the names of its
  `DAV:error` preconditions in the DAV and CalDAV namespaces (so that a client restarts a sync after an expired
  token), never its text or a server's own elements. A timeout, a
  refused account, a redirect or anything else gives 502, with no detail.

## Security

- Only the calendars a selector keeps are ever forwarded; their ids are the only paths that reach a server.
- An event's name is checked before it is joined to the calendar's address: one path segment, no `/`, `\`, `%`,
  `.` or `..`, no control character, 255 characters at most. Paths are checked after percent-decoding, so encoded
  tricks fail the same way.
- XML is parsed with no DTD, no entity expansion and no network access; a body that declares a DOCTYPE or an entity
  is refused with 400. A server's answer goes through the same parser and checks, but not the byte scan, so an event
  that quotes `<!DOCTYPE html` in its text still syncs.
- Request bodies are capped (`MOONIE_HTTP_MAX_BODY_BYTES`, by waitress itself, in memory), answers from a server too
  (`max_upstream_bytes`). Every call to a server is bounded as a whole by `timeout_seconds`.
- A source's credentials only ever go to the host of its `url`, or to a host its `allowed_hosts` lists (a host name, or
  `*.` and a domain for its subdomains): a redirect, a principal, a calendar home or a calendar anywhere else is refused before any
  request, and logged by the source's name. iCloud, for one, keeps the calendar home on another host
  (`allowed_hosts: ["*.icloud.com"]`); `just calendars` names a refused host. Never from https down to http. An
  address that two URL parsers could read differently (a backslash, whitespace, a control character, user info, a
  non-ASCII host) is refused too. Proxy variables and `.netrc` are ignored.
- Failed sign-ins are limited per client address, built in. A request with credentials that fails counts; a request
  without any (clients send one first, to learn the realm) does not. A success clears the failures of its address,
  but not its past lockouts, so a client sharing an attacker's address does not reset the attacker's count. After
  `login_failures` failures (5 by default, 0 turns the limit off) within `login_window_seconds` (300), the address
  gets `429` with `Retry-After` for `login_window_seconds`, then twice as long at each new lockout, up to an hour (or
  the window, if longer), without its password being checked. A request is counted before its password is checked
  (a success takes it back), so parallel requests cannot slip extra guesses past the limit. An address is forgotten
  an hour after its last lockout. An IPv6 client counts as its `/64`.
- The table holds 10,000 addresses at most: a full one drops expired entries, then the address least recently failed
  that was never locked out, so a flood of addresses cannot grow it. An address with a lockout is never dropped
  early; while the table holds only those, every address it cannot hold shares one limit, and is locked out with it.
- The client address is the peer's, unless the peer is listed in `trusted_proxies` (empty by default): then
  `X-Forwarded-For` is read from the right, past every trusted hop, so an entry the client wrote itself is never
  believed. **Behind a reverse proxy, list it in `trusted_proxies`**, or every client shares the proxy's address.
  While `trusted_proxies` is empty, a peer that sends `X-Forwarded-For` is taken for a reverse proxy not listed yet:
  its failures are counted and logged (`sign-in limit reached for <address>, not enforced`), but it is never locked
  out, so one guesser cannot lock every app out; the log warns once. On a port reached without a reverse proxy, a
  client could send that header itself to dodge the lockouts: set `trusted_proxies` there too (`["127.0.0.1"]` will
  do). Clients that share one address (a carrier-grade NAT, one IPv6 `/64`) still share one limit.
- What a reverse proxy still adds: a rate limit on every request, not only on failed sign-ins, and bans that last
  beyond a restart, since the proxy's table lives in memory. The log names the peer of each failed sign-in at
  WARNING (a request without credentials at DEBUG), and each lockout as `sign-in locked for <address>`, for a
  fail2ban-style ban.
- The image runs as uid 10001, with a read-only file system, a 16 MiB tmpfs on `/tmp` and no capabilities.

## Settings

The calendars live in `config.yaml` (see [config.example.yaml](config.example.yaml)): `cache_seconds` (0 to 86400,
300 by default), `timeout_seconds` (1 to 300, 20 by default), `max_upstream_bytes` (1 MiB to 1 GiB, 4 MiB by
default), `login_failures` (0 to 1000, 5 by default), `login_window_seconds` (1 to 86400, 300 by default),
`trusted_proxies` (IP addresses or networks, none by default), and `sources`, each with `name`, `url`, `username`, `password_file`, `verify_tls` (true by default),
`allowed_hosts` (optional) and `calendars`. A calendar is the last segment of its address, or a mapping
`{match: ..., name: ...}` that also renames it for clients. The file is read once, at start: a change takes effect
when the container is recreated (`docker compose up -d --force-recreate`; a plain restart may keep seeing the old
file, which is bind-mounted on its own).

A calendar entry, and a `match` or `name`, must be YAML text. A segment YAML reads as something else, such as `2024`,
`007`, `1.5`, `12:30`, `yes`, `off`, `null` or `2024-01-31`, is refused when the configuration loads,
with an error naming the entry (`sources[0].calendars[1]: a calendar is a text, ...`): quote it (`- "2024"`).

A source `url` names a plain host: letters, digits, `-` and `_` (Docker service names such as `caldav_server` work),
no trailing dot, or an IPv4 or bracketed IPv6 address without a zone, with an optional port 1 to 65535 without a
leading zero. An `allowed_hosts` entry is stricter: a lowercase host name of the same characters, or `*.` and such a
domain (which covers its subdomains, not the domain itself), with no port; an IPv4 address passes as written, an IPv6
address or an entry with a capital letter does not. Anything else is refused when the configuration loads.

| Variable | Default | Meaning |
|---|---|---|
| `MOONIE_CALDAV_USER` | required | The account name clients sign in with |
| `MOONIE_CALDAV_PASSWORD_FILE` | `/run/secrets/client_password` | File holding the clients' password, 16 characters or more |
| `MOONIE_CALDAV_CONFIG` | `/config/config.yaml` | The configuration file inside the container |
| `MOONIE_HTTP_PORT` | `8080` | The port the app listens on (`compose.yml` keeps 8080) |
| `MOONIE_HTTP_MAX_BODY_BYTES` | `1048576` | Largest request body |

`compose.yml` passes the user and the body cap from `.env`, and sets the two file paths itself. Four more variables
shape the stack itself, not the app: `MOONIE_CALDAV_IMAGE` (the app image, the published one of this version by default), `MOONIE_CALDAV_CONFIG_FILE`
(`./config.yaml` by default), `MOONIE_CALDAV_SECRETS_DIR` (`./secrets` by default, mounted as `/run/secrets`) and
`MOONIE_CALDAV_PUBLISH` (where the port is published, `127.0.0.1:8080` by default).

## Deploying

Each release publishes the app's image on GitHub's registry, and `compose.yml` names the one of its version
(`MOONIE_CALDAV_IMAGE` names another). `docker compose up -d` pulls it when it is missing, and builds it from the
repository when it cannot be pulled (`build: .`, `pull_policy: missing`); `docker compose build` or
`docker compose up -d --build` builds it from your checkout. There are two ways, both running the same `compose.yml`.

**Docker Compose or Portainer, without just.** Clone or download the repository, then:

```sh
cp .env.example .env               # then set MOONIE_CALDAV_USER
cp config.example.yaml config.yaml # then list your sources
# write secrets/client_password and each source's password file, readable by uid 10001 (see .env.example)
docker compose run --rm --no-deps moonie python app.py calendars   # every calendar of every source; * = kept
docker compose up -d                                               # pulls (or builds) the image, starts the proxy
```

After a change to `config.yaml` or a password file, `docker compose up -d --force-recreate`.

In Portainer CE, deploy a **Repository** (Git) stack with `compose.yml` as its Compose path, the settings as the
stack's environment variables, and absolute host paths in `MOONIE_CALDAV_CONFIG_FILE` and
`MOONIE_CALDAV_SECRETS_DIR`: a CE Git stack resolves no relative bind mount, and a Web editor stack has no checkout
to build from. The calendars are listed from the container's console (`python app.py calendars`), and a change is
applied by recreating the container. The steps are in the guide's [Deploy with Portainer](wiki/guide/en/portainer.md)
page.

**With just.** The same files, then `just calendars`, `just run` (and `just logs`, `just stop`).

Serve it at the root of its own host name (`/.well-known/caldav` and `/dav/` live at the root), behind a reverse
proxy that terminates TLS and passes the `Host` and `Authorization` headers through unchanged (multiget hrefs are
checked against `Host`). The guide has a Traefik example. Clients connect to the reverse proxy's address. Most find
the account from the bare address; otherwise give them `https://<your-host>/dav/`.

## Development

| Recipe | What it does |
|---|---|
| `just ci` | The merge gate, also run by GitHub Actions on every push to `main` and every pull request: lint, the workflows, then every test |
| `just lint-workflows` | Lints the GitHub Actions workflows (actionlint) and their scripts (ShellCheck) |
| `just test` | The tests only |
| `just lint` / `just format` | Ruff checks, or fixes |
| `just privacy-check` | Scans the repository for the words listed in `PRIVATE_WORDS_FILE` |
| `just build` | Builds the image |
| `just calendars` | Lists every calendar of every source |
| `just run` / `just logs` / `just stop` | Runs, follows and stops the stack |
| `just lock` | Re-pins `requirements*.txt`, in the pinned Python image |

A `vX.Y.Z` tag on `main`, equal to `VERSION` in `app.py`, publishes the image for linux/amd64 and linux/arm64 as
`ghcr.io/lunacreatoris/moonie-caldav:X.Y.Z` and `:latest`, never over a published version, then opens the GitHub
release (`.github/workflows/release.yml`, after the same `just ci`).

The tests run the proxy against a fake SabreDAV-shaped server, and drive it end to end with the `caldav` client
library, the one Home Assistant's CalDAV integration uses.

## Licence

Copyright (C) 2026 LunaCreatoris.

Moonie CalDAV is free software under the GNU Affero General Public License, version 3 or any later version
(SPDX: `AGPL-3.0-or-later`). The full text is in [LICENSE](LICENSE). If you run a modified version as a network
service, the licence asks you to offer its source to the people who use it.
