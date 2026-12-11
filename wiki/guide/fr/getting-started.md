---
title: Démarrer
description: Choisir une voie de déploiement, écrire la configuration et les mots de passe, choisir les calendriers et lancer le proxy.
order: 1
---

## Ce qu'il vous faut {#requirements}

- Un hôte Linux avec Docker et Docker Compose.
- Un reverse proxy devant lui qui sert du HTTPS : vos applications envoient un mot de passe à chaque requête, elles ne
  doivent donc jamais joindre le proxy en HTTP simple à travers un réseau.
- Pour chaque serveur : son adresse CalDAV, un nom d'utilisateur et un mot de passe. Utilisez un mot de passe
  d'application quand le serveur en propose.
- Une copie du dépôt : son `compose.yml` récupère l'image publiée pour sa version sur le registre de GitHub
  (`ghcr.io/lunacreatoris/moonie-caldav`), et ne la construit à partir du dépôt que s'il ne peut pas la récupérer.

## Deux façons de déployer {#deployment-paths}

Les deux voies lancent le même `compose.yml` et la même image :

1. **Docker Compose ou Portainer, sans just.** De simples commandes `docker compose`, sur tout hôte qui a Docker.
   Dans Portainer, le proxy est une pile déployée depuis le dépôt Git : voir
   [Déployer avec Portainer](portainer.md), qui remplace les étapes ci-dessous.
2. **Avec just.** Les mêmes étapes, puis les recettes du dépôt listent les calendriers, lancent la pile, suivent son
   journal et l'arrêtent.

En dehors de cela, `just` est l'outil des contributeurs : `just ci` (le lint, puis tous les tests) est la
vérification que chaque modification doit passer. Faire tourner le proxy n'en a jamais besoin. Le tableau en fin de
page donne la commande simple derrière chaque recette.

## Récupérer le dépôt {#get-the-repository}

Clonez-le, ou téléchargez-le en archive et décompressez-la :

```sh
git clone https://github.com/LunaCreatoris/Moonie-caldav.git moonie-caldav
cd moonie-caldav
```

Toutes les commandes ci-dessous se lancent depuis ce dossier, à côté de `compose.yml`.

## Écrire les réglages {#settings}

```sh
cp .env.example .env
cp config.example.yaml config.yaml
```

Dans `.env`, donnez à `MOONIE_CALDAV_USER` le nom du compte avec lequel vos applications se connecteront. Les autres
valeurs peuvent rester vides :

- `MOONIE_CALDAV_CONFIG_FILE` et `MOONIE_CALDAV_SECRETS_DIR` déplacent `config.yaml` et le dossier `secrets` ailleurs
  sur l'hôte. Vides, ils valent `./config.yaml` et `./secrets`, à côté de `compose.yml`.
- `MOONIE_CALDAV_PUBLISH` indique où le port est publié sur l'hôte, `127.0.0.1:8080` s'il est vide (voir
  [Lancer](#start)).
- `MOONIE_CALDAV_IMAGE` est l'image à lancer. Vide, c'est celle publiée pour cette version ; un autre nom, comme
  `moonie-caldav:local`, est celle que `docker compose build` construit à partir de votre copie du dépôt.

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

`config.yaml` doit exister avant le premier lancement : sinon, Docker crée un dossier à sa place.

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
dossier `secrets` sous le nom `/run/secrets`. Sans Python, `openssl rand -base64 24 > secrets/client_password` écrit
le même genre de mot de passe. Un mot de passe tapé sur une ligne de commande reste dans l'historique du terminal :
effacez-le, ou écrivez le fichier avec un éditeur. Pour relire plus tard le mot de passe client :
`sudo cat secrets/client_password`.

## Choisir les calendriers {#choose}

Listez ce que propose chaque serveur, par l'une des deux voies :

```sh
docker compose run --rm --no-deps moonie python app.py calendars
```

ou `just calendars`. Le premier lancement récupère l'image. Chaque ligne donne le dernier segment de l'adresse d'un
calendrier, son nom affiché et les types d'entrées qu'il contient (`VEVENT` pour les événements, `VTODO` pour les
tâches). Un `*` marque les calendriers que votre configuration garde.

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

Listez de nouveau les calendriers pour vérifier les marques `*`.

## Lancer {#start}

Le premier lancement récupère l'image publiée pour cette version ; s'il ne peut pas la récupérer, il la construit à
partir de votre copie du dépôt, et `docker compose up -d --build` la construit toujours. Le proxy écoute sur
`127.0.0.1:8080` de l'hôte : faites pointer votre reverse proxy vers lui (voir
[Derrière un reverse proxy](#reverse-proxy)), ou réglez `MOONIE_CALDAV_PUBLISH` dans `.env` pour le publier sur une
autre adresse, comme `198.51.100.10:8080`.

### Avec Docker Compose {#start-compose}

```sh
docker compose up -d
docker compose logs -f moonie
```

### Avec just {#start-just}

```sh
just run
just logs
```

`just` sans argument liste toutes les recettes.

### Vérifier {#check}

Le journal affiche `moonie-caldav` suivi de sa version et du nombre de sources. Sur l'hôte,
`curl http://127.0.0.1:8080/health` répond `{"status": "ok"}`, et `docker compose ps` montre le conteneur
`healthy`. Ensuite, [connectez vos applications](clients.md) : quand une application lit la liste des calendriers,
le journal affiche pour chaque source une ligne `source <name>: 2 calendars kept of 14`.

## Appliquer une modification {#apply-a-change}

Le proxy lit `config.yaml` et les mots de passe une seule fois, au démarrage. Après une modification de l'un ou de
l'autre, recréez-le :

```sh
docker compose up -d --force-recreate
```

Avec just : `just stop`, puis `just run`. Un simple redémarrage peut continuer à lire l'ancien `config.yaml` : le
fichier est monté seul, et un éditeur qui le remplace laisse le conteneur sur l'ancienne copie. Une modification de
`.env` s'applique avec `docker compose up -d` (ou `just run`), qui recrée le conteneur quand un réglage a changé.

## Mettre à jour {#update}

Lisez d'abord ci-dessous les notes de la nouvelle version. Puis `git pull` (ou une nouvelle archive), et relancez
avec `docker compose up -d` ou `just run` : le nouveau `compose.yml` désigne l'image de la nouvelle version, que
Docker récupère, et le conteneur est recréé sur elle. Si `MOONIE_CALDAV_IMAGE` désigne une image à vous,
changez-la vous-même. `.env`, `config.yaml` et `secrets/` ne sont jamais versionnés : une mise à jour les garde.

### Passer à la version 1.1 {#upgrade-1-1}

Le proxy limite désormais les connexions refusées par adresse de client. Derrière un reverse proxy, ajoutez l'adresse
du reverse proxy à `trusted_proxies` dans `config.yaml` en mettant à jour : tant que ce n'est pas fait, toutes les
applications partagent son adresse, donc le proxy compte les échecs mais ne bloque personne, et la limite ne vous
protège pas. Voir [Derrière un reverse proxy](#reverse-proxy).

## Arrêter, sauvegarder, supprimer {#stop}

- **Arrêter** : `docker compose down` (ou `just stop`) arrête et supprime le conteneur. Rien n'est perdu : le proxy
  ne stocke rien qui lui soit propre.
- **Sauvegarder** : tout l'état tient dans `.env`, `config.yaml` et le dossier `secrets`. Gardez une copie de ces
  trois-là ; le reste revient du dépôt.
- **Supprimer** : `docker compose down --rmi all` arrête la pile et supprime son image, puis supprimez le dossier, avec
  `sudo` pour `secrets`, qui appartient à l'uid 10001. Retirez aussi le compte de vos applications.

## Les mêmes étapes, par chaque voie {#commands}

Les autres pages donnent la recette just ; voici la commande qu'elle remplace, et son équivalent dans Portainer.

| Avec just | Sans just | Dans Portainer |
|---|---|---|
| `just calendars` | `docker compose run --rm --no-deps moonie python app.py calendars` | La console du conteneur, `python app.py calendars` |
| `just run` | `docker compose up -d` | Deploy the stack, ou Pull and redeploy |
| `just logs` | `docker compose logs -f moonie` | Les Logs du conteneur |
| `just stop` | `docker compose down` | Arrêter, ou supprimer, la pile |
| `just stop`, puis `just run` | `docker compose up -d --force-recreate` | Le Recreate du conteneur |

La colonne Portainer est détaillée dans [Déployer avec Portainer](portainer.md).

## Derrière un reverse proxy {#reverse-proxy}

Donnez au proxy un nom d'hôte rien qu'à lui, comme `calendar.example.org`, et servez-le à la racine de cet hôte : les
applications y cherchent `/.well-known/caldav` et `/dav/`. Le reverse proxy doit :

- servir du HTTPS, et transmettre au port 8080 du proxy en HTTP simple ;
- faire passer les en-têtes `Host` et `Authorization` sans les modifier ;
- figurer dans `trusted_proxies` dans `config.yaml`, par son adresse ou son réseau.

Le proxy limite lui-même les essais de mots de passe : une adresse qui échoue 5 fois à se connecter en 5 minutes
reçoit `429 Too Many Requests` pendant 5 minutes, puis deux fois plus longtemps à chaque nouveau blocage, jusqu'à une
heure, et son mot de passe n'est même pas vérifié pendant ce temps. Les autres adresses se connectent normalement.
Derrière un reverse proxy, toutes les requêtes viennent de l'adresse du reverse proxy : le proxy ne distingue les
clients que s'il fait confiance à l'en-tête `X-Forwarded-For` du reverse proxy :

```yaml
trusted_proxies: ["192.0.2.10"]
```

Tant que ce n'est pas fait, le proxy compte les échecs mais ne bloque personne, puisqu'un seul attaquant bloquerait
toutes les applications, et le journal le signale une fois (`X-Forwarded-For from a peer not in trusted_proxies: the
login limit is not enforcing lockouts`). Une fois réglé, l'en-tête n'est jamais cru venant d'une autre adresse : un
client ne peut pas contourner la limite en le falsifiant. Sans reverse proxy, réglez-le aussi (`["127.0.0.1"]`
suffit), pour qu'un client ne puisse pas envoyer l'en-tête lui-même et échapper aux blocages. Des applications qui
partagent une adresse, comme des téléphones derrière le même opérateur, partagent toujours une limite. `login_failures` et `login_window_seconds` règlent la limite, et
`login_failures: 0` la désactive (voir `config.example.yaml`).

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

Traefik fait passer `Host` et `Authorization` par défaut, et ajoute `X-Forwarded-For`. Donnez à `trusted_proxies`
l'adresse de Traefik sur ce réseau, ou le sous-réseau du réseau : `docker network inspect proxy` l'affiche. Un
middleware de limitation de débit sur le routeur reste utile, puisqu'il freine toutes les requêtes et pas seulement
les connexions refusées, comme `traefik.http.middlewares.caldav-limit.ratelimit.average: "20"` avec
`traefik.http.routers.caldav.middlewares: caldav-limit`. Le journal indique l'adresse de chaque connexion refusée et
de chaque blocage (`sign-in locked for`), pour un outil qui bannit des adresses.

Ensuite : [Connecter vos applications](clients.md).
