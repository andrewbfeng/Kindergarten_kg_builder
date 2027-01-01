"""School-operated backup service. The website has no access to this directory or its keys."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socketserver
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import tempfile
import time

from cryptography.fernet import Fernet
import psycopg
import pyrage
import portable


def check_source(db, scope):
    portable.preflight(db, scope)
    if db.execute("""
        SELECT 1 FROM pg_roles WHERE rolname=current_user AND
            (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
             OR has_schema_privilege('public','CREATE'))
        UNION ALL
        SELECT 1 FROM pg_tables WHERE schemaname='public' AND left(tablename,3)='kg_' AND
            (has_any_column_privilege(format('public.%I',tablename),'INSERT,UPDATE')
             OR has_table_privilege(format('public.%I',tablename),'TRUNCATE,DELETE'))
        UNION ALL
        SELECT 1 WHERE has_any_column_privilege('public.kg_mcp_token','SELECT')
                    OR has_any_column_privilege('public.kg_agent_client','SELECT')
    """).fetchone():
        raise ValueError("Dedicated reader required")
    if db.execute("SELECT scope FROM public.kg_ai_binding").fetchall() != [(scope,)]:
        raise ValueError("Wrong source")


def digest(folder):
    result = hashlib.sha256()
    for name in ("data.kgb", "key.age", "summary.json"):
        with (folder / name).open("rb") as stream:
            result.update(hashlib.file_digest(stream, "sha256").digest())
    return result.hexdigest()


def create(root, dsn, scope, recipient):
    public = pyrage.x25519.Recipient.from_str(recipient)
    key = Fernet.generate_key()
    ref = secrets.token_hex(16)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        folder = Path(temp)
        doc = portable.backup(dsn, scope, folder / "data.kgb", key)
        with portable.create_private(folder / "key.age") as file:
            file.write(pyrage.encrypt(key, [public]))
        counts = doc["counts"]
        metadata = dict(id=ref, scope=scope, captured=doc["captured"], schema=doc["schema"],
                        model=doc["model"], nodes=counts["kg_node"], edges=counts["kg_edge"],
                        versions=counts.get("kg_graph_version", 0), drafts=counts["kg_mcp_draft"],
                        references=doc["external_reference_fields"], model_key=doc["model_key_required"])
        (folder / "summary.json").write_text(json.dumps(metadata))
        metadata["digest"] = digest(folder)
        (folder / "sha256").write_text(metadata["digest"])
        folder.rename(root / ref)
    return metadata


def verify(folder, scope):
    checksum = digest(folder)
    if checksum != (folder / "sha256").read_text():
        raise ValueError("Damaged backup")
    doc = json.loads((folder / "summary.json").read_bytes())
    if (doc["scope"] != scope or doc["id"] != folder.name
            or doc["schema"] != portable.schema_version()):
        raise ValueError("Wrong environment or release")
    return dict(doc, digest=checksum)


def drill(folder, dest, scope, identity):
    if not dest.strip():
        raise ValueError("Missing drill target")
    start = time.monotonic()
    report = verify(folder, scope)
    key = pyrage.decrypt((folder / "key.age").read_bytes(), [identity])
    portable.restore(dest, scope, folder / "data.kgb", key)
    return dict(scope=scope, id=report["id"], digest=report["digest"],
                completed=int(time.time()), seconds=int(time.monotonic() - start))


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(json.dumps(data).encode())
        file.flush()
        os.fsync(file.fileno())
    os.replace(file.name, path)


def record(root, scope, receipt):
    """Only the operator can attest to a completed restore, never the Web socket."""
    ref = receipt["id"]
    if not re.fullmatch("[0-9a-f]{32}", ref) or receipt["scope"] != scope:
        raise ValueError("Wrong backup")
    report = verify(root / ref, scope)
    now = int(time.time())
    if (report["digest"] != receipt["digest"]
            or any(type(receipt[k]) is not int or not 0 <= receipt[k] <= now for k in ("completed", "seconds"))
            or receipt["completed"] < int(datetime.fromisoformat(report["captured"]).timestamp())):
        raise ValueError("Invalid receipt")
    save(root / "drill.json", {k: receipt[k] for k in ("scope", "id", "digest", "completed", "seconds")})


class Jobs:
    """One server handles requests sequentially. Only the background job touches archives."""
    def __init__(self, root, dsn, scope, recipient):
        if (scope not in ("demo", "live") or root.resolve() != root or not root.is_dir()
                or root.stat().st_mode & 0o077 or root.stat().st_uid != os.geteuid()):
            raise ValueError("Private storage required")
        pyrage.x25519.Recipient.from_str(recipient)
        self.root, self.dsn, self.scope, self.recipient = root, dsn, scope, recipient
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.job = None
        self.path = root / "status.json"
        state = self.read()
        if state["running"]:
            if state["running"] == "verify" and state["latest"]:
                state["latest"]["verified"] = None
            save(self.path, dict(state, failed=state["running"], running=None))

    def read(self):
        if not self.path.exists():
            return dict(scope=self.scope, running=None, latest=None, failed=None, last_create=0)
        state = json.loads(self.path.read_bytes())
        if state["scope"] != self.scope:
            raise ValueError("Wrong storage")
        return state

    def handle(self, scope, action, ref=None):
        state = self.read()
        if (self.scope != scope or action not in ("status", "create", "verify")
                or (ref is not None and action != "verify")):
            raise ValueError("Unsupported request")
        if action != "status":
            if state["running"] or (self.job and not self.job.done()):
                raise ValueError("Busy")
            if action == "verify":
                if not state["latest"] or ref != state["latest"]["id"]:
                    raise ValueError("Refresh required")
            else:
                now = int(time.time())
                if now - state["last_create"] < 300 or sum(p.is_dir() for p in self.root.iterdir()) >= 20:
                    raise ValueError("Backup limit")
                state["last_create"] = now
            state.update(running=action, failed=None)
            save(self.path, state)
            self.job = self.pool.submit(self.run, state.copy())
        latest = state["latest"]
        if latest:
            latest = {k: latest[k] for k in ("id", "captured", "nodes", "edges", "drafts", "versions",
                                             "model_key", "references", "verified")}
            latest["rebuild"] = state["latest"]["model"] != portable.model_id()
            latest["compatible"] = state["latest"]["schema"] == portable.schema_version()
        path = self.root / "drill.json"
        receipt = json.loads(path.read_bytes()) if path.exists() else None
        if receipt and receipt["scope"] != scope:
            raise ValueError("Wrong receipt")
        drill = receipt and {k: receipt[k] for k in ("id", "completed", "seconds")}
        return dict(scope=scope, latest=latest, drill=drill, running=state["running"], failed=state["failed"])

    def run(self, state):
        action = state["running"]
        try:
            if action == "create":
                report = create(self.root, self.dsn, self.scope, self.recipient)
            else:
                report = verify(self.root / state["latest"]["id"], self.scope)
                if report["digest"] != state["latest"]["digest"]:
                    raise ValueError("Archive replaced")
            state["latest"] = dict(report, verified=int(time.time()))
        except Exception:
            # Driver diagnostics can contain credentials or graph data.
            state["failed"] = action
            if action == "verify":
                state["latest"]["verified"] = None
        save(self.path, dict(state, running=None))


def server(path, jobs):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(2)
            try:
                scope, action, ref = json.loads(self.rfile.readline(256))
                if scope != jobs.scope:
                    raise RuntimeError("Wrong environment")
                reply = jobs.handle(scope, action, ref)
            except ValueError:
                reply = {"error":"refused"}
            except Exception:
                reply = {"error":"unavailable"}
            self.wfile.write(json.dumps(reply).encode() + b"\n")

    return socketserver.UnixStreamServer(path, Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("serve", "drill", "record"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--folder", type=Path, required=True)
        cmd.add_argument("--scope", choices=("live", "demo"), required=True)
        if action == "drill":
            cmd.add_argument("--id", required=True)
        if action == "serve":
            cmd.add_argument("--socket", type=Path, required=True)
    args = parser.parse_args()
    if (portable.ROOT / "VERSION.json").exists():
        portable.verify_release()
    root, scope = args.folder, args.scope
    if args.action == "record":
        record(root, scope, json.load(sys.stdin))
        return
    if args.action == "drill":
        if not re.fullmatch("[0-9a-f]{32}", args.id) or sys.stdin.isatty():
            raise ValueError("Expected an archive ID and private input stream")
        secret, = [line.strip() for line in sys.stdin if line.strip() and not line.startswith("#")]
        identity = pyrage.x25519.Identity.from_str(secret)
        print(json.dumps(drill(root / args.id, os.environ["KG_DRILL_DSN"], scope, identity)))
        return
    # A private runtime directory, traversable only by the dedicated Web group.
    path = args.socket
    if (not path.is_absolute() or path.parent.resolve() != path.parent
            or path.parent.stat().st_uid != os.geteuid() or path.parent.stat().st_mode & 0o027):
        raise ValueError("Unsafe socket directory")
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        dsn = os.environ["KG_PORTABLE_DSN"]
        if not dsn.strip():
            raise ValueError("Missing source")
        with psycopg.connect(dsn) as db:
            db.execute("SET TRANSACTION READ ONLY")
            check_source(db, scope)
        jobs = Jobs(root, dsn, scope, os.environ["KG_BACKUP_RECIPIENT"])
        if path.is_socket():
            path.unlink()
        with server(str(path), jobs) as worker:
            path.chmod(0o660)
            worker.serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except Exception:
        sys.exit("Backup operation failed. Check configuration, scope, archive, key and empty target.")
