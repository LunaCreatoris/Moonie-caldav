---
title: Getting started
description: Choose a deployment path, write the configuration and the passwords, choose the calendars and start the proxy.
order: 1
---

## What you need {#requirements}

- A Linux host with Docker and Docker Compose.
- A reverse proxy in front of it that serves HTTPS: your apps send a password with every request, so they must
  never reach the proxy in plain HTTP over a network.
- For each server: its CalDAV address, a user name and a password. Use an app password when the server offers them.
- A copy of the repository: its `compose.yml` pulls the image published for its version on GitHub's registry
  (`ghcr.io/lunacreatoris/moonie-caldav`), and builds it from the repository only when it cannot be pulled.

## Two ways to deploy {#deployment-paths}

Both paths run the same `compose.yml` and the same image:

1. **Docker Compose or Portainer, without just.** Plain `docker compose` commands, on any host with Docker. In
   Portainer, the proxy is a stack deployed from the Git repository: see
   [Deploy with Portainer](portainer.md), which replaces the steps below.
2. **With just.** The same steps, then the repository's recipes list the calendars, start, follow and stop the
   stack.

Apart from that, `just` is the contributors' tool: `just ci` (lint, then every test) is the check a change must
pass. Running the proxy never needs it. The table at the end of this page gives each recipe's plain command.

## Get the repository {#get-the-repository}

Clone it, or download it as an archive and unpack it:

```sh
git clone https://github.com/LunaCreatoris/Moonie-caldav.git moonie-caldav
cd moonie-caldav
```

Every command below runs from this folder, next to `compose.yml`.

## Write the settings {#settings}

```sh
cp .env.example .env
cp config.example.yaml config.yaml
```

In `.env`, set `MOONIE_CALDAV_USER` to the account name your apps will sign in with. The other values may stay
empty:

- `MOONIE_CALDAV_CONFIG_FILE` and `MOONIE_CALDAV_SECRETS_DIR` move `config.yaml` and the `secrets` folder elsewhere
  on the host. Left empty, they are `./config.yaml` and `./secrets`, next to `compose.yml`.
- `MOONIE_CALDAV_PUBLISH` is where the port is published on the host, `127.0.0.1:8080` when empty (see
  [Start](#start)).
- `MOONIE_CALDAV_IMAGE` is the image to run. Left empty, it is the one published for this version; another name,
  such as `moonie-caldav:local`, is the one `docker compose build` builds from your copy of the repository.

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

`config.yaml` must exist before the first start: otherwise Docker creates a folder in its place.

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
Without Python, `openssl rand -base64 24 > secrets/client_password` writes the same kind of password. A password
typed on a command line stays in the shell's history: clear it, or write the file with an editor. To read the
client password back later: `sudo cat secrets/client_password`.

## Choose the calendars {#choose}

List what every server offers, with one of the two paths:

```sh
docker compose run --rm --no-deps moonie python app.py calendars
```

or `just calendars`. The first run pulls the image. Each line gives the last segment of a calendar's address, its
display name and the kinds of entries it holds (`VEVENT` for events, `VTODO` for tasks). A `*` marks the calendars
your configuration keeps.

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

List the calendars again to check the `*` marks.

## Start {#start}

The first start pulls the image published for this version; when it cannot be pulled, it is built from your copy of the
repository, and `docker compose up -d --build` always builds it. The proxy listens on `127.0.0.1:8080` of the host:
point your reverse proxy at it (see [Behind a reverse proxy](#reverse-proxy)), or set `MOONIE_CALDAV_PUBLISH` in `.env`
to publish it on another address, such as `198.51.100.10:8080`.

### With Docker Compose {#start-compose}

```sh
docker compose up -d
docker compose logs -f moonie
```

### With just {#start-just}

```sh
just run
just logs
```

`just` with no argument lists every recipe.

### Check {#check}

The log shows `moonie-caldav` followed by its version and the number of sources. On the host,
`curl http://127.0.0.1:8080/health` answers `{"status": "ok"}`, and `docker compose ps` shows the container
`healthy`. Then [connect your apps](clients.md): when an app reads the calendar list, the log shows a
`source <name>: 2 calendars kept of 14` line for each source.

## Apply a change {#apply-a-change}

The proxy reads `config.yaml` and the passwords once, when it starts. After a change to either, recreate it:

```sh
docker compose up -d --force-recreate
```

With just: `just stop`, then `just run`. A plain restart may keep reading the old `config.yaml`: the file is
mounted on its own, and an editor that replaces it leaves the container on the old copy. A change to `.env` is
applied by `docker compose up -d` (or `just run`), which recreates the container when a setting changed.

## Update {#update}

Read the notes of the new version below first. Then `git pull` (or a fresh archive), and start again with
`docker compose up -d` or `just run`: the new `compose.yml` names the image of the new version, which Docker pulls,
and the container is recreated on it. If `MOONIE_CALDAV_IMAGE` names an image of its own, change it yourself.
`.env`, `config.yaml` and `secrets/` are never versioned, so an update keeps them.

### Upgrading to 1.1 {#upgrade-1-1}

The proxy now limits failed sign-ins per client address. Behind a reverse proxy, list the reverse proxy's address in
`trusted_proxies` in `config.yaml` when you upgrade: until you do, every app shares the reverse proxy's address, so
the proxy counts the failures but locks nobody out, and the limit does not protect you. See
[Behind a reverse proxy](#reverse-proxy).

## Stop, back up, remove {#stop}

- **Stop**: `docker compose down` (or `just stop`) stops and removes the container. Nothing is lost: the proxy
  stores nothing of its own.
- **Back up**: the whole state is `.env`, `config.yaml` and the `secrets` folder. Keep a copy of those three; the
  rest comes back from the repository.
- **Remove**: `docker compose down --rmi all` stops the stack and deletes its image, then delete the folder, with
  `sudo` for `secrets`, which belongs to uid 10001. Remove the account from your apps too.

## The same steps, both ways {#commands}

The other pages give the just recipe; here is the command it stands for, and its place in Portainer.

| With just | Without just | In Portainer |
|---|---|---|
| `just calendars` | `docker compose run --rm --no-deps moonie python app.py calendars` | The container's console, `python app.py calendars` |
| `just run` | `docker compose up -d` | Deploy the stack, or Pull and redeploy |
| `just logs` | `docker compose logs -f moonie` | The container's Logs |
| `just stop` | `docker compose down` | Stop, or remove, the stack |
| `just stop`, then `just run` | `docker compose up -d --force-recreate` | The container's Recreate |

The Portainer column is detailed in [Deploy with Portainer](portainer.md).

## Behind a reverse proxy {#reverse-proxy}

Give the proxy a host name of its own, such as `calendar.example.org`, and serve it at the root of that host: apps
look for `/.well-known/caldav` and `/dav/` there. The reverse proxy must:

- serve HTTPS, and forward to the proxy's port 8080 in plain HTTP;
- pass the `Host` and `Authorization` headers through unchanged;
- be listed in `trusted_proxies` in `config.yaml`, by its address or its network.

The proxy limits password guesses itself: an address that fails to sign in 5 times within 5 minutes gets `429 Too
Many Requests` for 5 minutes, then twice as long at each new lockout, up to an hour, and its password is not even
checked meanwhile. Other addresses sign in as usual. Behind a reverse proxy, every request comes from the reverse
proxy's address, so the proxy only tells the clients apart when it trusts the reverse proxy's `X-Forwarded-For`
header:

```yaml
trusted_proxies: ["192.0.2.10"]
```

Until it is set, the proxy counts the failures but locks nobody out, since one guesser would lock out every app, and
the log warns once (`X-Forwarded-For from a peer not in trusted_proxies: the login limit is not enforcing
lockouts`). Once it is set, the header is never believed from any other address, so a client cannot forge its way
past the limit. Without a reverse proxy, set it too (`["127.0.0.1"]` will do), so that a client cannot send the
header itself to dodge the lockouts. Apps that share one address, such as phones behind the same carrier, still
share one limit. `login_failures` and `login_window_seconds` change the limit, and `login_failures: 0` turns it off (see
`config.example.yaml`).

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

Traefik passes `Host` and `Authorization` through by default, and sets `X-Forwarded-For`. Give `trusted_proxies`
Traefik's address on that network, or the network's subnet: `docker network inspect proxy` shows it. A rate limit
middleware on the router still helps, since it slows every request and not only failed sign-ins, such as
`traefik.http.middlewares.caldav-limit.ratelimit.average: "20"` with
`traefik.http.routers.caldav.middlewares: caldav-limit`. The log names the address of each refused sign-in and each
lockout (`sign-in locked for`), for a tool that bans addresses.

Next: [Connecting your apps](clients.md).
