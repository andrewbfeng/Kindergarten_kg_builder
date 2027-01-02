"""Owner-only, single-school PostgreSQL install and encrypted data transfer."""
import argparse
from datetime import datetime, timezone
import io
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import time

from cryptography.fernet import Fernet, InvalidToken
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import kg

# Fixed identifiers and transfer order. Never execute SQL from an archive.
TABLES = ("kg_node", "kg_edge", "kg_chunk", "kg_mcp_draft", "kg_ai_withheld",
          "kg_ai_access", "kg_ai_edge_access", "kg_ai_vector", "kg_model_settings")
HISTORY = ("kg_history_start", "kg_graph_version", "kg_undo_request")
TOKENS = ("kg_mcp_token", "kg_agent_client")
LIMIT = 64 * 1024**2
MODEL = "Qwen3-Embedding-0.6B/1024"


class TransferError(ValueError):
    """Only static, safe-to-display diagnostics belong here."""


def model_id():
    # Operator-supplied model/tokenizer contract. Only its digest leaves the host.
    return hashlib.sha256(os.environ.get("KG_PORTABLE_MODEL_ID", MODEL).encode()).hexdigest()


def schema_version():
    files = [ROOT / "ontology/ontology.json", *sorted((ROOT / "db").glob("*.sql"))]
    return hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()


def preflight(db, scope):
    if scope not in ("live", "demo"):
        raise TransferError("Expected live or demo")
    if db.info.server_version < 150000 or db.info.encoding != "utf-8":
        raise TransferError("PostgreSQL 15+ UTF8 required")
    db.execute("SET LOCAL search_path=public,pg_temp")
    db.execute("SET LOCAL TIME ZONE 'UTC'")
    db.execute("SET LOCAL DateStyle='ISO, YMD'")
    db.execute("SET LOCAL bytea_output='hex'")
    db.execute("SET LOCAL lock_timeout='5s'")
    if db.execute("""SELECT count(*) FROM pg_available_extensions
                     WHERE name IN ('vector','pg_trgm')""").fetchone()[0] != 2:
        raise TransferError("Install vector and pg_trgm first")


def initialize(db, scope):
    preflight(db, scope)
    if db.execute("""
        SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
        AND c.relkind IN ('r','p','m','v','f','S') LIMIT 1
    """).fetchone():
        raise TransferError("Receiving database must be empty")
    def run(name):
        db.execute((ROOT / "db" / (name + ".sql")).read_text(encoding="utf-8"))
    run("schema")
    run("curriculum")
    kg.register_ontology(db.cursor())
    run("ai_search")
    db.execute("INSERT INTO kg_ai_scope(scope) VALUES (%s)", (scope,))
    for name in ("ai_sharing", "ai_relationships", "mcp_tokens", "agent_clients",
                 "mcp_drafts", "mcp_revisions", "model_settings"):
        run(name)
    if (ROOT / "db/graph_history.sql").is_file():
        run("graph_history")


def install(dsn, scope):
    with psycopg.connect(dsn) as db:
        initialize(db, scope)
        return summary(snapshot(db, scope))


def snapshot(db, scope):
    for name in ("kg_ai_binding", "kg_model_settings"):
        if db.execute(f"SELECT scope FROM public.{name}").fetchall() != [(scope,)]:
            raise TransferError("Scope mismatch")
    tables = TABLES
    if db.execute("SELECT to_regclass('public.kg_history_start')").fetchone()[0]:
        if db.execute("SELECT scope FROM kg_history_start").fetchall() != [(scope,)]:
            raise TransferError("History scope mismatch")
        tables += HISTORY
    known = set(tables + TOKENS + ("kg_label", "kg_rel_type", "kg_ai_scope"))
    actual = {r[0] for r in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' AND left(tablename,3)='kg_'")}
    if actual != known:
        raise TransferError("Unsupported registry or missing tables")
    data, counts, columns = {}, {}, {}
    remaining = LIMIT
    for table in tables:
        columns[table] = [row[0] for row in db.execute("""
            SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0
            AND NOT attisdropped ORDER BY attnum
        """, ("public." + table,))]
        buf = bytearray()
        with db.cursor().copy(f"COPY (SELECT * FROM public.{table} ORDER BY 1) TO STDOUT") as stream:
            for row in stream:
                remaining -= len(row)
                if remaining < 0:
                    raise TransferError("Transfer exceeds the 64 MiB limit")
                buf.extend(row)
        data[table] = buf.decode()
        counts[table] = buf.count(b"\n")
    def digest(sql):
        return hashlib.sha256(json.dumps(db.execute(sql).fetchall(), sort_keys=True, default=str).encode()).hexdigest()
    checks = dict(labels=digest("SELECT * FROM kg_label ORDER BY label"),
                  relations=digest("SELECT * FROM kg_rel_type ORDER BY rel_type"),
                  shared=digest("SELECT id FROM kg_ai_current ORDER BY id"),
                  links=digest("SELECT id FROM kg_ai_link ORDER BY id"))
    references = db.execute("""
        SELECT count(*) FROM kg_node n CROSS JOIN LATERAL jsonb_each(n.props) f
        WHERE n.label='Activity' AND f.key IN ('photos','audio','videos','works')
          AND f.value <> '[]'::jsonb
    """).fetchone()[0]
    sealed = db.execute("SELECT sealed IS NOT NULL FROM kg_model_settings").fetchone()[0]
    release = ROOT / "VERSION.json"
    commit = json.loads(release.read_bytes())["commit"] if release.is_file() else None
    return dict(format=1, commit=commit, model_key_required=sealed, schema=schema_version(),
                scope=scope, model=model_id(), checks=checks,
                captured=datetime.now(timezone.utc).isoformat(), counts=counts, columns=columns,
                external_reference_fields=references, tables=data)


def summary(document):
    return {k: v for k, v in document.items() if k not in ("tables", "columns")}


def backup(dsn, scope, path, key):
    cipher = Fernet(key)
    with psycopg.connect(dsn) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        preflight(db, scope)
        document = snapshot(db, scope)
    raw = json.dumps(document, ensure_ascii=False).encode()
    if len(raw) > LIMIT:
        raise TransferError("Transfer exceeds the 64 MiB limit")
    encrypted = cipher.encrypt(raw)
    with create_private(path) as file:
        file.write(encrypted)
        file.flush()
        os.fsync(file.fileno())
    if read_backup(path, scope, key) != document:
        raise TransferError("Backup verification failed")
    return summary(document)


def read_backup(path, scope, key, *, rebuild=False):
    if path.stat().st_size > 2 * LIMIT:
        raise TransferError("Oversized archive")
    try:
        document = json.loads(Fernet(key).decrypt(path.read_bytes()))
    except InvalidToken:
        raise TransferError("Backup verification failed") from None
    if (document["format"] != 1 or document["schema"] != schema_version()
            or document["scope"] != scope or (not rebuild and document["model"] != model_id())
            or set(document["tables"]) not in (set(TABLES), set(TABLES + HISTORY))):
        raise TransferError("Version, model or scope mismatch")
    return document


def restore(dsn, scope, path, key, *, rebuild=False):
    document = read_backup(path, scope, key, rebuild=rebuild)
    with psycopg.connect(dsn) as db:
        initialize(db, scope)
        empty = snapshot(db, scope)
        tables = document["tables"]
        if any(document["columns"][t] != empty["columns"].get(t) for t in tables):
            raise TransferError("Incompatible database columns")
        for table in TABLES + HISTORY:
            if table not in tables:
                continue
            # Only replace rows generated by initialization and graph insert triggers
            # in this same, still uncommitted, empty database.
            if table in ("kg_ai_access", "kg_ai_edge_access", "kg_model_settings", "kg_history_start"):
                db.execute(f"DELETE FROM public.{table}")
            with db.cursor().copy(f"COPY public.{table} FROM STDIN") as stream:
                stream.write(tables[table].encode())
            if table in ("kg_chunk", "kg_mcp_draft", "kg_graph_version") and tables[table]:
                db.execute(f"SELECT setval(pg_get_serial_sequence('public.{table}', 'id'),max(id)) FROM public.{table}")
        result = snapshot(db, scope)
        if (result["checks"] != document["checks"] or any(result["tables"][t] != tables[t] for t in tables)
                or any(db.execute(f"SELECT 1 FROM public.{t} LIMIT 1").fetchone() for t in TOKENS)):
            raise TransferError("Verification failed, restore cancelled")
        if rebuild:
            db.execute("UPDATE kg_node SET embedding=NULL WHERE embedding IS NOT NULL")
            db.execute("UPDATE kg_chunk SET embedding=NULL WHERE embedding IS NOT NULL")
            db.execute("DELETE FROM kg_ai_vector")
            result = snapshot(db, scope)
            if result["checks"] != document["checks"]:
                raise TransferError("Reindex changed visibility")
        return dict(summary(result), reindex_required=rebuild)


def create_private(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def load_key(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise TransferError("Expected a private 0600 key file")
        key = file.read(128).strip()
        Fernet(key)
        return key


def package(path):
    """Only include tracked runtime files from an operator-reviewed Git commit."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL)

    commit = git("rev-parse", "HEAD").decode().strip()
    entries = git("ls-tree", "-rz", commit).split(b"\0")[:-1]
    files = {}
    allowed = {
        "scripts": {".py"}, "web": {".html"}, "db": {".sql"}, "docs": {".md", ".json"},
        "deploy": {".py", ".sh", ".service", ".timer", ".nginx", ".inc", ".in", ".json"},
        "sdk": {".py", ".toml", ".md"}
    }
    standalone = {"builder/index.html", "ontology/ontology.json", "README.md",
                  "requirements.txt", "requirements-web.txt", "requirements-mcp.txt",
                  "requirements-embed.txt", "docker-compose.yml"}
    with create_private(path) as file, tarfile.open(fileobj=file, mode="w:gz") as archive:
        def add(name, payload, mode=0o644):
            item = tarfile.TarInfo(name)
            item.size, item.mode = len(payload), mode
            archive.addfile(item, io.BytesIO(payload))
        for entry in entries:
            header, raw = entry.split(b"\t", 1)
            name = raw.decode()
            if name.startswith("deploy/") and name.endswith(".json") and not name.endswith("example.json"):
                continue
            if name not in standalone and Path(name).suffix not in allowed.get(name.split("/")[0], set()):
                continue
            if not header.startswith(b"100"):
                raise TransferError("Unexpected link in release")
            payload = git("cat-file", "blob", commit + ":" + name)
            files[name] = hashlib.sha256(payload).hexdigest()
            add(name, payload, 0o755 if header.startswith(b"100755") else 0o644)
        if not {"deploy/portable.py","docs/portable.md","ontology/ontology.json",
                "builder/index.html","scripts/kg.py","db/schema.sql"} <= files.keys():
            raise TransferError("Missing committed release files")
        add("VERSION.json", json.dumps(dict(commit=commit, files=files), sort_keys=True).encode())
    return dict(commit=commit, sha256=hashlib.sha256(path.read_bytes()).hexdigest(), files=len(files))


def verify_release():
    manifest = json.loads((ROOT / "VERSION.json").read_bytes())
    for name, expected in manifest["files"].items():
        path = ROOT / name
        if path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise TransferError("Release file mismatch")
    return {"commit": manifest["commit"], "files": len(manifest["files"])}


def grant(db, scope, web, mcp):
    """Provision two dedicated, otherwise unprivileged logins in the receiving DB."""
    preflight(db, scope)
    if db.execute("SELECT scope FROM kg_ai_binding").fetchall() != [(scope,)]:
        raise TransferError("Scope mismatch")
    roles = db.execute("""
        SELECT rolname FROM pg_roles r WHERE rolname=ANY(%s) AND rolcanlogin
        AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
        AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid)
        AND NOT has_table_privilege(rolname, 'public.kg_node', 'SELECT,INSERT,UPDATE,DELETE')
        AND NOT has_schema_privilege(rolname, 'public', 'CREATE')
    """, ([web, mcp],)).fetchall()
    if len(roles) != 2:
        raise TransferError("Provide two separate, new, unprivileged service roles")

    def allow(role, grants):
        for privilege in grants:
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(sql.Identifier(role)))

    for role in (web, mcp):
        db.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(db.info.dbname), sql.Identifier(role)))
        allow(role, ["USAGE ON SCHEMA public",
                     "SELECT ON public.kg_ai_binding, public.kg_mcp_editable"])
    allow(web, [
        "SELECT, INSERT, UPDATE, DELETE ON public.kg_node, public.kg_edge",
        "SELECT ON public.kg_rel_type, public.kg_ai_status, public.kg_ai_preview, public.kg_ai_edge_status",
        "EXECUTE ON FUNCTION public.kg_ai_share(text,text,jsonb), public.kg_ai_share_edges(text,text,jsonb)",
        "SELECT, INSERT, DELETE ON public.kg_agent_client",
        "SELECT(account,generation,suffix,created_at), INSERT(account,digest,suffix), "
        "UPDATE(digest,suffix,generation,created_at), DELETE ON public.kg_mcp_token",
        "SELECT(id,author,draft_id,graph,revision,status,updated_at), "
        "UPDATE(status,reviewer,decided_at) ON public.kg_mcp_draft",
    ])
    allow(mcp, [
        "SELECT ON public.kg_ai_current, public.kg_ai_link, public.kg_mcp_current_additions",
        "SELECT(account,digest) ON public.kg_mcp_token",
        "SELECT(account,id,access,digest,expires_at) ON public.kg_agent_client",
        "SELECT(id,author,draft_id,graph,revision,status), INSERT(author,draft_id,graph), "
        "UPDATE(graph,revision,updated_at) ON public.kg_mcp_draft",
    ])
    if db.execute("SELECT to_regclass('public.kg_history_start')").fetchone()[0]:
        allow(web, ["SELECT ON public.kg_history_start", "SELECT, INSERT ON public.kg_graph_version",
                    "SELECT, UPDATE(status,reviewer,decided) ON public.kg_undo_request",
                    "SELECT(node_id) ON public.kg_chunk"])
        allow(mcp, ["SELECT ON public.kg_version_summary"])
        for role in (web, mcp):
            allow(role, ["EXECUTE ON FUNCTION public.kg_request_undo(text,text,bigint)"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("package").add_argument("--file", type=Path, required=True)
    commands.add_parser("verify-release")
    commands.add_parser("keygen").add_argument("--key", type=Path, required=True)
    for action in ("install", "check", "grant", "backup", "verify", "restore"):
        command = commands.add_parser(action)
        command.add_argument("--scope", required=True, choices=("live","demo"))
        if action in ("restore", "verify"):
            command.add_argument("--rebuild-vectors", action="store_true")
        if action == "grant":
            command.add_argument("--web-role", required=True)
            command.add_argument("--mcp-role", required=True)
        if action in ("backup", "verify", "restore"):
            command.add_argument("--file", type=Path, required=True)
            command.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    started = time.monotonic()
    if args.action == "keygen":
        with create_private(args.key) as file:
            file.write(Fernet.generate_key())
        return {"created": True}
    if args.action == "package":
        return package(args.file)
    if args.action == "verify-release":
        return verify_release()
    if (ROOT / "VERSION.json").is_file():
        verify_release()
    if hasattr(args, "key"):
        key = load_key(args.key)
    if args.action == "verify":
        return summary(read_backup(args.file, args.scope, key, rebuild=args.rebuild_vectors))
    dsn = os.environ.get("KG_PORTABLE_DSN")
    if not dsn:
        raise TransferError("Set KG_PORTABLE_DSN to a dedicated database")
    if args.action == "check":
        with psycopg.connect(dsn) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            preflight(db, args.scope)
            report = summary(snapshot(db, args.scope))
    elif args.action == "grant":
        with psycopg.connect(dsn) as db:
            grant(db, args.scope, args.web_role, args.mcp_role)
            report = {"granted": True}
    elif args.action == "install":
        report = install(dsn, args.scope)
    elif args.action == "backup":
        report = backup(dsn, args.scope, args.file, key)
    else:
        report = restore(dsn, args.scope, args.file, key, rebuild=args.rebuild_vectors)
    return dict(report, elapsed_seconds=round(time.monotonic()-started, 2))


if __name__ == "__main__":
    try:
        print(json.dumps(main(), sort_keys=True))
    except FileExistsError:
        sys.exit("Destination already exists. Choose a new file.")
    except TransferError as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, TypeError, OSError, psycopg.Error, subprocess.CalledProcessError):
        # Never print a connection string, COPY diagnostic, key, or teaching content.
        sys.exit("Transfer failed. Check scope, version, key, archive, size and target database.")
