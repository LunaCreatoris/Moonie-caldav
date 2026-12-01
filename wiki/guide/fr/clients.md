---
title: Connecter vos applications
description: Ajouter le compte du proxy à Calendrier d'Apple, DAVx5, Thunderbird ou Home Assistant.
order: 3
---

## Ce dont chaque application a besoin {#what-apps-need}

- **Serveur** : l'adresse de votre reverse proxy, comme `https://calendar.example.org`, avec le proxy à sa racine.
  Si une application n'y trouve pas le compte, donnez-lui `https://calendar.example.org/dav/`.
- **Nom d'utilisateur** : le `MOONIE_CALDAV_USER` de votre `.env`.
- **Mot de passe** : le contenu de `secrets/client_password`.

Toutes les applications voient les mêmes calendriers, en lecture seule. Pour modifier un événement, passez par le
serveur qui détient le calendrier.

Calendrier d'Apple a été essayé en vrai ; les étapes des autres applications suivent leurs propres réglages
documentés. Voir les [Cas testés](tested-setups.md).

## Calendrier d'Apple {#apple}

Sur macOS, dans les réglages de Calendrier, rubrique Comptes, ajoutez un compte de type Autre compte CalDAV, en
configuration manuelle : le nom d'utilisateur, le mot de passe et l'adresse du serveur. Le nom d'hôte seul, comme
`calendar.example.org`, suffit : Calendrier y trouve le compte. Sur iOS, dans Réglages, Calendrier, Comptes,
ajoutez un compte Autre, puis un compte CalDAV, avec les trois mêmes valeurs.

## DAVx5 {#davx5}

Ajoutez un compte avec la connexion par URL et nom d'utilisateur, en donnant l'adresse du serveur, le nom
d'utilisateur et le mot de passe. Cochez ensuite les calendriers à synchroniser.

## Thunderbird {#thunderbird}

Ajoutez un nouvel agenda en réseau, choisissez CalDAV, et indiquez le nom d'utilisateur et l'adresse du serveur.
Thunderbird demande le mot de passe, puis liste les calendriers auxquels s'abonner.

## Home Assistant {#home-assistant}

Ajoutez l'intégration CalDAV avec l'adresse du serveur (qui se termine par `/dav/`), le nom d'utilisateur et le mot
de passe. Laissez la vérification des certificats activée si votre reverse proxy a un certificat valide. Chaque
calendrier gardé devient une entité calendrier.

## Retirer le compte {#remove}

Retirer le compte d'une application ne supprime que sa copie des calendriers : le proxy est en lecture seule, rien
ne change donc sur les serveurs.
