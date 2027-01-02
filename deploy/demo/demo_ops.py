"""Render and maintain one isolated DEMO installation. No remote shell or Git access."""
import argparse
import fcntl
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import socket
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


def program_files(root):
    # Older releases predate some Web imports. They must remain restorable.
    web = root / "scripts/webapp.py"
    if web.resolve() != web or not web.is_file():
        raise ValueError("Invalid webapp file")
    source = web.read_text()
    kg = root / "scripts/kg.py"
    if kg.resolve() != kg or not kg.is_file():
        raise ValueError("Invalid kg file")
    curriculum = "db/curriculum.sql" in kg.read_text()
    if (root / "manifest.json").is_file():
        from bundle import NAMES
        if not curriculum:
            NAMES = tuple(n for n in NAMES if n != "db/curriculum.sql")
        if "import graph_history" not in source:
            NAMES = tuple(n for n in NAMES if n != "scripts/graph_history.py")
        if "from model_settings import" not in source:
            return tuple(n for n in NAMES if n != "scripts/model_settings.py")
        return NAMES
    extra = ("scripts/graph_history.py",) if "import graph_history" in source else ()
    if curriculum:
        extra += ("db/curriculum.sql",)
    return FILES + extra + tuple(f"scripts/{module}.py" for module in ("reviews", "service_guard", "model_settings")
                         if f"from {module} import" in source)


def validate(c):
    sample = json.loads((HERE / "example.json").read_text())
    if "demo_index_unit" in c:
        sample.update(json.loads((HERE / "shared.example.json").read_text()))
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
    units = ("web_unit", "search_unit", "router_unit", "live_unit")
    if "demo_index_unit" in c:
        units += ("demo_index_unit", "live_index_unit")
        for key in units + ("live_user", "inference_group"):
            if c[key] == "root" or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]{0,30}", c[key]):
                raise ValueError("Expected simple unit and user names")
        runtimes = ("runtime_dir", "live_runtime", "encoder_runtime")
        for key in runtimes:
            filename = "encode.sock" if key == "encoder_runtime" else "query.sock"
            if len(f"/run/{c[key]}/{filename}") >= 108:
                raise ValueError("Unix socket path too long")
        for keys in (runtimes,
                     ("web_unit", "search_unit", "live_user", "inference_group"),
                     ("owner", "reader", "live_reader")):
            if len({c[k] for k in keys}) != len(keys):
                raise ValueError("Shared search roles and sockets must be distinct")
        if Path(c["live_password_file"]).is_relative_to(c["credentials_dir"]):
            raise ValueError("Keep live credentials outside the DEMO directory")
        if Path(c["search_root"]).is_relative_to(c["root"]):
            raise ValueError("Pin search code outside DEMO releases")
    for keys in (units, ("database", "live_database"),
                 ("db_port", "live_db_port", "demo_port", "router_port", "web_port", "http_port", "https_port"),
                 ("owner", "reader")):
        if len({c[k] for k in keys}) != len(keys):
            raise ValueError("DEMO and live settings must be distinct")


def render(c, output):
    validate(c)
    output.mkdir(parents=True, exist_ok=True)

    def emit(source, name, **extra):
        template = (HERE / source).read_text()
        if source.endswith(".service"):
            template = template.replace("@common@", (HERE / "common.inc").read_text().rstrip())
        values = {**c, **extra}
        text = re.sub(r"@(\w+)@", lambda m: str(values[m[1]]), template)
        (output / name).write_text(text)

    emit("site.nginx", "demo.conf")
    emit("web.service", c["web_unit"] + ".service")
    emit("router.service", c["router_unit"] + ".service")
    if "demo_index_unit" not in c:
        emit("search.service", c["search_unit"] + ".service")
        return
    emit("encoder.service", c["search_unit"] + ".service")
    emit("live-search.env.in", "live-search.env")
    emit("index.service", c["demo_index_unit"] + ".service", scope="demo", worker_user=c["web_unit"],
         db=c["database"], port=c["db_port"], role=c["reader"], query_runtime=c["runtime_dir"],
         password_file=c["credentials_dir"] + "/database")
    emit("index.service", c["live_index_unit"] + ".service", scope="live", worker_user=c["live_user"],
         db=c["live_database"], port=c["live_db_port"], role=c["live_reader"],
         query_runtime=c["live_runtime"], password_file=c["live_password_file"])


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
    files = program_files(current)
    with tarfile.open(output / "program.tar", "w") as archive:
        for name in files:
            path = current / name
            if path.resolve() != path or not path.is_file():
                raise ValueError("Invalid program file")
            archive.add(path, arcname=name)
    with tarfile.open(output / "program.tar") as archive:
        for name in files:
            if archive.extractfile(name).read() != (current / name).read_bytes():
                raise RuntimeError("Program backup mismatch")
    (output / "SHA256SUMS").write_text(manifest(output))
    verify(output)
    return output


def request_local(port, path, status, cookie=None, *, route=None, body=None):
    headers = {"Cookie": "session=" + cookie, "X-KG-Account": "DEMO"} if cookie else {}
    if body:
        headers["Content-Type"] = "application/json"
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST" if body else "GET", path, headers=headers, body=body)
        response = conn.getresponse()
        if response.status != status or route and response.getheader("X-KG-Route") != route:
            raise RuntimeError("Unexpected DEMO response at " + path)
        return response.read()
    finally:
        conn.close()


def check_routing(c):
    """Both the actual login issuer and the independent router must accept the same session."""
    app = Flask(__name__)
    app.secret_key = credential(c, "signer")
    signer = app.session_interface.get_signing_serializer(app)
    stamp = hashlib.sha256(credential(c, "stamp").encode()).hexdigest()
    cookie = signer.dumps(dict(account="DEMO", stamp=stamp))

    page = request_local(c["web_port"], "/", 200, cookie)
    if b'<body data-cloud="true" data-account="DEMO"' not in page:
        raise RuntimeError("Login service rejected DEMO session")
    request_local(c["router_port"], "/_kg_route", 204, cookie, route="demo")
    return cookie


def probe(c):
    """Probe loopback only. No login requests, account codes or graph writes."""
    cookie = check_routing(c)
    port = c["demo_port"]
    request_local(port, "/", 403)
    request_local(port, "/_kg_route", 204, route="legacy")
    request_local(port, "/_kg_route", 204, cookie, route="demo")
    if b'data-account="DEMO" data-search="true"' not in request_local(port, "/", 200, cookie):
        raise RuntimeError("Wrong DEMO page or search mode")
    request_local(port, "/api/graph", 200, cookie)
    start = time.monotonic()
    result = json.loads(request_local(port, "/api/search", 200, cookie, body=json.dumps({"q": "活动"})))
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
    # /proc maps the target blob of a cached symlink, often without any extension.
    weights = set()
    for file in Path(c["model_dir"]).glob("*.safetensors"):
        stat = file.stat()
        weights.add((os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino))
    if not weights:
        raise RuntimeError("No model weights found")

    def matches(row):
        fields = row.split(None, 5)
        if len(fields) < 6 or fields[4] == "0":
            return False
        major, minor = fields[3].split(":")
        return (int(major, 16), int(minor, 16), int(fields[4])) in weights

    for maps in proc.glob("[0-9]*/maps"):
        try:
            with maps.open(errors="replace") as rows:
                if any(matches(row) for row in rows):
                    found.add(maps.parent.name)
        except (FileNotFoundError, ProcessLookupError):
            continue
    if found != ({expected} if expected else set()):
        raise RuntimeError("Unexpected model processes")


def unit_property(unit, key):
    return subprocess.check_output(["systemctl", "show", unit, "-p", key, "--value"],
                                   text=True, timeout=10).strip()


def running_pid(unit):
    pid = unit_property(unit, "MainPID")
    if not pid.isdigit() or int(pid) == 0:
        raise RuntimeError("Search is not running")
    return pid


def check_running_model(c):
    check_model(c, running_pid(c["search_unit"]))


def shared_pids(c):
    if "demo_index_unit" not in c:
        return {}
    return {c[k]: running_pid(c[k]) for k in ("search_unit", "live_index_unit")}


def check_layout(c, *, restoring=False):
    # Before rollback verify the unit we will stop, even if the other units are down.
    if "demo_index_unit" in c:
        expected = {"demo_index_unit": c["runtime_dir"]}
        if not restoring:
            expected.update(search_unit=c["encoder_runtime"], live_index_unit=c["live_runtime"])
    else:
        # Standalone settings must never stop a shared encoder.
        expected = {"search_unit": c["runtime_dir"]}
    for key, directory in expected.items():
        if unit_property(c[key], "RuntimeDirectory") != directory:
            raise RuntimeError("Unexpected search runtime directory")


def query_socket(runtime, scope):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(f"/run/{runtime}/query.sock")
        client.sendall(json.dumps([scope, "活动"]).encode() + b"\n")
        with client.makefile("rb") as reader:
            return reader.readline(8192)


def check_sockets(c):
    for key, scope, other in (("live_runtime", "live", "demo"), ("runtime_dir", "demo", "live")):
        result = json.loads(query_socket(c[key], scope))
        if not isinstance(result, list) or not all(isinstance(i, str) for i in result):
            raise RuntimeError("Invalid search response")
        if query_socket(c[key], other):
            raise RuntimeError("Search accepted the wrong scope")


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
    units = (c["router_unit"], c["web_unit"], c["search_unit"])
    if "demo_index_unit" in c:
        units += (c["demo_index_unit"], c["live_index_unit"], c["live_unit"])
        check_sockets(c)
    for unit in units:
        subprocess.run(["systemctl", "is-active", unit], check=True, timeout=10)
    check_running_model(c)
    subprocess.run(["systemctl", "show", *units, "-p", "Id", "-p",
                    "MainPID", "-p", "NRestarts", "-p", "MemoryCurrent", "-p", "MemoryPeak"],
                   check=True, timeout=10)


def release(c, name):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Invalid release name")
    path = Path(c["root"]) / "releases" / name
    for item in program_files(path):
        file = path / item
        if file.resolve() != file or not file.is_file():
            raise ValueError("Invalid release file")
    return path


def switch(c, target, folder, *, restoring=False):
    web = c["web_unit"]
    # In shared mode search_unit owns the weights. Only cycle the DEMO indexer.
    search = c.get("demo_index_unit", c["search_unit"])
    shared = "demo_index_unit" in c
    current = Path(c["root"]) / "current"
    started = folder / "init-started"
    if restoring and not started.exists() and current.resolve() == target:
        # No registry change to undo. Keep the web available during search recovery.
        subprocess.run(["systemctl", "start", web], check=True, timeout=120)
        subprocess.run(["systemctl", "stop", search], check=True, timeout=120)
    else:
        subprocess.run(["systemctl", "stop", web, search], check=True, timeout=120)
        if not restoring:
            if shared:
                check_running_model(c)
            else:
                check_model(c, None)
            started.touch()
        initialize(c, target)
        point_current(current, target)
    if not shared:
        check_model(c, None)
    subprocess.run(["systemctl", "start", search, web], check=True, timeout=120)


def point_current(current, target):
    staging = current.with_name(".next")
    staging.unlink(missing_ok=True)
    staging.symlink_to(target)
    staging.replace(current)


def pending(c):
    return Path(c["backup_dir"]) / "pending.json"


def check_settings(c, state):
    saved = pending(c).parent / state["token"] / "settings.json"
    if json.loads(saved.read_text()) != c:
        raise RuntimeError("Deployment settings changed")


def check_code_unit(c, unit):
    if ("demo_index_unit" not in c or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]{0,62}", unit)
            or unit in (v for k, v in c.items() if k.endswith("_unit"))):
        raise ValueError("Expected a separate DEMO MCP unit")


def switch_code(c, target, unit):
    # Only the two unprivileged consumers change. Never run downloaded code as owner.
    check_code_unit(c, unit)
    for action in ("stop", "start"):
        if action == "start":
            point_current(Path(c["root"]) / "current", target)
        subprocess.run(["systemctl", action, c["web_unit"], unit], check=True, timeout=120)


def rollback(c, token=None):
    path = pending(c)
    if not path.exists():
        return
    state = json.loads(path.read_text())
    if token and state["token"] != token:
        return  # timer from an older deployment
    check_settings(c, state)
    check_layout(c, restoring=True)
    old = release(c, state["old"])
    try:
        if "code_unit" in state:
            switch_code(c, old, state["code_unit"])
            running_pid(state["code_unit"])
        else:
            switch(c, old, path.parent / state["token"], restoring=True)
    except Exception:
        # A persistent search or init failure must not strand the old web offline.
        if (Path(c["root"]) / "current").resolve() == old:
            subprocess.run(["systemctl", "start", c["web_unit"]], check=True, timeout=120)
        raise
    if "demo_index_unit" in c:
        check_layout(c)
    healthy(c)
    path.unlink()
    print("Restored previous DEMO release")


def deploy(c, name, *, code_unit=None):
    if code_unit is not None:
        check_code_unit(c, code_unit)
    path = pending(c)
    if path.exists():
        raise RuntimeError("A DEMO release is awaiting acceptance")
    current = Path(c["root"]) / "current"
    old = release(c, current.resolve().name)
    new = release(c, name)
    if not current.is_symlink() or current.resolve() != old or new == old:
        raise ValueError("Expected a different release and a valid current symlink")
    # Legacy switch runs init. Program-only switches never apply SQL.
    def schema(root):
        files = program_files(root)
        return tuple((root / name).read_bytes() for name in files
                     if name == "db/schema.sql" or (code_unit is None and name == "db/curriculum.sql"))

    if schema(old) != schema(new):
        raise ValueError("Schema changes require a reviewed migration")
    check_routing(c)
    check_layout(c)
    if "demo_index_unit" in c:
        # A swapped pair of (unit, runtime) passes the directory check alone.
        check_sockets(c)
    folder = backup(c)
    print("Verified backup", folder)
    check_running_model(c)
    before = fingerprint(c)
    config = folder / "settings.json"
    config.write_text(json.dumps(c))
    state = dict(token=folder.name, old=old.name, new=name, expires=time.time() + c["rollback_seconds"],
                 shared_pids=shared_pids(c))
    if code_unit is not None:
        state["code_unit"] = code_unit
    marker = folder / "state.json"
    marker.write_text(json.dumps(state))
    subprocess.run(["systemd-run", "--unit=" + folder.name, "--timer-property=AccuracySec=1s",
                    f"--on-active={c['rollback_seconds']}s",
                    sys.executable, str(HERE / "demo_ops.py"), str(config), "rollback", folder.name],
                   check=True, timeout=15)
    os.link(marker, path)
    try:
        if code_unit is not None:
            switch_code(c, new, code_unit)
        else:
            switch(c, new, folder)
        if fingerprint(c) != before:
            raise RuntimeError("Graph changed during upgrade")
        check_candidate(c, state)
    except Exception:
        rollback(c, folder.name)
        raise
    print("Pending acceptance. Automatic rollback is armed.")


def check_candidate(c, state):
    healthy(c)
    if shared_pids(c) != state.get("shared_pids", {}):
        raise RuntimeError("Shared search restarted during rollout")


def accept(c):
    path = pending(c)
    state = json.loads(path.read_text())
    check_settings(c, state)
    if (Path(c["root"]) / "current").resolve() != release(c, state["new"]):
        raise RuntimeError("Release changed during acceptance")
    timer = state["token"] + ".timer"
    try:
        check_candidate(c, state)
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
