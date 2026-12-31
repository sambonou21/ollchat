# Relais OllChat — Node.js (o2switch / cPanel / Passenger)

Relais WebSocket **protocole v1** compatible avec le client desktop OllChat 1.0.1.
Réécriture JavaScript du relais Python `relay/server.py` : mêmes opérations, mêmes
messages, mêmes événements, mêmes formats cryptographiques (le relais ne lit rien),
mêmes plans et quotas.

**Zéro dépendance npm** — CommonJS, modules cœur de Node uniquement (`http`, `crypto`,
`fs`, `path`, `net`). Node **>= 18** (testé sur Node 26.15.0). Pas de compilation,
pas de `npm install`, pas de `node:sqlite` : le stockage est un fichier JSON + un
dossier de morceaux de fichiers, compatible avec tous les hébergements mutualisés.

## Démarrage rapide (local)

```powershell
cd relay-node
node app.js --port 8787
# health : http://127.0.0.1:8787/health
# client : saisir ws://127.0.0.1:8787 dans OllChat
```

Le serveur écoute par défaut sur `127.0.0.1:8787`. La base par défaut est
`relay-node/data/relay.json` (créée au premier démarrage).

## Options CLI

| Option | Rôle |
|---|---|
| `--host ADRESSE` | Adresse d'écoute (défaut `127.0.0.1`, ou `OLLCHAT_HOST`) |
| `--port PORT` | Port ou chemin de socket (`PORT` de Passenger prioritaire si fourni par l'environnement) |
| `--db CHEMIN` | Fichier de données JSON (défaut `OLLCHAT_DB` ou `data/relay.json`) |
| `--self-test [FICHIER]` | Lance le scénario complet (75 vérifications) contre un relais temporaire |
| `--set-plan USER PLAN` | Change l'offre d'un compte (`free` ou `pro`) |
| `--stats` | Affiche les compteurs JSON (comptes, amis, groupes, messages, fichiers, octets) |
| `--version` | Version + protocole |
| `--help` | Aide |

Variables d'environnement : `OLLCHAT_DB`, `OLLCHAT_HOST`, `OLLCHAT_PORT`, `PORT`
(fourni par Passenger), `OLLCHAT_DEBUG` (journalise les piles d'erreurs internes).

> **Attention CLI vs serveur en cours** : le serveur garde l'état en mémoire et réécrit
> `relay.json` à chaque mutation. Ne lancez pas `--set-plan` ou `--stats` pendant que
> l'application tourne (la modification serait écrasée). Arrêtez l'app, exécutez la
> commande, redémarrez l'app depuis cPanel. Un seul processus Passenger par application.

## Auto-test

```powershell
node app.js --self-test
# ou rapport fichier :
node app.js --self-test "$env:TEMP\ollchat-relay-node-selftest.txt"
```

75 vérifications : primitives crypto (X25519, scrypt, AES-256-GCM), inscription /
connexion / auth par token, code ami, demandes d'amis (envoi, acceptation, refus),
présence en ligne / hors ligne, saisie et lecture éphémères, message hors ligne
(`sync` / `ack`), idempotence `client_id`, message en ligne + historique, groupes
(création, clé emballée, ajout, départ, renommage, refus non-membre), fichiers
(dépôt 2 morceaux, téléchargement, SHA-256, autorisations, quota gratuit 100 Mo,
offre Pro, purge), déconnexion, suppression de compte, et extras transport Node :
`/health`, 404, `ping` protocole, opération inconnue, JSON invalide, trame fragmentée
avec ping intercalé, pong WebSocket, trame > 4 Mio fermée en 1009.

## Configuration du client desktop

Dans OllChat : **Adresse du relais** = `wss://votre-domaine` (ou `wss://votre-domaine/sous-chemin`),
puis inscription / connexion comme d'habitude. Le client n'a besoin d'aucun réglage
supplémentaire : le protocole est identique au relais Python.

## Stockage et sauvegarde

```
data/
  relay.json          comptes, sessions, amis, groupes, messages, livraisons, métadonnées fichiers
  files/<file_id>/    morceaux chiffrés (.bin) des fichiers en cours / terminés
```

- Écriture atomique (`relay.json.tmp-*` puis `rename`), repli copie Windows.
- Pour sauvegarder : copier `relay.json` **et** le dossier `files/` (application arrêtée
  de préférence, ou copie à chaud : les morceaux sont immuables une fois écrits).
- Purge automatique toutes les 300 s (fichiers expirés, comptes / messages selon les
  durées des offres) + à chaque `sync` / opération concernée.

## Architecture

| Fichier | Rôle |
|---|---|
| `app.js` | Point d'entrée (Passenger / CLI) → `src/main.js` |
| `src/main.js` | CLI, résolution des options et variables d'environnement, arrêt propre SIGINT/SIGTERM |
| `src/protocol.js` | Constantes protocole v1, plans, messages d'erreur français, validateurs, base64 strict |
| `src/store.js` | `RelayCore` : persistance JSON + morceaux, comptes, scrypt, sessions, amis, messages, groupes, fichiers, quotas, purge |
| `src/ws.js` | Transport WebSocket RFC 6455 serveur (handshake, trames masquées, fragmentation, ping/pong, close 1002/1007/1009, max 4 Mio, UTF-8 fatal) |
| `src/app.js` | `RelayApp` : dispatch des opérations, événements, présence, rate limiting (180/30 req/s, 120/25 morceaux/s), serveur HTTP `/health` + upgrade WS sur tout chemin |
| `src/wsclient.js` | Petit client WebSocket de test (utilisé seulement par l'auto-test) |
| `src/selftest.js` | Scénario d'auto-test 75 vérifications |
| `docs/O2SWITCH.md` | Guide de déploiement o2switch / cPanel / Passenger |

## Compatibilité protocole v1

- Trames JSON texte : requête `{"id": N, "op": "...", ...}` → réponse
  `{"id": N, "ok": true, ...}` ou `{"id": N, "ok": false, "error": "code", "message": "..."}`.
- Événements poussés : `{"event": "..."}` présence, message, sync, typing, read,
  friend_request, friend_accepted, friend_declined, friend_removed, group_added,
  group_update, group_removed.
- Opérations : `ping`, `register`, `login`, `auth`, `logout`, `me`, `lookup_code`,
  `friend_request`, `friend_respond`, `friends_list`, `requests_list`, `friend_remove`,
  `send`, `sync`, `ack`, `history`, `typing`, `read`, `group_create`, `group_add`,
  `group_remove`, `group_leave`, `group_rename`, `groups_list`, `file_begin`,
  `file_chunk`, `file_complete`, `file_get`, `file_info`, `delete_account`.
- Crypto opaque : scrypt N=16384 r=8 p=1 keylen=64 (64 Mio max), clés publiques X25519
  hex 64, enveloppes base64 strictes, `file_chunk` jusqu'à 256 Kio bruts par morceau.
- Limite de trame : 4 Mio (fermeture 1009 au-delà). Heartbeat serveur : ping toutes
  les 20 s, fermeture si pas de pong sous 20 s (garde les connexions Passenger / proxy
  éveillées).

## Déploiement o2switch

Voir **[docs/O2SWITCH.md](docs/O2SWITCH.md)** : création de l'application Node via
« Setup Node.js App », arborescence hors `public_html`, variables, TLS `wss://`,
multi-domaines, sauvegarde, mise à jour, dépannage.
