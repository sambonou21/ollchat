# OllChat

Messagerie chiffrée entre utilisateurs — texte, groupes et fichiers. Windows 10/11 (x64), PySide6 + `cryptography` + `websockets`. Client desktop + relais WebSocket auto-hébergeable (VPS, Docker ou mutualisé o2switch/cPanel via `relay-node/`).

Chiffrement **mode B hybride** : identité X25519, clés de conversation par ECDH + HKDF-SHA256, messages / groupes / fichiers scellés en AES-256-GCM côté client. Le relais authentifie, route et stocke des enveloppes opaques : il ne lit jamais le contenu.

## Fonctionnalités

- **Comptes** : inscription / connexion, code ami `SWBS-XXXX-XXXX`, aucun annuaire public, session persistante (token + clé privée sous DPAPI).
- **Contacts** : demande par code ami, acceptation / refus, présence en ligne, empreinte de clé vérifiable, suppression de contact.
- **Messages directs chiffrés** : texte en temps réel, indicateur de saisie, accusés de lecture, boîte hors ligne (livraison au prochain login), historique local.
- **Groupes chiffrés** : clé AES-256 générée par le créateur et emballée pour chaque membre (X25519), ajout / retrait de membres, renommage, départ avec transfert de propriété.
- **Fichiers chiffrés** : découpe en morceaux de 256 Ko, chiffrement AES-256-GCM, vérification SHA-256 au téléchargement, progression d'envoi et de réception.
- **Relais** : `RelayCore` (SQLite, règles métier, quotas par offre) + `RelayApp` (WebSocket asyncio, présence, rate limiting, livraison des événements).
- **Offres** : Gratuit (25 Mo / fichier, 100 Mo, 3 groupes, 10 membres, 7 jours) et **Pro à vie 12,99 €** (2 Go / fichier, 10 Go, 999 groupes, 100 membres, 3650 / 30 jours).
- **Interface sombre française** : liste de conversations, fil de discussion, panneau de détails, notifications Windows, réglages, icône dans la zone de notification.

## Développement

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# icônes, favicons et fond
.\.venv\Scripts\python.exe make_assets.py

# relais local (optionnel : si l'adresse est ws://127.0.0.1:8787, le client
# démarre tout seul son relais embarqué et l'arrête à la fermeture)
.\.venv\Scripts\python.exe relay\server.py --host 127.0.0.1 --port 8787 --db ollchat-relay.db

# client
.\.venv\Scripts\python.exe main.py

# auto-tests
.\.venv\Scripts\python.exe relay\server.py --self-test "$env:TEMP\ollchat-relay-selftest.txt"
.\.venv\Scripts\python.exe main.py --self-test "$env:TEMP\ollchat-selftest.txt"
.\.venv\Scripts\python.exe smoke_test.py
```

## Build

```powershell
.\build.ps1              # PyInstaller one-dir + installateur Inno -> installer\OllChat-Setup-1.0.1.exe
.\build.ps1 -SkipInstaller
```

Le dossier `dist\OllChat\relay\` embarque les sources du relais, le Dockerfile,
le `docker-compose.yml` et la documentation d'hébergement.

## Auto-test du build gelé

```powershell
OllChat.exe --self-test "$env:TEMP\ollchat-selftest-gele.txt"
```

L'auto-test lance un relais in-process sur port éphémère : crypto X25519 / AES-GCM,
inscription, amis, messages hors ligne, groupes, fichiers chiffrés + SHA-256,
construction et rendu de la fenêtre 1326×665, démarrage automatique du relais local
(43 vérifications).

Le client lance automatiquement son relais embarqué (`OllChat.exe --run-relay`)
quand l'adresse du relais est sur la boucle locale (`ws://127.0.0.1:8787`,
`localhost`, `::1`) et que rien n'écoute : base `%APPDATA%\OllChat\relay-local.db`,
journal `relay-local.log`, arrêt à la fermeture de la fenêtre.

## Publication

- Release GitHub : tag `v*` déclenche `.github/workflows/release.yml` (Velopack).
- `release.ps1 -NoUpload` construit le pack local dans `Releases\`.
- Identifiant Velopack : `SWBS.OllChat`, exécutable `OllChat.exe`.
- Dépôt : `sambonou21/ollchat`.
- Hébergement du relais : voir `docs/HEBERGEMENT.md` (VPS / Docker) ou `relay-node/docs/O2SWITCH.md` (mutualisé o2switch / cPanel / Passenger, relais Node zéro dépendance). CGU : `docs/CGU.md`.

## Structure

| Fichier | Rôle |
|---|---|
| `main.py` | Fenêtre PySide6 : Auth, sidebar, chat, détails, dialogues, notifications, auto-test `--self-test` |
| `net.py` | `RelayConnection` : boucle asyncio en thread daemon, requêtes id ↔ réponse, événements → signaux Qt |
| `local_relay.py` | Démarrage auto du relais embarqué sur boucle locale (`--run-relay`), sonde de port, arrêt propre |
| `engine.py` | Crypto client : clés DM, scellement des payloads, chiffrement / déchiffrement / upload des fichiers |
| `crypto_core.py` | Primitives partagées client/relais : X25519, scrypt, HKDF, AES-GCM, wrap de clés |
| `protocol.py` | Constantes protocole v1, plans, messages d'erreur, validateurs |
| `store.py` | SQLite local : profil, clé protégée, amis, groupes, messages déchiffrés, config JSON |
| `dpapi.py` | Protection DPAPI de la clé privée (Windows) |
| `relay/server.py` | Relais complet + self-test 67/67 |
| `relay-node/` | Relais Node.js zéro dépendance (protocole v1) pour o2switch/cPanel/Passenger + self-test 75/75, `README.md`, `docs/O2SWITCH.md` |
| `selftest.py` | Auto-test client intégré (`main.py --self-test`) |
| `smoke_test.py` | Test de bout en bout : vrai relais + deux vraies fenêtres client |
| `theme.py` | Identité, géométrie 1326×665, feuille de style, helpers |
| `make_assets.py`, `make_marketing.py` | Icône/favicons/fond + captures et bannières |
| `build.ps1`, `installer.iss`, `release.ps1` | PyInstaller + Inno Setup + pack Velopack |
