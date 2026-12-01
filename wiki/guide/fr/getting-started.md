---
title: Démarrer
description: Récupérer le dépôt, écrire la configuration et les mots de passe, choisir les calendriers et lancer le proxy.
order: 1
---

## Ce qu'il vous faut {#requirements}

- Un hôte avec Docker et Docker Compose.
- Un reverse proxy devant lui qui sert du HTTPS : vos applications envoient un mot de passe à chaque requête, elles ne
  doivent donc jamais joindre le proxy en HTTP simple à travers un réseau.
- Pour chaque serveur : son adresse CalDAV, un nom d'utilisateur et un mot de passe. Utilisez un mot de passe
  d'application quand le serveur en propose.
- Une copie du dépôt : l'image est construite à partir de lui, car aucune image n'est publiée sur un registre.

## Récupérer le dépôt {#get-the-repository}

```sh
git clone https://github.com/LunaCreatoris/Moonie-caldav.git moonie-caldav
cd moonie-caldav
```

Toutes les commandes ci-dessous se lancent depuis ce dossier, à côté de `compose.yml`. Pour mettre à jour plus tard,
faites `git pull`, puis relancez : l'image est reconstruite à partir du nouveau code.

## Écrire les réglages {#settings}

```sh
cp .env.example .env
cp config.example.yaml config.yaml
```

Dans `.env`, donnez à `MOONIE_CALDAV_USER` le nom du compte avec lequel vos applications se connecteront.

Dans `config.yaml`, décrivez chaque serveur comme une source : un `name` court (lettres minuscules, chiffres et
tirets), son `url`, votre `username`, et l'endroit où se trouve le mot de passe. Le proxy n'envoie ce mot de passe
qu'à l'hôte de `url`. Quelques fournisseurs gardent vos calendriers sur un autre hôte que celui où vous vous
connectez : iCloud, par exemple. Listez ces hôtes dans le `allowed_hosts` de la source, comme
`allowed_hosts: ["*.icloud.com"]` ; `just calendars` nomme l'hôte qu'il a refusé. Pour l'instant, laissez dans la
liste `calendars` un nom quelconque : l'étape suivante montre les calendriers que propose chaque serveur.

Un `url` désigne un hôte simple : lettres, chiffres, `-` et `_` (un nom de service Docker comme `caldav_server`
convient), sans point final, ou une adresse IP (IPv6 entre crochets) ; un port s'écrit sans zéro en tête. Une entrée
d'`allowed_hosts` est un nom d'hôte en minuscules, sans port, ou `*.` suivi d'un domaine, qui couvre tous les hôtes
de ce domaine mais pas le domaine lui-même ; une adresse IPv4 y est acceptée, une adresse IPv6 non. Le proxy refuse
tout le reste au démarrage, avec un message qui dit ce qu'il attend.

## Ranger les mots de passe {#passwords}

Les mots de passe sont dans des fichiers du dossier `secrets`, lisibles uniquement par l'utilisateur du proxy
(uid 10001) :

```sh
install -d -m 0700 secrets
python3 -c "import secrets; print(secrets.token_urlsafe(24))" > secrets/client_password
printf '%s\n' 'the-server-password' > secrets/work_password
sudo chown -R 10001:10001 secrets && sudo chmod 0400 secrets/*
```

`client_password` est le mot de passe qu'utiliseront vos applications (16 caractères ou plus). Le fichier de chaque
serveur est indiqué dans sa source sous la forme `password_file: /run/secrets/work_password` : le conteneur voit le
dossier `secrets` sous le nom `/run/secrets`.

## Choisir les calendriers {#choose}

Listez ce que propose chaque serveur :

```sh
just calendars
```

Sans just : `docker compose run --rm --no-deps moonie python app.py calendars`. Chaque ligne donne le dernier
segment de l'adresse d'un calendrier, son nom affiché et les types d'entrées qu'il contient (`VEVENT` pour les
événements, `VTODO` pour les tâches). Un `*` marque les calendriers que votre configuration garde.

Écrivez les calendriers voulus dans la liste `calendars` de chaque source, par leur segment, la première valeur de
chaque ligne. Le segment ne change jamais, alors qu'un nom affiché peut être renommé sur le serveur ou partagé par
deux calendriers. Pour afficher un calendrier sous un autre nom dans vos applications :

```yaml
calendars:
  - match: 7f3c9a2e-meetings
    name: Meetings (work)
```

Mettez un segment entre guillemets quand YAML pourrait le lire autrement que comme du texte : que des chiffres
(`"2024"`, `"007"`), un nombre (`"1.5"`), une heure (`"12:30"`), une date (`"2024-01-31"`), `"yes"`, `"no"`, `"on"`,
`"off"` ou `"null"`. Sans guillemets, un tel segment arrête le proxy au démarrage, avec une erreur qui désigne
l'entrée. Mettre tous les segments entre guillemets ne pose jamais de problème.

Relancez `just calendars` pour vérifier les marques `*`.

## Le lancer {#start}

```sh
just run
```

Sans just : `docker compose up -d`. Le proxy écoute sur `127.0.0.1:8080` de l'hôte. Faites pointer votre reverse
proxy vers lui, ou réglez `MOONIE_CALDAV_PUBLISH` dans `.env` pour le publier sur une autre adresse. Ensuite,
[connectez vos applications](clients.md).

Le proxy lit `config.yaml` et les mots de passe une seule fois, au démarrage. Après une modification, recréez-le :
`docker compose up -d --force-recreate`. Un simple redémarrage peut continuer à lire l'ancien `config.yaml`.

## Derrière un reverse proxy {#reverse-proxy}

Donnez au proxy un nom d'hôte rien qu'à lui, comme `calendar.example.org`, et servez-le à la racine de cet hôte : les
applications y cherchent `/.well-known/caldav` et `/dav/`. Le reverse proxy doit :

- servir du HTTPS, et transmettre au port 8080 du proxy en HTTP simple ;
- faire passer les en-têtes `Host` et `Authorization` sans les modifier ;
- limiter le débit des requêtes : le proxy ne freine pas lui-même les essais de mots de passe. Son journal indique
  l'adresse de chaque connexion refusée.

Avec Traefik sur le même hôte, un `compose.override.yml` à côté de `compose.yml` remplace le port publié par le
réseau de Traefik (ici nommé `proxy` ; mettez le vôtre) :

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

Traefik fait passer `Host` et `Authorization` par défaut. Ajoutez au routeur un middleware de limitation de débit,
comme `traefik.http.middlewares.caldav-limit.ratelimit.average: "20"` avec
`traefik.http.routers.caldav.middlewares: caldav-limit`.
