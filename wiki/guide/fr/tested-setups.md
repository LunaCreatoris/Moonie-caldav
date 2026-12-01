---
title: Cas testés
description: Les applications et les serveurs réellement essayés avec Moonie CalDAV, et ceux qui ne l'ont pas encore été.
order: 5
---

## Ce que contient cette page {#about}

Le reste du guide décrit le proxy en termes génériques : n'importe quel serveur CalDAV comme source, n'importe quelle
application CalDAV comme client. Cette page dit lesquels ont réellement été essayés avec Moonie CalDAV, et comment.
Les adresses et les noms sont des exemples.

| Application | Comment elle a été essayée |
|---|---|
| Calendrier d'Apple sur macOS | En vrai, face à un fournisseur CalDAV hébergé |
| Calendrier d'Apple sur iOS | En vrai, face à un fournisseur CalDAV hébergé |
| Home Assistant | Sa bibliothèque CalDAV seulement, dans les tests automatiques |
| DAVx5, Thunderbird | Pas encore essayées |

## Un fournisseur CalDAV hébergé {#hosted-provider}

La source était un compte chez un fournisseur CalDAV hébergé, décrit comme dans
[Écrire les réglages](getting-started.md#settings) :

- `url` est l'hôte seul du fournisseur, comme `https://caldav.example.org/` : le proxy y trouve le compte par
  `/.well-known/caldav`.
- Le mot de passe est un mot de passe d'application créé dans les réglages du compte chez le fournisseur, jamais le
  mot de passe principal du compte.
- Quand le fournisseur garde les calendriers sur un autre hôte que celui où l'on se connecte, ses calendriers
  n'apparaissent jamais et le journal affiche `a request off the source's origin was refused`. Listez les
  calendriers (voir [Choisir les calendriers](getting-started.md#choose)) : le résultat nomme l'hôte refusé.
  Ajoutez-le, ou `*.` suivi de son domaine, au `allowed_hosts` de la source s'il appartient bien au fournisseur.

## Calendrier d'Apple {#apple}

Calendrier d'Apple a été essayé sur macOS et sur iOS, avec le proxy derrière un reverse proxy, à la racine de son
propre nom d'hôte (voir [Derrière un reverse proxy](getting-started.md#reverse-proxy)).

### Ajouter le compte sur macOS {#apple-macos}

1. Dans les réglages de Calendrier, rubrique Comptes, ajoutez un compte de type Autre compte CalDAV.
2. Choisissez la configuration manuelle, et donnez le nom d'utilisateur (`MOONIE_CALDAV_USER`), le mot de passe
   client et le serveur : le nom d'hôte seul, comme `calendar.example.org`, suffit.
3. Le compte affiche les calendriers gardés, de toutes les sources, sous un même intitulé.

### Ajouter le compte sur iOS {#apple-ios}

1. Dans Réglages, Calendrier, Comptes, ajoutez un compte Autre, puis un compte CalDAV.
2. Donnez le serveur (le nom d'hôte seul), le nom d'utilisateur et le mot de passe client.
3. Dans l'app Calendrier, les calendriers gardés apparaissent sous le compte.

### Ce qu'affiche Calendrier {#apple-what-it-shows}

- **Les noms** : chaque calendrier affiche le `name` donné dans `config.yaml`, sinon son nom affiché sur le serveur.
- **Lecture seule** : Calendrier affiche les calendriers comme non modifiables, et le proxy refuse toute
  modification qu'il tente.
- **Couleur et ordre** : Calendrier envoie au serveur la couleur ou l'ordre d'un calendrier quand vous les changez.
  Le proxy refuse chacune de ces propriétés et ne les transmet jamais : le calendrier du serveur ne change pas.
- **Changements sur le serveur** : un événement modifié sur le serveur apparaît à l'actualisation suivante de
  Calendrier. Un calendrier ajouté sur le serveur apparaît au bout de `cache_seconds` si un sélecteur le désigne.

## Home Assistant {#home-assistant}

Home Assistant lui-même n'a pas été essayé avec le proxy. Son intégration CalDAV repose sur la bibliothèque Python
`caldav`, et les tests automatiques pilotent le proxy de bout en bout avec cette bibliothèque : ils se connectent,
trouvent les calendriers, lisent leurs événements, suivent un jeton de synchronisation, et vérifient qu'une écriture
et un mauvais mot de passe sont refusés. Les étapes pour ajouter l'intégration sont dans
[Connecter vos applications](clients.md#home-assistant).

## Pas encore essayées {#not-tried}

DAVx5 et Thunderbird n'ont pas encore été essayées avec le proxy. Elles envoient les mêmes requêtes standard que
Calendrier d'Apple, que couvrent les tests : elles devraient donc fonctionner ; leurs étapes dans
[Connecter vos applications](clients.md) suivent leurs propres réglages documentés. Si vous en essayez une, la page
[Dépannage](troubleshooting.md) dit quoi vérifier quand un calendrier n'apparaît pas.
