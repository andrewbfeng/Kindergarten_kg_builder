"""Render and maintain one isolated DEMO installation. No remote shell or Git access."""
import argparse
import fcntl
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time

from flask import Flask
import psycopg
from psycopg.conninfo import make_conninfo

HERE = Path(__file__).resolve().parent
FILES = ("builder/index.html", "web/login.html", "db/schema.sql", "ontology/ontology.json",
         "scripts/kg.py", "scripts/webapp.py", "scripts/search_service.py")


def validate(c):
    sample = json.loads((HERE / "example.json").read_text())
    if c.keys() != sample.keys():
        raise ValueError("Missing or unknown settings")
    for key, default in sample.items():
        value = c[key]
        if type(default) is int:
            valid = type(value) is int and 0 < value <= 65535
        else:
            pattern = r"/[a-zA-Z0-9_./-]+" if default.startswith("/") else r"[a-zA-Z0-9_][a-zA-Z0-9_-]*"
            if key == "site":
                pattern = r"[a-zA-Z0-9][a-zA-Z0-9.-]*"
            if key == "cluster_id":
                pattern = r"[0-9]+"
            valid = isinstance(value, str) and re.fullmatch(pattern, value) and ".." not in value
        if not valid:
            raise ValueError("Invalid setting: " + key)
    for keys in (("web_unit", "search_unit", "live_unit"), ("database", "live_database"),
                 ("db_port", "live_db_port", "demo_port", "web_port", "http_port", "https_port"),
                 ("owner", "reader")):
        if len({c[k] for k in keys}) != len(keys):
            raise ValueError("DEMO and live settings must be distinct")


def render(c, output):
    validate(c)
    output.mkdir(parents=True, exist_ok=True)
    for source, name in (("site.nginx", "demo.conf"), ("web.service", c["web_unit"] + ".service"),
                         ("search.service", c["search_unit"] + ".service")):
        template = (HERE / source).read_text()
        if source.endswith(".service"):
            template = template.replace("@common@", (HERE / "common.inc").read_text().rstrip())
        text = re.sub(r"@(\w+)@", lambda m: str(c[m[1]]), template)
        (output / name).write_text(text)


def credential(c, name):
    value = (Path(c["credentials_dir"]) / name).read_text().rstrip("\n")
    if not value:
        raise ValueError("Missing credential")
    return value


def owner_connection(c):
    validate(c)
    if int(c["cluster_id"]) == 0:
        raise ValueError("Pin the independent DEMO cluster first")
    params = dict(host="127.0.0.1", port=c["db_port"], dbname=c["database"], user=c["owner"],
                  password=credential(c, "owner"), connect_timeout=5)
    with psycopg.connect(**params) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        identity = conn.execute("""
            SELECT current_database(), current_user, system_identifier::text,
                   NOT EXISTS (SELECT FROM pg_database WHERE datname = %s),
                   pg_get_userbyid(datdba) = current_user AND NOT EXISTS (
                       SELECT FROM pg_class WHERE oid = to_regclass('public.kg_node')
                       AND pg_get_userbyid(relowner) <> current_user)
            FROM pg_control_system(), pg_database WHERE datname = current_database()
        """, (c["live_database"],)).fetchone()
        if identity != (c["database"], c["owner"], c["cluster_id"], True, True):
            raise RuntimeError("Wrong cluster, database or owner")
    return params


def initialize(c, release):
    dsn = make_conninfo(**owner_connection(c), options="-c lock_timeout=5000 -c statement_timeout=30000")
    subprocess.run([c["web_venv"] + "/bin/python", "-B", "scripts/kg.py", "init"],
                   cwd=release, env={"KG_DSN": dsn, "LANG": "C.UTF-8"},
                   check=True, capture_output=True, timeout=60)


def bootstrap(c, name):
    target = release(c, name)
    with psycopg.connect(**owner_connection(c)) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        if conn.execute("SELECT EXISTS (SELECT FROM pg_tables WHERE schemaname = 'public')").fetchone()[0]:
            raise RuntimeError("Use deploy for an existing database")
    initialize(c, target)


def manifest(directory):
    lines = []
    for name in ("database.dump", "program.tar"):
        with (directory / name).open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        lines.append(f"{digest}  {name}\n")
    return "".join(lines)


def verify(directory):
    if manifest(directory) != (directory / "SHA256SUMS").read_text():
        raise RuntimeError("Backup checksum mismatch")


def backup(c):
    params = owner_connection(c)
    env = {"PG" + ("DATABASE" if k == "dbname" else k.upper()): str(v) for k, v in params.items()}
    root = Path(c["backup_dir"])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    output = Path(tempfile.mkdtemp(dir=root, prefix="demo-"))
    dump = output / "database.dump"
    with dump.open("wb") as stream:
        subprocess.run([c["pg_bin"] + "/pg_dump", "-Fc"], env=env, stdout=stream,
                       stderr=subprocess.PIPE, check=True)
    with dump.open("rb") as stream:
        subprocess.run([c["pg_bin"] + "/pg_restore", "-f", "/dev/null"], stdin=stream,
                       capture_output=True, check=True)
    current = (Path(c["root"]) / "current").resolve(strict=True)
    with tarfile.open(output / "program.tar", "w") as archive:
        for name in FILES:
            path = current / name
            if path.resolve() != path or not path.is_file():
                raise ValueError("Invalid program file")
            archive.add(path, arcname=name)
    with tarfile.open(output / "program.tar") as archive:
        for name in FILES:
            if archive.extractfile(name).read() != (current / name).read_bytes():
                raise RuntimeError("Program backup mismatch")
    (output / "SHA256SUMS").write_text(manifest(output))
    verify(output)
    return output


def probe(c):
    """Probe loopback only. No login requests, account codes or graph writes."""
    app = Flask(__name__)
    app.secret_key = credential(c, "signer")
    signer = app.session_interface.get_signing_serializer(app)
    stamp = hashlib.sha256(credential(c, "stamp").encode()).hexdigest()
    cookie = signer.dumps(dict(account="DEMO", stamp=stamp))

    def check(path, status, *, authenticated=True, route=None, body=None):
        headers = {"Cookie": "session=" + cookie, "X-KG-Account": "DEMO"} if authenticated else {}
        if body:
            headers["Content-Type"] = "application/json"
        conn = HTTPConnection("127.0.0.1", c["demo_port"], timeout=5)
        try:
            conn.request("POST" if body else "GET", path, headers=headers, body=body)
            response = conn.getresponse()
            if response.status != status or route and response.getheader("X-KG-Route") != route:
                raise RuntimeError("Unexpected DEMO response at " + path)
            return response.read()
        finally:
            conn.close()

    check("/", 403, authenticated=False)
    check("/_kg_route", 204, authenticated=False, route="legacy")
    check("/_kg_route", 204, route="demo")
    if b'data-account="DEMO" data-search="true"' not in check("/", 200):
        raise RuntimeError("Wrong DEMO page or search mode")
    check("/api/graph", 200)
    start = time.monotonic()
    result = json.loads(check("/api/search", 200, body=json.dumps({"q": "活动"})))
    if result.get("available") is not True or not isinstance(result.get("ids"), list):
        raise RuntimeError("DEMO search unavailable")
    print(f"DEMO search {round((time.monotonic() - start) * 1000)} ms")


def fingerprint(c):
    digest = hashlib.sha256()
    with psycopg.connect(**owner_connection(c)) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for table in ("kg_node", "kg_edge", "kg_chunk"):
            with cur.copy(f"COPY (SELECT * FROM {table} ORDER BY 1) TO STDOUT") as rows:
                for block in rows:
                    digest.update(block)
    return digest.hexdigest()


def check_model(c, expected, proc=Path("/proc")):
    found = set()
    model = str(Path(c["model_dir"]).resolve()) + "/"
    for maps in proc.glob("[0-9]*/maps"):
        try:
            with maps.open(errors="replace") as rows:
                if any(model in row and ".safetensors" in row for row in rows):
                    found.add(maps.parent.name)
        except (FileNotFoundError, ProcessLookupError):
            continue
    if found != ({expected} if expected else set()):
        raise RuntimeError("Unexpected model processes")


def healthy(c):
    deadline = time.monotonic() + c["health_timeout"]
    while True:
        try:
            probe(c)
            break
        except (OSError, RuntimeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    subprocess.run(["systemctl", "is-active", c["web_unit"], c["search_unit"]], check=True, timeout=10)
    pid = subprocess.check_output(["systemctl", "show", c["search_unit"], "-p", "MainPID", "--value"],
                                  text=True, timeout=10).strip()
    check_model(c, pid)
    subprocess.run(["systemctl", "show", c["web_unit"], c["search_unit"], "-p", "Id", "-p",
                    "MainPID", "-p", "NRestarts", "-p", "MemoryCurrent", "-p", "MemoryPeak"],
                   check=True, timeout=10)


def release(c, name):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid release name")
    path = Path(c["root"]) / "releases" / name
    for item in FILES:
        file = path / item
        if file.resolve() != file or not file.is_file():
            raise ValueError("Invalid release file")
    return path


def switch(c, target):
    web, search = c["web_unit"], c["search_unit"]
    subprocess.run(["systemctl", "stop", web, search], check=True, timeout=120)
    check_model(c, None)
    initialize(c, target)
    current = Path(c["root"]) / "current"
    staging = current.with_name(".next")
    staging.unlink(missing_ok=True)
    staging.symlink_to(target)
    staging.replace(current)
    subprocess.run(["systemctl", "start", search, web], check=True, timeout=120)


def pending(c):
    return Path(c["backup_dir"]) / "pending.json"


def rollback(c, token=None):
    path = pending(c)
    if not path.exists():
        return
    state = json.loads(path.read_text())
    if token and state["token"] != token:
        return  # timer from an older deployment
    switch(c, release(c, state["old"]))
    healthy(c)
    path.unlink()
    print("Restored previous DEMO release")


def deploy(c, name):
    path = pending(c)
    if path.exists():
        raise RuntimeError("A DEMO release is awaiting acceptance")
    current = Path(c["root"]) / "current"
    old = release(c, current.resolve().name)
    new = release(c, name)
    if not current.is_symlink() or current.resolve() != old or new == old:
        raise ValueError("Expected a different release and a valid current symlink")
    if (old / "db/schema.sql").read_bytes() != (new / "db/schema.sql").read_bytes():
        raise ValueError("Schema changes require a reviewed migration")
    folder = backup(c)
    print("Verified backup", folder)
    before = fingerprint(c)
    config = folder / "settings.json"
    config.write_text(json.dumps(c))
    state = dict(token=folder.name, old=old.name, new=name, expires=time.time() + c["rollback_seconds"])
    marker = folder / "state.json"
    marker.write_text(json.dumps(state))
    subprocess.run(["systemd-run", "--unit=" + folder.name, "--timer-property=AccuracySec=1s",
                    f"--on-active={c['rollback_seconds']}s",
                    sys.executable, str(HERE / "demo_ops.py"), str(config), "rollback", folder.name],
                   check=True, timeout=15)
    os.link(marker, path)
    try:
        switch(c, new)
        if fingerprint(c) != before:
            raise RuntimeError("Graph changed during upgrade")
        healthy(c)
    except Exception:
        rollback(c, folder.name)
        raise
    print("Pending manual acceptance. Automatic rollback is armed.")


def accept(c):
    path = pending(c)
    state = json.loads(path.read_text())
    if (Path(c["root"]) / "current").resolve() != release(c, state["new"]):
        raise RuntimeError("Release changed during acceptance")
    timer = state["token"] + ".timer"
    try:
        healthy(c)
        subprocess.run(["systemctl", "is-active", timer], check=True, timeout=10)
        if time.time() >= state["expires"]:
            raise RuntimeError("Acceptance window expired")
        subprocess.run(["systemctl", "stop", timer], check=True, timeout=15)
        path.unlink()
    except Exception:
        rollback(c, state["token"])
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("render").add_argument("output", type=Path)
    commands.add_parser("verify").add_argument("folder", type=Path)
    commands.add_parser("deploy").add_argument("release")
    commands.add_parser("init").add_argument("release")
    commands.add_parser("rollback").add_argument("token", nargs="?")
    for name in ("backup", "health", "accept"):
        commands.add_parser(name)
    args = parser.parse_args(argv)
    try:
        c = json.loads(args.config.read_text())
        validate(c)
        if args.action == "render":
            render(c, args.output)
        elif args.action == "verify":
            verify(args.folder)
        else:
            root = Path(c["backup_dir"])
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (root / ".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if args.action == "deploy":
                    deploy(c, args.release)
                elif args.action == "init":
                    bootstrap(c, args.release)
                elif args.action == "backup":
                    print("Verified backup", backup(c))
                elif args.action == "rollback":
                    rollback(c, args.token)
                elif args.action == "health":
                    healthy(c)
                else:
                    accept(c)
        return 0
    except Exception as exc:
        # libpq and subprocess diagnostics may include private connection details.
        print(f"{args.action} failed ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
