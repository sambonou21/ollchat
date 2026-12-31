# Déployer le relais OllChat Node.js sur o2switch

o2switch est un hébergement **mutualisé cPanel** : pas de Docker, pas de root, pas de
port public à ouvrir. Node.js tourne derrière **Passenger** via l'outil cPanel
« Setup Node.js App ». Passenger fournit à l'application la variable `PORT` (port
loopback ou socket) et cPanel publie l'application derrière le domaine / sous-domaine
en HTTPS/WSS.

Le relais Node a été écrit pour ce cadre :

- écoute `process.env.PORT` (numérique ou chemin de socket) sans forcer d'hôte si
  Passenger l'a fourni ;
- accepte la santé HTTP sur `/`, `/health` et tout chemin terminant par `/health`
  (utile quand l'application est montée sous un sous-chemin) ;
- accepte WebSocket sur **n'importe quel chemin** (le client OllChat saisit juste
  `wss://domaine` ou `wss://domaine/sous-chemin`) ;
- zéro `npm install`, zéro compilation native, zéro base SQLite native ;
- heartbeat ping/pong 20 s pour maintenir les connexions à travers Passenger / proxy.

## Prérequis

- Un compte o2switch avec un domaine ou sous-domaine actif, SSL Let's Encrypt actif
  (AutoSSL cPanel, gratuit) — le client desktop se connecte en `wss://`.
- Node.js disponible dans cPanel (section **Software → Setup Node.js App**), version
  **18 minimum** (20 ou 22 recommandé).
- Les fichiers de `relay-node/` déposés sur le compte (FTP, Gestionnaire de fichiers,
  ou `git clone` si vous avez un dépôt accessibles via SSH/Terminal cPanel).

## 1. Choisir l'emplacement (hors `public_html`)

Exemple conseillé :

```
/home/UTILISATEUR/ollchat-relay/        <- racine de l'application Node
    app.js
    package.json
    src/
    docs/
/home/UTILISATEUR/ollchat-data/          <- données persistantes (relay.json + files/)
```

Pourquoi hors `public_html` : le code et la base ne doivent pas être servis comme
fichiers statiques par Apache/LiteSpeed. Passenger expose seulement l'application via
le domaine configuré.

> Ne déposez **pas** le dossier `data/` dans un dossier publiquement accessible.
> Le chemin `OLLCHAT_DB` peut pointer où vous voulez ; le relais crée le dossier
> parent et le sous-dossier `files/` automatiquement.

## 2. Créer l'application Node dans cPanel

1. cPanel → **Software** → **Setup Node.js App** → **Create Application**.
2. **Node.js version** : 20 ou 22 (ou la plus récente ≥ 18).
3. **Application mode** : `Production`.
4. **Application root** : `ollchat-relay` (le dossier contenant `app.js`).
5. **Application URL** : votre domaine ou sous-domaine, par ex. `relay.exemple.fr`
   (ou `exemple.fr/relay` pour un sous-chemin).
6. **Application startup file** : `app.js`.
7. **Passenger log file** : laisser vide ou
   `/home/UTILISATEUR/ollchat-relay/relay.log`.
8. Éventuellement, **Environment variables** : voir §3.
9. **Create** puis **Restart** l'application.

Passenger exécute alors `node app.js` depuis la racine, avec `PORT` fourni. Le relais
démarre et affiche dans le journal quelque chose comme :

```
OllChat relay Node 1.0.1 (protocole v1) a l'ecoute sur ... (db: /home/UTILISATEUR/ollchat-data/relay.json)
```

> Passenger redémarre l'application après chaque `Restart` / modification de
> l'application dans cPanel. Ne lancez pas un second processus en parallèle (pas de
> `node app.js` manuel dans un Terminal en même temps) : un seul processus doit
> posséder la base.

## 3. Variables d'environnement recommandées

Dans **Setup Node.js App → Environment variables** :

| Variable | Valeur | Pourquoi |
|---|---|---|
| `OLLCHAT_DB` | `/home/UTILISATEUR/ollchat-data/relay.json` | Sort la base et les fichiers du dossier de l'application (survit aux mises à jour du code, facile à sauvegarder) |
| `OLLCHAT_DEBUG` | `1` (optionnel) | Journalise les piles d'erreurs internes en cas de diagnostic ; à retirer ensuite |

`OLLCHAT_HOST` et `OLLCHAT_PORT` ne doivent en général **pas** être définis sur
o2switch : Passenger fournit `PORT`. Laisser `OLLCHAT_HOST` vide (ou `127.0.0.1`) :
Passenger fait le pont entre le domaine public et le port / socket local.

> Si vous utilisez le Terminal cPanel avec l'environnement virtuel Node de
> l'application (`source /home/UTILISATEUR/nodevenv/ollchat-relay/XX/bin/activate`),
> pensez à exporter `OLLCHAT_DB` avant vos commandes CLI (`--set-plan`, `--stats`,
> `--self-test`) pour viser la même base que Passenger.

## 4. Vérifier que ça tourne

```bash
curl -s https://relay.exemple.fr/health
```

Réponse attendue (JSON) :

```json
{"ok":true,"service":"ollchat-relay-node","version":"1.0.1","protocol":1,"time":...,"connections":0,"online":0,"stats":{...}}
```

- `200` + `"ok": true` : l'application tourne et la base est accessible.
- `404` : l'URL ne correspond pas à l'application (mauvais domaine/sous-chemin).
- `503` / erreur Passenger : application non démarrée → consulter le journal
  (`relay.log` ou `~/ollchat-relay/stderr.log` selon le log configuré dans cPanel).

Côté WebSocket, un client qui se connecte à `wss://relay.exemple.fr` doit recevoir
la réponse à `ping` : `{"id":1,"ok":true,"pong":true,"version":"1.0.1","protocol":1,...}`.

## 5. Côté OllChat (desktop)

1. Ouvrir OllChat.
2. **Adresse du relais** : `wss://relay.exemple.fr` (ou
   `wss://exemple.fr/relay` si vous avez monté l'application sous un sous-chemin).
3. Créer un compte ou se connecter. Le client se souvient de l'URL.
4. Les autres utilisateurs saisissent la même URL et s'ajoutent par code ami
   `SWBS-XXXX-XXXX`.

Aucun changement client n'est nécessaire : protocole v1 identique au relais Python.

## 6. Plusieurs domaines / plusieurs serveurs

Chaque application Node a son propre processus et sa propre base :

- **Un domaine = une application** : créez une application par domaine/sous-domaine
  (`relay1.exemple.fr`, `relay2.exemple.fr`) avec sa racine et son `OLLCHAT_DB`.
- **Même compte, plusieurs domaines** : possible tant que les applications ont des
  racines et des bases distinctes ; ne partagez pas un même `relay.json` entre deux
  processus (pas de verrou inter-processus).
- **Sous-chemin** : si Application URL = `exemple.fr/relay`, le client saisit
  `wss://exemple.fr/relay`. Le relais accepte le WebSocket sur tout chemin.
- **Cloudflare / proxy devant o2switch** : activez le support WebSocket (activé par
  défaut sur Cloudflare ; en mode « orange » vérifiez que le timeout WebSocket n'est
  pas trop bas). Le ping serveur de 20 s garde la connexion vivante. Sans proxy,
  o2switch gère le TLS et les WebSockets directement.

## 7. Offres et gestion des comptes

Le relais stocke le plan dans `relay.json` (`free` par défaut). Pour passer un compte
en Pro :

```bash
# avec l'environnement Node de l'application activé, ou en node direct
node app.js --db /home/UTILISATEUR/ollchat-data/relay.json --set-plan UTILISATEUR pro
node app.js --db /home/UTILISATEUR/ollchat-data/relay.json --stats
```

**Arrêtez l'application dans cPanel avant ces commandes, puis redémarrez-la** : le
serveur garde l'état en mémoire et réécrit `relay.json` à chaque mutation. Modifier le
fichier pendant que l'application tourne serait perdu à la mutation suivante.

Plans (identiques au relais Python) :

| Plan | Fichier max | Stockage | Groupes | Membres | Messages hors ligne | Fichiers |
|---|---|---|---|---|---|---|
| `free` | 25 Mo | 100 Mo | 3 | 10 | 7 jours | 7 jours |
| `pro` | 2 Go | 10 Go | 999 | 100 | 3650 jours | 30 jours |

## 8. Sauvegarde et restauration

```bash
# sauvegarde (application arrêtée de préférence)
tar czf ~/ollchat-backup-$(date +%F).tar.gz -C /home/UTILISATEUR/ollchat-data .
```

À sauvegarder : `relay.json` **et** le dossier `files/` (les morceaux `.bin` des
fichiers). Restauration : remettre les deux au même endroit, redémarrer l'application.

Les écritures JSON sont atomiques (`relay.json.tmp-*` → renommage), donc une coupure
pendant une mutation ne corrompt pas la base. En cas de fichier temporaire résiduel
`relay.json.tmp-*`, il peut être supprimé application arrêtée.

## 9. Mettre à jour le code

1. Remplacer `app.js`, `package.json` et `src/` dans `/home/UTILISATEUR/ollchat-relay/`
   (ne pas toucher au dossier de données).
2. cPanel → **Setup Node.js App** → **Restart**.
3. Vérifier `https://relay.exemple.fr/health` (`version` attendue).

Aucun `npm install` n'est nécessaire (zéro dépendance).

## 10. Dépannage

| Symptôme | Cause probable | Correctif |
|---|---|---|
| `503 Service Unavailable` | App Passenger non démarrée / crash | Consulter le journal cPanel / `relay.log` ; lancer `node app.js --self-test` en Terminal cPanel pour valider le code |
| `npm install` échoue ou `node-gyp` | Rien à installer ici | Ne lancez pas `npm install` : le projet n'a aucune dépendance |
| `/health` répond 404 | URL / sous-chemin différent | Tester `/health` et `/<sous-chemin>/health` ; vérifier l'Application URL cPanel |
| WebSocket échoue mais `/health` OK | Proxy / pare-feu / TLS | Tester `wss://` (pas `ws://`) ; activer WebSocket côté Cloudflare ; vérifier que le domaine a bien AutoSSL |
| `EACCES` sur `OLLCHAT_DB` | Dossier de données non inscriptible | Utiliser `/home/UTILISATEUR/ollchat-data/relay.json` (dossier personnel) |
| `EADDRINUSE` | Second processus manuel | Ne pas lancer `node app.js` à la main quand Passenger tourne ; redémarrer via cPanel |
| Modifications de plan perdues | CLI lancée pendant que l'app tourne | Arrêter l'app, relancer `--set-plan`, redémarrer |
| Connexions qui tombent après ~60 s | Proxy qui coupe les sockets inactifs | Le heartbeat 20 s doit suffire ; vérifier qu'aucun pare-feu / proxy ne bloque les trames ping WS |
| Compte bloqué / trop de requêtes | Rate limit 180 req/30 s (burst 180, recharge 30/s) | Attendre quelques secondes ; comportement identique au relais Python |

## 11. Sécurité

- Le relais ne voit jamais le contenu : messages, groupes et fichiers sont chiffrés
  côté client (AES-256-GCM), le serveur ne stocke que des enveloppes opaques.
- Mots de passe : scrypt N=16384 r=8 p=1 (64 Mio max), sel 16 octets, jamais stockés
  en clair ; jetons de session stockés en SHA-256, TTL 30 jours.
- TLS : fourni par o2switch (AutoSSL) sur le domaine ; le client doit utiliser `wss://`.
- Ne rendez jamais `relay.json` ou `files/` accessibles via HTTP : gardez les données
  hors `public_html` et pointez `OLLCHAT_DB` vers un dossier privé.
- `OLLCHAT_DEBUG=1` facilite le diagnostic mais journalise les piles d'erreurs ;
  laissez-le vide en production.
