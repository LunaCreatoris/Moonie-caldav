---
title: Moonie CalDAV
description: Moonie CalDAV shows a chosen few calendars from several CalDAV servers as one read-only account.
status: Version 1.0.0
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
Assistant's CalDAV integration, among others.

## How it fits together {#how-it-fits}

The proxy runs in Docker behind your reverse proxy, which handles HTTPS. Your apps sign in to it with one account
of its own; it signs in to each server with the account you gave it in its configuration. The passwords stay in
files on the host, never in the configuration or the logs.

## Pages {#pages}

- [Getting started](getting-started.md): install it, choose the calendars, start it.
- [Connecting your apps](clients.md): the steps for each kind of calendar app.
- [Troubleshooting](troubleshooting.md): what to check when a calendar does not show up.
