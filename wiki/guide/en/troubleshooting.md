---
title: Troubleshooting
description: What to check when the proxy does not start, an app cannot sign in or a calendar is missing.
order: 4
---

## Read the log {#log}

```sh
docker compose logs -f moonie
```

With just: `just logs`. In Portainer, the log is on the container's page, in **Containers**. The log gives the
method, the kind of path and the status of every request, and a line for each source when its calendars are read:
never a URL, a calendar's name or a password. A refused sign-in also logs the address it came from.

## The proxy does not start {#does-not-start}

An `ERROR configuration:` line says what is wrong: a missing or unreadable password file (check that uid 10001
owns it), a source name with capitals or spaces, a URL that is not http(s), an `allowed_hosts` entry with a capital
letter, a port or an IPv6 address, a calendar segment YAML read as a number, a date or a yes/no (quote it, see
[Choose the calendars](getting-started.md#choose)), an empty `MOONIE_CALDAV_USER`, or a client password shorter than
16 characters. If Docker made a folder named `config.yaml`, the file did not exist when the stack started: remove
the folder and create the file. In Portainer, check that `MOONIE_CALDAV_CONFIG_FILE` and `MOONIE_CALDAV_SECRETS_DIR`
are absolute paths on the host (see [Deploy with Portainer](portainer.md#what-works)).

## An app cannot sign in {#cannot-sign-in}

The proxy answers 401 to a wrong user name or password. Check the app's values against `.env` (in Portainer,
the stack's environment variables) and `secrets/client_password`. A reverse proxy must pass the `Authorization` and
`Host` headers through (see [Behind a reverse proxy](getting-started.md#reverse-proxy)).

After 5 failures within 5 minutes, the proxy answers `429 Too Many Requests` to that address, even with the right
password, for the time its `Retry-After` header gives (5 minutes, longer after repeated lockouts). The log says
`sign-in locked for <address>`. Fix the app's password, then wait, or recreate the container, which forgets every
lockout. If every app is locked out at once behind a reverse proxy, the reverse proxy's address is not the one
listed in `trusted_proxies` (see [Behind a reverse proxy](getting-started.md#reverse-proxy)). While
`trusted_proxies` is empty, a reverse proxy is never locked out: the log says
`sign-in limit reached for <address>, not enforced` instead.

## A calendar is missing {#calendar-missing}

- `source <name>: calendar selector 2 matches no calendar` means the second entry of that source's `calendars`
  matches no segment. List the calendars (see [Choose the calendars](getting-started.md#choose)) and copy the
  segment, the first value of the line.
- `source <name>: calendar selector 2 matches 2 calendars, none kept` means two calendars of that server end in the
  same segment: the proxy cannot tell which one you meant, so it keeps neither.
- `source <name>: discovery failed` means the server could not be read: a wrong address, user name or password, or
  a server that does not answer. Listing the calendars shows the same error.
- A calendar added to or removed from the server is seen after `cache_seconds` (5 minutes by default): a
  selector that matched nothing then keeps it. A display name changed on the server shows at the next sync, and
  the calendar stays kept, since its segment does not change.
- A change to `calendars` in `config.yaml` needs the proxy recreated: `docker compose up -d --force-recreate`, or
  **Recreate** in Portainer (see [Apply a change](getting-started.md#apply-a-change)).

## The calendar list answers 503 {#not-yet}

Right after a start, a server that has never answered yet makes the calendar list answer 503, with a hint to retry
in 30 seconds: apps keep their calendars and try again. If it lasts, the log's `discovery failed` or `a request off
the source's origin was refused` line names the source. The second one means the server sent the proxy to another
host: list the calendars to see which, and add it to the source's `allowed_hosts` if it is the provider's own.

## A calendar shows an error {#upstream-error}

The proxy answers 502 when the server that holds the calendar does not answer in time (`timeout_seconds`), refuses
the proxy's account, or answers something that is not CalDAV. Apps usually retry on their own. While a server is
down, the calendar list keeps showing its calendars from the last time it answered.

## More help {#more-help}

Every setting, the protocol details and the answers the proxy gives are in the
[repository's README](https://github.com/LunaCreatoris/Moonie-caldav/blob/main/README.md).
