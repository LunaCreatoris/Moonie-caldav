---
title: Tested setups
description: The apps and servers actually tried with Moonie CalDAV, and those not tried yet.
order: 5
---

## What this page holds {#about}

The rest of the guide describes the proxy in generic terms: any CalDAV server as a source, any CalDAV app as a
client. This page says which of them were actually tried with Moonie CalDAV, and how. Addresses and names are
examples.

| App | How it was tried |
|---|---|
| Apple Calendar on macOS | For real, against a hosted CalDAV provider |
| Apple Calendar on iOS | For real, against a hosted CalDAV provider |
| Home Assistant | Its CalDAV library only, in the automated tests |
| DAVx5, Thunderbird | Not tried yet |

## A hosted CalDAV provider {#hosted-provider}

The source was an account at a hosted CalDAV provider, described as in
[Write the settings](getting-started.md#settings):

- `url` is the provider's bare host, such as `https://caldav.example.org/`: the proxy finds the account from it
  through `/.well-known/caldav`.
- The password is an app password created in the provider's account settings, never the account's main password.
- When the provider keeps the calendars on another host than the one you sign in to, its calendars never show
  and the log shows `a request off the source's origin was refused`. List the calendars (see
  [Choose the calendars](getting-started.md#choose)): the output names the refused host. Add it, or `*.` and its
  domain, to the source's `allowed_hosts` if it belongs to the provider.

## Apple Calendar {#apple}

Apple Calendar was tried on macOS and on iOS, with the proxy behind a reverse proxy, at the root of its own host
name (see [Behind a reverse proxy](getting-started.md#reverse-proxy)).

### Add the account on macOS {#apple-macos}

1. In Calendar's settings, Accounts, add an account of type Other CalDAV account.
2. Choose Manual setup, and give the user name (`MOONIE_CALDAV_USER`), the client password and the server: the
   bare host name, such as `calendar.example.org`, is enough.
3. The account shows the kept calendars, from every source, under one heading.

### Add the account on iOS {#apple-ios}

1. In Settings, Calendar, Accounts, add an Other account, then a CalDAV account.
2. Give the server (the bare host name), the user name and the client password.
3. In the Calendar app, the kept calendars appear under the account.

### What Calendar shows {#apple-what-it-shows}

- **The names**: each calendar shows the `name` given in `config.yaml`, otherwise its display name on the server.
- **Read-only**: Calendar shows the calendars as not editable, and the proxy refuses any change it tries.
- **Colour and order**: Calendar sends a calendar's colour or order to the server when you change it. The proxy
  refuses each of these properties and never forwards them: the server's calendar does not change.
- **Changes on the server**: an event changed on the server shows at Calendar's next refresh. A calendar added
  to the server shows after `cache_seconds` if a selector names it.

## Home Assistant {#home-assistant}

Home Assistant itself was not tried against the proxy. Its CalDAV integration is built on the `caldav` Python
library, and the automated tests drive the proxy end to end with that library: they sign in, find the calendars,
read their events, follow a sync token, and check that a write and a wrong password are refused. The steps to add
the integration are in [Connecting your apps](clients.md#home-assistant).

## Not tried yet {#not-tried}

DAVx5 and Thunderbird have not been tried with the proxy. They speak the same standard requests Apple Calendar
does, which the tests cover, so they are expected to work; their steps in [Connecting your apps](clients.md) follow
their own documented settings. If you try one, the [Troubleshooting](troubleshooting.md) page tells what to check
when a calendar does not show up.
