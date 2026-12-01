---
title: Getting started
description: Get the repository, write the configuration and the passwords, choose the calendars and start the proxy.
order: 1
---

## What you need {#requirements}

- A host with Docker and Docker Compose.
- A reverse proxy in front of it that serves HTTPS: your apps send a password with every request, so they must
  never reach the proxy in plain HTTP over a network.
- For each server: its CalDAV address, a user name and a password. Use an app password when the server offers them.
- A copy of the repository: the image is built from it, since no image is published on any registry.

## Get the repository {#get-the-repository}

```sh
git clone https://github.com/LunaCreatoris/Moonie-caldav.git moonie-caldav
cd moonie-caldav
```

Every command below runs from this folder, next to `compose.yml`. To update later, `git pull`, then start again:
the image is rebuilt from the new code.

## Write the settings {#settings}

```sh
cp .env.example .env
cp config.example.yaml config.yaml
```

In `.env`, set `MOONIE_CALDAV_USER` to the account name your apps will sign in with.

In `config.yaml`, describe each server as a source: a short `name` (lowercase letters, digits and dashes), its
`url`, your `username`, and where the password is. The proxy sends that password to the host of `url` only. A few
providers keep your calendars on another host than the one you sign in to: iCloud, for one. List those hosts in the
source's `allowed_hosts`, such as `allowed_hosts: ["*.icloud.com"]`; `just calendars` names a host it refused.
Leave the `calendars` list with any one name for now: the next step shows which calendars each server offers.

A `url` names a plain host: letters, digits, `-` and `_` (a Docker service name such as `caldav_server` works),
without a trailing dot, or an IP address (IPv6 in brackets); a port is written without a leading zero. An
`allowed_hosts` entry is a host name in lowercase, without a port, or `*.` and a domain, which covers every host
under that domain but not the domain itself; an IPv4 address works there, an IPv6 address does not. The proxy refuses
anything else when it starts, with a message saying what it expects.

## Store the passwords {#passwords}

The passwords live in files in the `secrets` folder, readable only by the proxy's user (uid 10001):

```sh
install -d -m 0700 secrets
python3 -c "import secrets; print(secrets.token_urlsafe(24))" > secrets/client_password
printf '%s\n' 'the-server-password' > secrets/work_password
sudo chown -R 10001:10001 secrets && sudo chmod 0400 secrets/*
```

`client_password` is the password your apps will use (16 characters or more). Each server's file is named in its
source as `password_file: /run/secrets/work_password`: the container sees the `secrets` folder as `/run/secrets`.

## Choose the calendars {#choose}

List what every server offers:

```sh
just calendars
```

Without just: `docker compose run --rm --no-deps moonie python app.py calendars`. Each line gives the last
segment of a calendar's address, its display name and the kinds of entries it holds (`VEVENT` for events, `VTODO` for
tasks). A `*` marks the calendars your configuration keeps.

Write the calendars you want in each source's `calendars` list by their segment, the first value of each line. The
segment never changes, where a display name may be renamed on the server or shared by two calendars. To show a
calendar under another name in your apps:

```yaml
calendars:
  - match: 7f3c9a2e-meetings
    name: Meetings (work)
```

Put a segment in quotes when YAML could read it as something other than text: all digits (`"2024"`, `"007"`), a
number (`"1.5"`), a time (`"12:30"`), a date (`"2024-01-31"`), `"yes"`, `"no"`, `"on"`, `"off"` or `"null"`. Unquoted,
such a segment stops the proxy at start with an error naming the entry. Quoting every segment is always safe.

Run `just calendars` again to check the `*` marks.

## Start it {#start}

```sh
just run
```

Without just: `docker compose up -d`. The proxy listens on `127.0.0.1:8080` of the host. Point your reverse proxy
at it, or set `MOONIE_CALDAV_PUBLISH` in `.env` to publish it on another address. Then
[connect your apps](clients.md).

The proxy reads `config.yaml` and the passwords once, when it starts. After a change, recreate it:
`docker compose up -d --force-recreate`. A plain restart may keep reading the old `config.yaml`.

## Behind a reverse proxy {#reverse-proxy}

Give the proxy a host name of its own, such as `calendar.example.org`, and serve it at the root of that host: apps
look for `/.well-known/caldav` and `/dav/` there. The reverse proxy must:

- serve HTTPS, and forward to the proxy's port 8080 in plain HTTP;
- pass the `Host` and `Authorization` headers through unchanged;
- limit the rate of requests: the proxy does not slow down password guesses itself. Its log names the address of
  each refused sign-in.

With Traefik on the same host, a `compose.override.yml` beside `compose.yml` replaces the published port with
Traefik's network (here named `proxy`; use yours):

```yaml
services:
  moonie:
    ports: !reset []
    networks: [proxy]
    labels:
      traefik.enable: "true"
      traefik.docker.network: proxy
      traefik.http.routers.caldav.rule: Host(`calendar.example.org`)
      traefik.http.routers.caldav.entrypoints: websecure
      traefik.http.routers.caldav.tls: "true"
      traefik.http.services.caldav.loadbalancer.server.port: "8080"
networks:
  proxy:
    external: true
```

Traefik passes `Host` and `Authorization` through by default. Add a rate limit middleware to the router, such as
`traefik.http.middlewares.caldav-limit.ratelimit.average: "20"` with
`traefik.http.routers.caldav.middlewares: caldav-limit`.
