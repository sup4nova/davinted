# Déploiement : Docker Compose sur un LXC Proxmox

Un seul LXC Debian 12 fait tourner toute la pile. Seul Caddy publie un port.

## 1. Créer le conteneur LXC (Proxmox)

- Template Debian 12, **non privilégié**, 2 vCPU, 2 Go de RAM, 16 Go de disque (+ de la place pour `data/` : photos dérivées et sauvegardes).
- Options → **Features** : cocher `nesting` (et `keyctl`), requis par Docker dans un LXC non privilégié.
- Réseau : IP fixe sur ton LAN. Ne l'expose pas sur Internet ; accède-y par VPN (WireGuard/Tailscale) ou LAN.

## 2. Installer Docker

```bash
apt update && apt install -y ca-certificates curl git
curl -fsSL https://get.docker.com | sh
```

## 3. Récupérer le projet

```bash
git clone git@github.com:sup4nova/davinted.git /opt/autolister && cd /opt/autolister
git checkout autolister
cp .env.example .env
cp config.example.yaml config.yaml
mkdir -p inbox done data/session
chown -R 1000:1000 inbox done data     # l'utilisateur du conteneur Core a l'uid 1000
```

## 4. Configurer

`.env` (jamais commité) :

| Variable | Valeur |
|---|---|
| `POSTGRES_PASSWORD` | mot de passe long aléatoire |
| `CORE_API_TOKEN` | `openssl rand -hex 32` |
| `CLAUDE_CODE_OAUTH_TOKEN` | résultat de `claude setup-token` (sur ton PC) |
| `STUDIO_USER`, `STUDIO_PASSWORD_HASH` | `docker run --rm caddy caddy hash-password` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optionnel, pour les alertes Sourcing |

`config.yaml` : mets des chemins absolus de conteneur : `paths.inbox: /inbox`, `paths.done: /done`, `paths.data: /data`, et `llm.claude_cli.path: claude`.

Session Vinted : sur ton PC, `vinted login --wizard --domain fr`, copie `session.json` vers `data/session/session.json`, puis **n'utilise plus cette session sur le PC** (la rotation du jeton la révoquerait). Une seule session, un seul programme : le worker.

## 5. Démarrer

```bash
docker compose -f deploy/compose.yml up -d --build
docker compose -f deploy/compose.yml logs -f core-worker
```

Le service `migrate` applique les migrations SQL puis s'arrête ; `core-api` et `core-worker` attendent sa réussite. **Ne lance jamais plus d'un `core-worker`.**

Studio : `http://<ip-du-lxc>:8080` si `STUDIO_BIND=0.0.0.0`, sinon via tunnel. Identifiants = ceux du `.env`.

## 6. Photos

Dépose un dossier par article dans `inbox/` (ou un dossier `vrac*` pour une pile de photos de plusieurs articles). Partage `inbox/` en Samba/Syncthing/SFTP si tu veux l'alimenter depuis le téléphone ou le PC.

## 7. Sauvegardes

- Base : `docker compose -f deploy/compose.yml exec -T postgres pg_dump -U autolister autolister | gzip > backup-$(date +%F).sql.gz` (planifie-le avec cron, copie hors du LXC).
- `data/` (photos dérivées, session, `learnings.md`) : snapshot Proxmox ou rsync.

## 8. Mise à jour

```bash
git pull && docker compose -f deploy/compose.yml up -d --build
```

Les migrations sont versionnées et vérifiées par checksum : une migration déjà appliquée ne se modifie jamais.

## Dépannage

| Symptôme | Piste |
|---|---|
| Docker refuse de démarrer dans le LXC | `nesting`/`keyctl` non cochés |
| `Permission denied` sur `/data` | `chown -R 1000:1000 data inbox done` |
| Studio 401 | mauvais identifiant/hachage Caddy (échapper `$` en `$$` dans `.env`) |
| Worker en pause, `403/429` dans les logs | Vinted a limité : le worker s'arrête au premier refus, ne relance pas, attends |
| `claude` non authentifié | `CLAUDE_CODE_OAUTH_TOKEN` absent ou expiré |
