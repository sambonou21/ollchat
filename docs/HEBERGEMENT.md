# Héberger le relais OllChat

Le relais est un serveur WebSocket asyncio + SQLite. Il authentifie les comptes,
stocke les enveloppes chiffrées en attente, applique les quotas et livre les
événements. Il ne peut ni lire les messages, ni déchiffrer les fichiers : côté
client tout est scellé en AES-256-GCM (mode B hybride).

## Option A — VPS Linux (systemd)

Prérequis : Python 3.11+ (3.15 recommandé côté dev), un nom de domaine (ex.
`relay.ollchat.fr`) et un reverse proxy TLS (Caddy ou Nginx) pour exposer `wss://`.

```bash
sudo mkdir -p /opt/ollchat-relay /var/lib/ollchat
sudo cp relay/server.py relay/__init__.py protocol.py crypto_core.py /opt/ollchat-relay/
# place les fichiers a plat dans /opt/ollchat-relay/relay/ ou adapte le chemin :
sudo mkdir -p /opt/ollchat-relay/relay
sudo cp relay/server.py relay/__init__.py /opt/ollchat-relay/relay/
sudo cp protocol.py crypto_core.py /opt/ollchat-relay/
sudo python3 -m venv /opt/ollchat-relay/.venv
sudo /opt/ollchat-relay/.venv/bin/pip install -r relay/requirements.txt
```

Service systemd `/etc/systemd/system/ollchat-relay.service` :

```ini
[Unit]
Description=OllChat Relay
After=network.target

[Service]
WorkingDirectory=/opt/ollchat-relay
ExecStart=/opt/ollchat-relay/.venv/bin/python relay/server.py --host 127.0.0.1 --port 8787 --db /var/lib/ollchat/relay.db
Restart=always
RestartSec=3
User=ollchat
NoNewPrivileges=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
```

Caddy (`/etc/caddy/Caddyfile`) pour le TLS automatique :

```
relay.ollchat.fr {
    reverse_proxy 127.0.0.1:8787
}
```

Puis `sudo systemctl enable --now ollchat-relay` et `sudo systemctl reload caddy`.
Les clients se connectent ensuite sur `wss://relay.ollchat.fr`.

## Option B — Docker / Docker Compose

Depuis la racine du dépôt :

```bash
docker compose up -d --build
docker compose logs -f relay
```

Le port `8787` est publié sur l'hôte et la base vit dans `./data/relay.db`.
Mets un reverse proxy TLS devant pour du `wss://` public.

## Exploitation

```bash
# statistiques (comptes, messages, fichiers, stockage)
python relay/server.py --db /var/lib/ollchat/relay.db --stats

# passer un compte en Pro à vie
python relay/server.py --db /var/lib/ollchat/relay.db --set-plan alice pro

# auto-test complet du relais (integrite, quota, purge, chiffrement)
python relay/server.py --self-test rapport.txt
```

## Sauvegarde

Toute la donnée tient dans le fichier SQLite `relay.db` (+ `-wal` / `-shm`).
Sauvegarde à chaud : `sqlite3 relay.db ".backup '/backup/relay-$(date +%F).db'"`.
Les enveloppes stockées restent illisibles sans les clés des clients.

## Reverse proxy Nginx (équivalent Caddy)

```nginx
server {
    listen 443 ssl http2;
    server_name relay.ollchat.fr;
    ssl_certificate     /etc/letsencrypt/live/relay.ollchat.fr/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/relay.ollchat.fr/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 3600s;
    }
}
```
