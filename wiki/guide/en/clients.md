---
title: Connecting your apps
description: Add the proxy's account to Apple Calendar, DAVx5, Thunderbird or Home Assistant.
order: 3
---

## What every app needs {#what-apps-need}

- **Server**: your reverse proxy's address, such as `https://calendar.example.org`, with the proxy at its root. If an
  app does not find the account from it, give it `https://calendar.example.org/dav/`.
- **User name**: the `MOONIE_CALDAV_USER` of your `.env`.
- **Password**: the content of `secrets/client_password`.

Every app sees the same calendars, as read-only. To change an event, use the server that holds the calendar.

Apple Calendar was tried for real; the steps for the other apps follow their own documented settings. See
[Tested setups](tested-setups.md).

## Apple Calendar {#apple}

On macOS, in Calendar's settings, Accounts, add an account of type Other CalDAV account, with Manual setup: the
user name, the password and the server address. The bare host name, such as `calendar.example.org`, is enough:
Calendar finds the account from it. On iOS, in Settings, Calendar, Accounts, add an Other account, then a CalDAV
account, with the same three values.

## DAVx5 {#davx5}

Add an account with the login by URL and user name, with the server address, the user name and the password. Then
tick the calendars to synchronise.

## Thunderbird {#thunderbird}

Add a new network calendar, choose CalDAV, and give the user name and the server address. Thunderbird asks for the
password, then lists the calendars to subscribe to.

## Home Assistant {#home-assistant}

Add the CalDAV integration with the server address (ending in `/dav/`), the user name and the password. Keep
certificate checks on when your reverse proxy has a valid certificate. Every kept calendar becomes a calendar
entity.

## Remove the account {#remove}

Removing the account from an app removes its copy of the calendars only: the proxy is read-only, so nothing changes
on the servers.
