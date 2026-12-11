---
title: Dépannage
description: Ce qu'il faut vérifier quand le proxy ne démarre pas, qu'une application ne peut pas se connecter ou qu'un calendrier manque.
order: 4
---

## Lire le journal {#log}

```sh
docker compose logs -f moonie
```

Avec just : `just logs`. Dans Portainer, le journal est sur la page du conteneur, dans **Containers**. Le journal
donne la méthode, le type de chemin et le statut de chaque requête, ainsi qu'une ligne pour chaque source quand ses
calendriers sont lus : jamais une URL, le nom d'un calendrier ni un mot de passe. Une connexion refusée indique en plus l'adresse d'où elle vient.

## Le proxy ne démarre pas {#does-not-start}

Une ligne `ERROR configuration:` dit ce qui ne va pas : un fichier de mot de passe absent ou illisible
(vérifiez qu'il appartient à l'uid 10001), un nom de source avec des majuscules ou des espaces, une URL qui n'est pas
en http(s), une entrée d'`allowed_hosts` avec une majuscule, un port ou une adresse IPv6, un segment de calendrier
que YAML lit comme un nombre, une date ou un oui/non (mettez-le entre guillemets, voir
[Choisir les calendriers](getting-started.md#choose)), un `MOONIE_CALDAV_USER` vide, ou un mot de passe client de
moins de 16 caractères. Si Docker a créé un dossier nommé `config.yaml`,
c'est que le fichier n'existait pas au lancement : supprimez le dossier et créez le fichier. Dans Portainer,
vérifiez que `MOONIE_CALDAV_CONFIG_FILE` et `MOONIE_CALDAV_SECRETS_DIR` sont des chemins absolus sur l'hôte (voir
[Déployer avec Portainer](portainer.md#what-works)).

## Une application ne peut pas se connecter {#cannot-sign-in}

Le proxy répond 401 à un mauvais nom d'utilisateur ou mot de passe. Comparez les valeurs de l'application avec
`.env` (dans Portainer, les variables d'environnement de la pile) et `secrets/client_password`. Un reverse proxy doit faire passer les en-têtes `Authorization` et `Host` (voir
[Derrière un reverse proxy](getting-started.md#reverse-proxy)).

Après 5 échecs en 5 minutes, le proxy répond `429 Too Many Requests` à cette adresse, même avec le bon mot de passe,
pendant la durée qu'indique son en-tête `Retry-After` (5 minutes, plus après des blocages répétés). Le journal
indique `sign-in locked for <adresse>`. Corrigez le mot de passe de l'application, puis attendez, ou recréez le
conteneur, qui oublie tous les blocages. Si toutes les applications sont bloquées à la fois derrière un reverse
proxy, l'adresse de celui-ci n'est pas celle inscrite dans `trusted_proxies` (voir
[Derrière un reverse proxy](getting-started.md#reverse-proxy)). Tant que `trusted_proxies` est vide, un reverse proxy
n'est jamais bloqué : le journal indique alors `sign-in limit reached for <adresse>, not enforced`.

## Un calendrier manque {#calendar-missing}

- `source <name>: calendar selector 2 matches no calendar` signifie que la deuxième entrée de la liste `calendars`
  de cette source ne correspond à aucun segment. Listez les calendriers (voir
  [Choisir les calendriers](getting-started.md#choose)) et copiez le segment, la première valeur de la ligne.
- `source <name>: calendar selector 2 matches 2 calendars, none kept` signifie que deux calendriers de ce serveur
  se terminent par le même segment : le proxy ne peut pas savoir lequel vous vouliez, il n'en garde donc aucun.
- `source <name>: discovery failed` signifie que le serveur n'a pas pu être lu : une adresse, un nom d'utilisateur
  ou un mot de passe erroné, ou un serveur qui ne répond pas. Lister les calendriers affiche la même erreur.
- Un calendrier ajouté sur le serveur ou supprimé est pris en compte au bout de `cache_seconds` (5 minutes par
  défaut) : un sélecteur qui ne trouvait rien le garde alors. Un nom affiché changé sur le serveur apparaît à la
  synchronisation suivante, et le calendrier reste gardé, car son segment ne change pas.
- Une modification de `calendars` dans `config.yaml` demande de recréer le proxy :
  `docker compose up -d --force-recreate`, ou **Recreate** dans Portainer (voir
  [Appliquer une modification](getting-started.md#apply-a-change)).

## La liste des calendriers répond 503 {#not-yet}

Juste après un lancement, un serveur qui n'a encore jamais répondu fait répondre 503 à la liste des calendriers,
avec une invitation à réessayer dans 30 secondes : les applications gardent leurs calendriers et réessaient. Si cela
dure, la ligne `discovery failed` ou `a request off the source's origin was refused` du journal nomme la source. La
seconde signifie que le serveur a renvoyé le proxy vers un autre hôte : listez les calendriers pour voir lequel, et
ajoutez-le au `allowed_hosts` de la source s'il appartient bien au fournisseur.

## Un calendrier affiche une erreur {#upstream-error}

Le proxy répond 502 quand le serveur qui détient le calendrier ne répond pas à temps (`timeout_seconds`), refuse le
compte du proxy, ou renvoie autre chose que du CalDAV. Les applications réessaient en général d'elles-mêmes. Tant
qu'un serveur est indisponible, la liste des calendriers continue d'afficher ses calendriers tels qu'ils étaient
lors de sa dernière réponse.

## Plus d'aide {#more-help}

Chaque réglage, les détails du protocole et les réponses que donne le proxy sont dans le
[README du dépôt](https://github.com/LunaCreatoris/Moonie-caldav/blob/main/README.md).
