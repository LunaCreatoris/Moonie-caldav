---
title: Déployer avec Portainer
description: Faire tourner le proxy dans une pile Portainer CE déployée depuis le dépôt Git, sans just, avec l'image publiée.
order: 2
---

## Ce que fait Portainer ici {#what-works}

L'image du proxy est publiée sur le registre de GitHub, et `compose.yml` désigne celle de sa version. Déployez-la
dans une pile **Repository** (une pile déployée depuis Git) : Portainer clone le dépôt et lance `docker compose` dans
ce clone, qui récupère cette image. Une mise à jour de la pile apporte le nouveau `compose.yml`, donc l'image de la
nouvelle version.

- **Chemins relatifs** : dans Portainer Community Edition, une pile Git ne résout pas le `./config.yaml` et le
  `./secrets` de `compose.yml` (les [chemins relatifs](https://docs.portainer.io/advanced/relative-paths) sont
  réservés à la Business Edition). Donnez-leur des chemins absolus sur l'hôte avec `MOONIE_CALDAV_CONFIG_FILE` et
  `MOONIE_CALDAV_SECRETS_DIR`.
- **Fichiers de l'hôte** : la pile lit des fichiers sur l'hôte. Déployez-la avec un compte administrateur de
  Portainer : quand les montages de l'hôte sont masqués aux autres utilisateurs, leurs piles ne peuvent pas désigner
  de fichier de l'hôte.
- **Construction**, seulement si l'image ne peut pas être récupérée : Portainer documente la construction d'images depuis une pile Git comme
  [pas entièrement prise en charge](https://docs.portainer.io/2.39-lts/faqs/troubleshooting/stacks-deployments-and-updates/can-i-build-an-image-while-deploying-a-stack-application-from-git),
  et depuis la version 2.29.2
  [elle échoue](https://docs.portainer.io/faqs/known-issues/docker-compose-files-including-build-steps-fail) sur un
  environnement joint par un agent. Déployez sur un environnement que Portainer joint par le socket Docker.

Cette page suit le comportement documenté de Portainer ; elle ne figure pas encore dans les
[Cas testés](tested-setups.md). La page [Démarrer](getting-started.md) explique chaque réglage ; seules les étapes
propres à Portainer sont ici.

## Préparer l'hôte {#prepare-the-host}

Portainer ne crée pas de fichiers sur l'hôte : ces étapes se font une fois, dans un terminal sur l'hôte Docker. Le
dossier `/srv/moonie-caldav` est un exemple : tout chemin absolu convient.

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

- `config.yaml` ne contient aucun mot de passe : il reste lisible par tous, uid 10001 compris. Modifiez-le avec
  `sudo nano /srv/moonie-caldav/config.yaml` (ou tout autre éditeur) pour décrire vos sources, comme dans
  [Écrire les réglages](getting-started.md#settings). Il doit exister avant le premier déploiement : sinon, Docker
  crée un dossier à sa place.
- `client_password` est le mot de passe qu'utiliseront vos applications ; le mot de passe de chaque source a son
  propre fichier, indiqué dans `config.yaml` sous la forme `/run/secrets/<file>` (voir
  [Ranger les mots de passe](getting-started.md#passwords)). Pour relire le mot de passe client :
  `sudo cat /srv/moonie-caldav/secrets/client_password`.
- Un mot de passe tapé sur une ligne de commande reste dans l'historique du terminal : effacez-le, ou écrivez le
  fichier avec `sudo nano`, puis relancez les deux dernières commandes.

## Créer la pile {#create-the-stack}

**Stacks**, **Add stack**, nom `moonie-caldav`, méthode **Repository** :

- le dépôt `https://github.com/LunaCreatoris/Moonie-caldav` (son adresse, ou une source Git créée avec elle, selon
  la version de Portainer) ;
- la référence `refs/heads/main` ;
- le chemin du fichier compose, `compose.yml`.

Sous **Environment variables**, ajoutez les réglages un par un, ou chargez une copie remplie de `.env.example` avec
**Load variables from .env file**. Au minimum :

```sh
MOONIE_CALDAV_USER=calendar
MOONIE_CALDAV_CONFIG_FILE=/srv/moonie-caldav/config.yaml
MOONIE_CALDAV_SECRETS_DIR=/srv/moonie-caldav/secrets
```

Sans `MOONIE_CALDAV_PUBLISH`, le port garde sa valeur par défaut, `127.0.0.1:8080` : réglez-le pour publier le port
sur une autre adresse de l'hôte, comme `198.51.100.10:8080`, pour un reverse proxy installé sur une autre machine.

Ces valeurs restent dans Portainer, jamais dans le dépôt. Puis **Deploy the stack** : Portainer clone le dépôt,
récupère l'image du proxy et démarre le conteneur.

## Choisir les calendriers {#choose}

`just calendars` demande une copie du dépôt ; dans Portainer, c'est le conteneur en marche qui liste lui-même les
calendriers. Dans **Containers**, ouvrez le conteneur du proxy (`moonie-caldav-moonie-1`), puis **Console**,
connectez-vous avec `/bin/sh` et tapez :

```sh
python app.py calendars
```

Depuis un terminal sur l'hôte, `docker exec moonie-caldav-moonie-1 python app.py calendars` fait la même chose. Le
résultat est celui que décrit [Choisir les calendriers](getting-started.md#choose) : écrivez les segments voulus
dans le `config.yaml` de l'hôte, puis appliquez la modification comme ci-dessous et listez de nouveau pour vérifier
les marques `*`.

Le conteneur démarre avec n'importe quel nom de calendrier dans `config.yaml` : un nom qui ne correspond à rien est
seulement signalé dans le journal.

## Appliquer une modification {#apply-a-change}

Le proxy lit `config.yaml` et les mots de passe une seule fois, au démarrage, et un simple redémarrage peut
continuer à lire l'ancien `config.yaml`. Après une modification de l'un ou de l'autre, recréez le conteneur : dans
**Containers**, ouvrez-le et choisissez **Recreate**, avec l'option de récupération de l'image désactivée (la version
ne change pas : l'image déjà présente sur l'hôte est la bonne).

Une modification des variables d'environnement de la pile s'applique avec **Update the stack**, qui recrée le
conteneur.

## Vérifier et mettre à jour {#check-and-update}

Dans **Containers**, le conteneur du proxy affiche `healthy` dès qu'il répond, et ses **Logs** montrent
`moonie-caldav` suivi de sa version et du nombre de sources. Ensuite, [connectez vos applications](clients.md).

Pour mettre à jour, lisez d'abord les [notes de la nouvelle version](getting-started.md#update), puis ouvrez la pile et
choisissez **Pull and redeploy** : Portainer récupère les nouveaux commits, dont le `compose.yml` désigne l'image de la
nouvelle version, et la récupère. Les **GitOps updates** peuvent le faire d'elles-mêmes, par interrogation régulière ou
par webhook. `config.yaml` et le dossier `secrets` restent sur l'hôte, sans qu'une mise à jour y touche. Pour arrêter le
proxy, arrêtez la pile ; la supprimer laisse en place les fichiers de l'hôte.

## Derrière un reverse proxy {#reverse-proxy}

Un reverse proxy installé sur une autre machine joint l'adresse réglée dans `MOONIE_CALDAV_PUBLISH`. Les exigences
sont celles de [Derrière un reverse proxy](getting-started.md#reverse-proxy).

L'exemple Traefik de cette page demande un second fichier compose. Portainer ne lit de fichiers compose que dans le
dépôt, par **Additional paths** : gardez ce `compose.override.yml` dans votre propre fork du dépôt, déployez la
pile depuis ce fork, et indiquez le fichier sous **Additional paths**.
