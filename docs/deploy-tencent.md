# Deploy the database on a Tencent Cloud Lighthouse server

This puts Postgres + pgvector on your own Lighthouse server (Ubuntu) with Docker.
The database listens on the server's `127.0.0.1` only. You reach it from your Mac
through an SSH tunnel, so port 5432 is never open to the internet.

Commands marked **Mac** run on your Mac. Commands marked **server** run on the
server after `ssh ubuntu@SERVER_IP` (replace `SERVER_IP` with its public IP).

## 1. Before you start

1. **Take a snapshot** in the Lighthouse console (Snapshots → Create). It lets you
   undo everything below.
2. Check what already runs on the server, so nothing else is disturbed:
   ```bash
   sudo ss -tlnp
   ```
   ```bash
   docker ps
   ```
   If something already listens on port 5432, stop here and decide what to do with it.
3. Keep children's personal data (names, photos, health details) out of the
   knowledge graph.

## 2. Get the code onto the server

**server**:
```bash
git clone https://github.com/andrewbfeng/Kindergarten_kg_builder.git
```
```bash
cd Kindergarten_kg_builder
```

If GitHub is slow from the server, copy the folder from your Mac instead (**Mac**):
```bash
scp -r ~/code/Kindergarten_kg_builder ubuntu@SERVER_IP:
```

## 3. Install Docker and the daily backup

**server**, in `Kindergarten_kg_builder`:
```bash
sudo ./deploy/setup.sh
```

It installs Docker (if missing), uses Tencent's Docker Hub mirror (only if
`/etc/docker/daemon.json` does not exist yet), and adds a daily backup at 03:30
in `/etc/cron.d/kg-backup`. It does not change other programs.

## 4. Set the password and start the database

**server**:
```bash
cp .env.example .env
```
```bash
chmod 600 .env
```
```bash
openssl rand -base64 24 | tr -d '/+='
```
Put the printed value in `.env` as `POSTGRES_PASSWORD=...` (for example with
`nano .env`), and keep a copy in your password manager. Then:
```bash
sudo ./deploy/up.sh
```
`up.sh` refuses to start with the example password or `kg`.

## 5. Firewall

In the Lighthouse console → Firewall, **do not** add a rule for port 5432. Only SSH
(22) needs to be open. Docker publishes the database on `127.0.0.1:5432` only, so
it is not reachable from outside even if a rule were added.

## 6. Create the tables and load a graph (from your Mac)

**Mac**, terminal 1 — open the tunnel and leave it running (local port 15432, so it
does not clash with a database on your Mac):
```bash
ssh -N -L 15432:127.0.0.1:5432 ubuntu@SERVER_IP
```

**Mac**, terminal 2, in the project folder (replace `PASSWORD`):
```bash
export KG_DSN='postgresql://kg:PASSWORD@localhost:15432/kg'
```
```bash
python3 scripts/kg.py init
```
```bash
python3 scripts/kg.py load ~/Downloads/kg-export.json
```

`load` takes the JSON file exported from the builder. Use `--replace` to replace
the graph already in the database.

## 7. Check it

**server**:
```bash
sudo ./deploy/status.sh
```
It shows the container, whether Postgres is ready, node and edge counts, and the
latest backups.

## 8. Semantic search on the server

**Server** (Ubuntu 24.04, Python 3.12), in the project folder as the user who owns
`.env`. Check `free -h` and `df -h .` first. On a 4 GB instance, run one command at
a time and leave room for Postgres and the OS. Long texts can use more memory.
Install CPU-only PyTorch first to avoid downloading GPU libraries.

```bash
sudo apt-get update
sudo apt-get install -y python3-venv
python3 -m venv .venv
.venv/bin/python -m pip install --index-url https://download.pytorch.org/whl/cpu 'torch>=2.6,<3'
.venv/bin/python -m pip install -r requirements-embed.txt
./deploy/kg.sh embed
./deploy/kg.sh search "帮助孩子午睡入睡"
```

`deploy/kg.sh` uses the password from the project's `.env` (plain, unquoted as in
`.env.example`) and connects to `127.0.0.1:5432`. Run `embed` after each import.
It exits when done. Search runs over SSH with no extra public port or background service.
See [model and incremental update details](development.md#semantic-search).

If the server cannot reach Hugging Face, run a search on your Mac first to cache
the pinned model. With the default Hugging Face cache location, copy it from your Mac:

```bash
tar -C ~/.cache/huggingface/hub -cf - models--Qwen--Qwen3-Embedding-0.6B | \
  ssh ubuntu@SERVER_IP 'mkdir -p ~/.cache/huggingface/hub && tar -C ~/.cache/huggingface/hub -xf -'
```

Then run `export HF_HUB_OFFLINE=1` in the server shell before `embed` or `search`.

## Backups and restore

Backups are in `/var/backups/kg/kg-YYYYmmdd-HHMMSS.sql.gz` and kept 14 days. Make
one now with `sudo ./deploy/backup.sh`. They are on the same server, so also copy
one to your Mac now and then (**Mac**; the folder is readable by root only, hence `sudo`):
```bash
ssh ubuntu@SERVER_IP 'sudo sh -c "cat \$(ls -t /var/backups/kg/kg-*.sql.gz | head -1)"' > ~/kg-backup-$(date +%F).sql.gz
```

To restore (this **replaces** the current database), **server**:
```bash
sudo docker compose exec -T db psql -U kg -d postgres -c 'DROP DATABASE kg' -c 'CREATE DATABASE kg'
```
```bash
gunzip -c /var/backups/kg/kg-YYYYmmdd-HHMMSS.sql.gz | sudo docker compose exec -T db psql -U kg -d kg
```

## Updating

**server**: `git pull`, then `sudo ./deploy/up.sh`. Data is kept in the Docker
volume `kgdata`.

## Option B: TencentDB for PostgreSQL instead

If you prefer a managed database instead of Docker on Lighthouse:

- Choose PostgreSQL 15 or 16, in the same region and VPC as the server.
- Check that pgvector is offered: `SELECT * FROM pg_available_extensions WHERE name = 'vector';`
  must return a row. `db/schema.sql` needs `vector` and `pg_trgm`.
- Use private-network access only; do not enable the public address.
- Set `KG_DSN` to the instance address and run `scripts/kg.py init` from the server
  (or through an SSH tunnel via the server).
- Backups are handled by TencentDB; `deploy/` is not needed.
