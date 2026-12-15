---
title: Version history
description: What each version of Moonie CalDAV brings, and what to do when you upgrade.
order: 6
---

Every published version, newest first. Before you upgrade, read the "Breaking" part of each version you go past: it
says exactly what to do. The upgrade itself is described in [Getting started](getting-started.md#update).

## 1.1.0 - 2026-12-11 {#v1-1-0}

### Breaking {#v1-1-0-breaking}

- **Behind a reverse proxy, list its address in `trusted_proxies`** in `config.yaml` when you upgrade. Until you do,
  every app shares the reverse proxy's address: the proxy counts the failures but locks nobody out, and the sign-in
  limit does not protect you. See [Behind a reverse proxy](getting-started.md#reverse-proxy).
- **With no reverse proxy, set `trusted_proxies` too** (`127.0.0.1` will do): otherwise a client can dodge a lockout
  by sending an `X-Forwarded-For` header.
- **The proxy now runs on the published image** instead of an image built from your copy of the repository. To
  upgrade: `git pull`, then `docker compose up -d` (or `just run`). If your `.env` sets `MOONIE_CALDAV_IMAGE` (for
  example to `moonie-caldav:local`, copied from the 1.0.0 example), it still wins: empty it to follow the published
  image, or change it yourself.

### New {#v1-1-0-new}

- **A limit on failed sign-ins per client address**: by default, after 5 failures in 300 seconds, the proxy answers
  "too many requests" with a time to wait. The lockout doubles each time, up to one hour, and is forgotten one hour
  after the last one. The `login_failures` (0 turns it off), `login_window_seconds` and `trusted_proxies` settings
  tune it. The log writes `sign-in locked for <address>`, a line a fail2ban-style tool can follow.
- **A published image for every version**, for 64-bit x86 and 64-bit ARM processors: Docker pulls it instead of
  building it. It is built from the repository only when it cannot be pulled.
- **The guide describes updating through the published image**, in [Getting started](getting-started.md#update) and
  [Deploy with Portainer](portainer.md#check-and-update), with a note on
  [upgrading to 1.1](getting-started.md#upgrade-1-1).

## 1.0.0 - 2026-12-01 {#v1-0-0}

### New {#v1-0-0-new}

- **A read-only CalDAV proxy**: one password-protected account that shows only the calendars chosen in
  `config.yaml`, from several CalDAV servers, live. Nothing is stored except the calendar list, kept for
  `cache_seconds` (300 seconds by default).
- **Standard account discovery**: apps find the account from the proxy's address alone.
- **Calendars chosen by the end of their address**, which does not change when they are renamed; `name:` changes the
  name shown. `just calendars` lists what each source offers.
- **Every change is refused**: apps show the calendars as not editable.
- **Each source stays on its own server**, and `allowed_hosts` can restrict the servers that can be reached.
- **A source not read yet answers "try again later"**, so that apps do not delete its calendars, and a slow source
  does not hold up the others.
- **Deploy with Docker Compose, Portainer or just**, on a port open to the host only by default.
- **A guide in English and French**, with the [Deploy with Portainer](portainer.md) and
  [Tested setups](tested-setups.md) pages.
