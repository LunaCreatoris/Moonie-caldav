---
title: Moonie CalDAV
description: Moonie CalDAV shows a chosen few calendars from several CalDAV servers as one read-only account.
status: Version 1.1.0
github: https://github.com/LunaCreatoris/Moonie-caldav
order: 7
---

## What Moonie CalDAV does {#what-caldav-does}

Some calendar accounts show far more than you need: a work account where every colleague's calendar appears, a
family server with a dozen shared calendars. Moonie CalDAV sits between those servers and your apps, and shows your
apps a single account holding only the calendars you chose, from every server, side by side.

- **Several servers, one account**: each server is a source; the calendars you keep from all of them appear
  together.
- **Only what you chose**: the other calendars do not exist for your apps. They are never listed and cannot be
  reached through the proxy.
- **Read-only**: your apps show the calendars as not editable, and any change they try is refused. You still edit
  a calendar on its own server.
- **Live**: nothing is copied or stored. Each time an app looks, the proxy asks the server that holds the calendar.

It works with any CalDAV client: Apple Calendar on macOS and iOS, DAVx5 on Android, Thunderbird, and Home
Assistant's CalDAV integration, among others. [Tested setups](tested-setups.md) says which ones were actually tried.

## How it fits together {#how-it-fits}

The proxy runs in Docker behind your reverse proxy, which handles HTTPS. Your apps sign in to it with one account
of its own; it signs in to each server with the account you gave it in its configuration. The passwords stay in
files on the host, never in the configuration or the logs.

## The guide's pages {#pages}

- [Getting started](getting-started.md): the two ways to deploy, the configuration, the passwords, choosing the
  calendars, the start, updates and the reverse proxy.
- [Deploy with Portainer](portainer.md): the same proxy as a Portainer stack deployed from the Git repository.
- [Connecting your apps](clients.md): the steps for each kind of calendar app.
- [Troubleshooting](troubleshooting.md): what to check when a calendar does not show up.
- [Tested setups](tested-setups.md): the apps and servers actually tried, and those not tried yet.
- [Version history](changelog.md): what each version brings, and what to do when you upgrade.

## The technical reference {#reference}

Every setting, the protocol details and the security measures are described in the
[repository's README](https://github.com/LunaCreatoris/Moonie-caldav/blob/main/README.md). What is planned next is in
the [roadmap](https://github.com/LunaCreatoris/Moonie-caldav/blob/main/ROADMAP.md).
