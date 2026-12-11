---
title: Deploy with Portainer
description: Run the proxy as a Portainer CE stack deployed from the Git repository, with no just, on the published image.
order: 2
---

## What Portainer does here {#what-works}

The proxy's image is published on GitHub's registry, and `compose.yml` names the one of its version. Deploy it as a
**Repository** stack (a stack deployed from Git): Portainer clones the repository and runs `docker compose` in the
clone, which pulls that image. An update of the stack brings the new `compose.yml`, so the new version's image.

- **Relative paths**: in Portainer Community Edition, a Git stack does not resolve the `./config.yaml` and
  `./secrets` of `compose.yml` ([relative paths](https://docs.portainer.io/advanced/relative-paths) are a Business
  Edition feature). Give them absolute paths on the host with `MOONIE_CALDAV_CONFIG_FILE` and
  `MOONIE_CALDAV_SECRETS_DIR`.
- **Host files**: the stack reads files on the host. Deploy it as a Portainer administrator: when bind mounts are
  hidden from the other users, their stacks cannot reference host files.
- **Building**, only when the image cannot be pulled: Portainer documents image builds from a Git stack as
  [not fully supported](https://docs.portainer.io/2.39-lts/faqs/troubleshooting/stacks-deployments-and-updates/can-i-build-an-image-while-deploying-a-stack-application-from-git),
  and since version 2.29.2
  [they fail](https://docs.portainer.io/faqs/known-issues/docker-compose-files-including-build-steps-fail) on an
  environment reached through an agent. Deploy on an environment Portainer reaches through the Docker socket.

This page follows Portainer's documented behaviour; it is not yet among the [Tested setups](tested-setups.md).
The [Getting started](getting-started.md) page explains each setting; only the Portainer-specific steps are here.

## Prepare the host {#prepare-the-host}

Portainer does not create files on the host, so these steps run once in a shell on the Docker host. The folder
`/srv/moonie-caldav` is an example: any absolute path works.

```sh
sudo install -d -m 0755 /srv/moonie-caldav
curl -fsSL https://raw.githubusercontent.com/LunaCreatoris/Moonie-caldav/main/config.example.yaml \
  | sudo tee /srv/moonie-caldav/config.yaml > /dev/null
sudo chmod 0644 /srv/moonie-caldav/config.yaml
sudo install -d -m 0700 /srv/moonie-caldav/secrets
openssl rand -base64 24 | sudo tee /srv/moonie-caldav/secrets/client_password > /dev/null
printf '%s\n' 'the-server-password' | sudo tee /srv/moonie-caldav/secrets/work_password > /dev/null
sudo chown -R 10001:10001 /srv/moonie-caldav/secrets
sudo sh -c 'chmod 0400 /srv/moonie-caldav/secrets/*'
```

- `config.yaml` holds no password, so it stays readable by everyone, uid 10001 included. Edit it with
  `sudo nano /srv/moonie-caldav/config.yaml` (or any editor) to describe your sources, as in
  [Write the settings](getting-started.md#settings). It must exist before the first deployment: otherwise Docker
  creates a folder in its place.
- `client_password` is the password your apps will use; each source's password gets its own file, named in
  `config.yaml` as `/run/secrets/<file>` (see [Store the passwords](getting-started.md#passwords)). To read the
  client password back: `sudo cat /srv/moonie-caldav/secrets/client_password`.
- A password typed on a command line stays in the shell's history: clear it, or write the file with
  `sudo nano`, then run the last two commands again.

## Create the stack {#create-the-stack}

**Stacks**, **Add stack**, name `moonie-caldav`, build method **Repository**:

- the repository `https://github.com/LunaCreatoris/Moonie-caldav` (its URL, or a Git source created with it,
  depending on the Portainer version);
- the reference `refs/heads/main`;
- the Compose path `compose.yml`.

Under **Environment variables**, add the settings one by one, or load a copy of `.env.example` filled in with
**Load variables from .env file**. At least:

```sh
MOONIE_CALDAV_USER=calendar
MOONIE_CALDAV_CONFIG_FILE=/srv/moonie-caldav/config.yaml
MOONIE_CALDAV_SECRETS_DIR=/srv/moonie-caldav/secrets
```

`MOONIE_CALDAV_PUBLISH` keeps its default, `127.0.0.1:8080`, when left out: set it to publish the port on another
address of the host, such as `198.51.100.10:8080`, for a reverse proxy on another machine.

These values stay in Portainer, never in the repository. Then **Deploy the stack**: Portainer clones the repository,
pulls the proxy's image and starts the container.

## Choose the calendars {#choose}

`just calendars` needs a copy of the repository; in Portainer, the running container lists the calendars itself.
In **Containers**, open the proxy's container (`moonie-caldav-moonie-1`), then **Console**, connect with `/bin/sh`
and type:

```sh
python app.py calendars
```

From a shell on the host, `docker exec moonie-caldav-moonie-1 python app.py calendars` does the same. The output
is the one described in [Choose the calendars](getting-started.md#choose): write the segments you want in
`config.yaml` on the host, then apply the change as below and list again to check the `*` marks.

The container starts with any calendar name in `config.yaml`: a name that matches nothing is only logged.

## Apply a change {#apply-a-change}

The proxy reads `config.yaml` and the passwords once, when it starts, and a plain restart may keep reading the old
`config.yaml`. After a change to either, recreate the container: in **Containers**, open it and use **Recreate**,
with the option to pull the image turned off (the version does not change, the image already on the host is the
right one).

A change to the stack's environment variables is applied by **Update the stack**, which recreates the container.

## Check and update {#check-and-update}

In **Containers**, the proxy's container shows `healthy` once it answers, and its **Logs** show `moonie-caldav`
followed by its version and the number of sources. Then [connect your apps](clients.md).

To update, read the [notes of the new version](getting-started.md#update) first, then open the stack and use
**Pull and redeploy**: Portainer fetches the new commits, whose `compose.yml` names the new version's image, and
pulls it.
**GitOps updates** can do it on their own, by polling or webhook. `config.yaml` and the `secrets` folder stay on the
host, untouched by an update. To stop the proxy, stop the stack; removing it leaves the host's files in place.

## Behind a reverse proxy {#reverse-proxy}

A reverse proxy on another machine reaches the address set in `MOONIE_CALDAV_PUBLISH`. The requirements are those of
[Behind a reverse proxy](getting-started.md#reverse-proxy).

The Traefik example of that page needs a second compose file. Portainer only reads compose files from the
repository, through **Additional paths**: keep that `compose.override.yml` in your own fork of the repository, deploy
the stack from the fork, and list the file under **Additional paths**.
