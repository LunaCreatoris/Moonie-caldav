---
title: Moonie CalDAV
description: Moonie CalDAV réunit quelques calendriers choisis, venus de plusieurs serveurs CalDAV, dans un seul compte en lecture seule.
status: Version 1.1.0
github: https://github.com/LunaCreatoris/Moonie-caldav
order: 7
---

## Ce que fait Moonie CalDAV {#what-caldav-does}

Certains comptes de calendrier affichent bien plus que nécessaire : un compte professionnel où apparaît le calendrier
de chaque collègue, un serveur familial avec une douzaine de calendriers partagés. Moonie CalDAV se place entre ces
serveurs et vos applications, et leur présente un seul compte qui ne contient que les calendriers que vous avez
choisis, venus de tous les serveurs, côte à côte.

- **Plusieurs serveurs, un seul compte** : chaque serveur est une source ; les calendriers que vous gardez de chacun
  apparaissent ensemble.
- **Seulement ce que vous avez choisi** : les autres calendriers n'existent pas pour vos applications. Ils ne sont
  jamais listés et restent inaccessibles par le proxy.
- **En lecture seule** : vos applications affichent les calendriers comme non modifiables, et toute modification
  qu'elles tentent est refusée. Pour modifier un calendrier, passez toujours par son propre serveur.
- **En direct** : rien n'est copié ni stocké. Chaque fois qu'une application consulte un calendrier, le proxy
  interroge le serveur qui le détient.

Il fonctionne avec tout client CalDAV : Calendrier d'Apple sur macOS et iOS, DAVx5 sur Android, Thunderbird et
l'intégration CalDAV de Home Assistant, entre autres. Les [Cas testés](tested-setups.md) disent lesquels ont réellement
été essayés.

## Comment tout s'assemble {#how-it-fits}

Le proxy tourne dans Docker derrière votre reverse proxy, qui se charge du HTTPS. Vos applications s'y connectent
avec un compte qui lui est propre ; lui se connecte à chaque serveur avec le compte que vous lui avez donné dans sa
configuration. Les mots de passe restent dans des fichiers sur l'hôte, jamais dans la configuration ni dans les
journaux.

## Les pages du guide {#pages}

- [Démarrer](getting-started.md) : les deux façons de déployer, la configuration, les mots de passe, le choix des
  calendriers, le lancement, les mises à jour et le reverse proxy.
- [Déployer avec Portainer](portainer.md) : le même proxy dans une pile Portainer déployée depuis le dépôt Git.
- [Connecter vos applications](clients.md) : les étapes pour chaque type d'application de calendrier.
- [Dépannage](troubleshooting.md) : ce qu'il faut vérifier quand un calendrier n'apparaît pas.
- [Cas testés](tested-setups.md) : les applications et les serveurs réellement essayés, et ceux qui ne l'ont pas
  encore été.
- [Historique des versions](changelog.md) : ce qu'apporte chaque version, et ce qu'il faut faire en mettant à jour.

## La référence technique {#reference}

Chaque réglage, les détails du protocole et les mesures de sécurité sont décrits dans le
[README du dépôt](https://github.com/LunaCreatoris/Moonie-caldav/blob/main/README.md). Ce qui est prévu ensuite est
dans la [feuille de route](https://github.com/LunaCreatoris/Moonie-caldav/blob/main/ROADMAP.md).
