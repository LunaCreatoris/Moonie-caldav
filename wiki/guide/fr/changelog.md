---
title: Historique des versions
description: Ce que chaque version de Moonie CalDAV apporte, et ce qu'il faut faire en mettant à jour.
order: 6
---

Chaque version publiée, de la plus récente à la plus ancienne. Avant de mettre à jour, lisez la rubrique
« Changements incompatibles » des versions que vous passez : elle dit exactement quoi faire. La mise à jour elle-même est
décrite dans [Démarrer](getting-started.md#update).

## 1.1.0 - 2026-12-11 {#v1-1-0}

### Changements incompatibles {#v1-1-0-breaking}

- **Derrière un reverse proxy, ajoutez son adresse à `trusted_proxies`** dans `config.yaml` en mettant à jour. Tant
  que ce n'est pas fait, toutes les applications partagent l'adresse du reverse proxy : le proxy compte les échecs
  mais ne bloque personne, et la limite des connexions ne vous protège pas. Voir
  [Derrière un reverse proxy](getting-started.md#reverse-proxy).
- **Sans reverse proxy, renseignez aussi `trusted_proxies`** (`127.0.0.1` suffit) : sinon un client peut échapper
  au blocage en envoyant un en-tête `X-Forwarded-For`.
- **Le proxy tourne désormais sur l'image publiée** au lieu d'une image construite depuis votre copie du dépôt.
  Pour mettre à jour : `git pull`, puis `docker compose up -d` (ou `just run`). Si votre `.env` donne une valeur à
  `MOONIE_CALDAV_IMAGE` (par exemple `moonie-caldav:local`, repris de l'exemple de la 1.0.0), elle l'emporte
  toujours : videz-la pour suivre l'image publiée, ou changez-la vous-même.

### Nouveautés {#v1-1-0-new}

- **Limite des connexions refusées par adresse de client** : par défaut, après 5 échecs en 300 secondes, le proxy
  répond « trop de requêtes » avec un délai d'attente. Le blocage double à chaque fois, jusqu'à une heure, et
  s'oublie une heure après le dernier. Les réglages `login_failures` (0 la désactive), `login_window_seconds` et
  `trusted_proxies` l'ajustent. Le journal écrit `sign-in locked for <adresse>`, ligne qu'un outil de type
  fail2ban peut suivre.
- **Une image publiée pour chaque version**, pour les processeurs x86 64 bits et ARM 64 bits : Docker la récupère
  au lieu de la construire. Elle n'est construite depuis le dépôt que si elle ne peut pas être récupérée.
- **Le guide décrit la mise à jour par l'image publiée**, dans [Démarrer](getting-started.md#update) et
  [Déployer avec Portainer](portainer.md#check-and-update), avec une note pour
  [passer à la version 1.1](getting-started.md#upgrade-1-1).

## 1.0.0 - 2026-12-01 {#v1-0-0}

### Nouveautés {#v1-0-0-new}

- **Un proxy CalDAV en lecture seule** : un seul compte, protégé par mot de passe, qui ne montre que les
  calendriers choisis dans `config.yaml`, venus de plusieurs serveurs CalDAV, en direct. Rien n'est stocké, sauf
  la liste des calendriers, gardée `cache_seconds` (300 secondes par défaut).
- **Découverte standard du compte** : les applications le trouvent à partir de la seule adresse du proxy.
- **Choix des calendriers par la fin de leur adresse**, qui ne change pas quand on les renomme ; `name:` change le
  nom affiché. `just calendars` liste ce que propose chaque source.
- **Toute modification est refusée** : les applications affichent les calendriers comme non modifiables.
- **Chaque source reste sur son serveur**, et `allowed_hosts` peut restreindre les serveurs joignables.
- **Une source pas encore lue répond « réessayez plus tard »**, pour que les applications n'effacent pas ses
  calendriers, et une source lente ne retarde pas les autres.
- **Déploiement avec Docker Compose, Portainer ou just**, sur un port limité à la machine par défaut.
- **Un guide en français et en anglais**, avec les pages [Déployer avec Portainer](portainer.md) et
  [Cas testés](tested-setups.md).
