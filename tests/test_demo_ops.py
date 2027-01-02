"""Isolated DEMO operations. Never use host credentials or a real service manager."""
import hashlib
import json
import os
import secrets
import sys

import pytest

from conftest import ROOT

OPS = ROOT / "deploy/demo"
sys.path.insert(0, str(OPS))


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    for item in ("database", "signer", "stamp"):
        (tmp_path / item).write_text(secrets.token_hex())
    for name in ("KG_DSN", "PGPASSWORD", "KG_TEACHER_HASH", "KG_ACCESS_HASHES"):
        monkeypatch.delenv(name, raising=False)
    for name, value in dict(KG_DB_PORT="15432", KG_DB_NAME="sandbox", KG_DB_USER="reader",
                            KG_SEARCH="demo").items():
        monkeypatch.setenv(name, value)
    return tmp_path


def test_signed_demo_only(credentials, monkeypatch):
    import demo_gate
    monkeypatch.setattr(os, "environ", os.environ.copy())
    client = demo_gate.create_app().test_client()
    route = "/_kg_route"
    assert client.get(route, headers={"X-KG-Account": "DEMO"}).headers["X-KG-Route"] == "legacy"
    assert client.get("/").status_code == 403
    assert client.get("/api/graph").status_code == 401
    for account in ("OWNER", "T01", "DEMO"):
        with client.session_transaction() as session:
            session.update(account=account, stamp=secrets.token_hex())
        assert client.get(route).headers.get("X-KG-Route") != "demo"
        assert client.get("/").status_code == 403
    with client.session_transaction() as session:
        session.update(account="DEMO", stamp=hashlib.sha256((credentials / "stamp").read_bytes()).hexdigest())
    assert client.get(route).headers["X-KG-Route"] == "demo"
    assert b'data-account="DEMO" data-search="true"' in client.get("/").data
    assert client.post("/login").status_code == 403
    assert client.post("/api/model-settings", headers={"X-KG-Account": "DEMO"}).status_code == 404
    assert client.get("/api/ai-sharing", headers={"X-KG-Account": "DEMO"}).status_code == 404
    assert client.get("/api/graph", headers={"X-KG-Account": "OWNER"}).status_code == 401
    assert list(json.loads(os.environ["KG_ACCESS_HASHES"])) == ["DEMO"]


@pytest.mark.parametrize("key", ["KG_DSN", "PGPASSWORD", "KG_SEARCH", "KG_DB_PORT"])
def test_worker_refuses_shared_configuration(credentials, monkeypatch, key):
    import demo_gate
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv(key, "all" if key == "KG_SEARCH" else "1,2")
    with pytest.raises(ValueError):
        demo_gate.configure_database()


def test_worker_database_only(credentials, monkeypatch):
    import demo_gate
    from psycopg.conninfo import conninfo_to_dict

    monkeypatch.setattr(os, "environ", os.environ.copy())
    demo_gate.configure_database()
    settings = conninfo_to_dict(os.environ["KG_DEMO_DSN"])
    assert settings["host"] == "127.0.0.1" and settings["dbname"] == "sandbox"
    assert settings["port"] == "15432" and settings["user"] == "reader"
    assert "KG_ACCESS_HASHES" not in os.environ
    assert "KG_WEB_SECRET" not in os.environ


def test_worker_uses_configured_socket(tmp_path, monkeypatch):
    import runpy
    path = str(tmp_path / "query.sock")
    monkeypatch.setenv("KG_SEARCH_SOCKET", path)
    assert runpy.run_path(str(ROOT / "scripts/search_service.py"))["SOCKET"] == path


@pytest.fixture
def config():
    return json.loads((OPS / "example.json").read_text())


def test_render_private_routing_and_single_worker(tmp_path):
    import demo_ops as ops
    cfg = json.loads((OPS / "example.json").read_text())
    cfg.update(site="school.invalid", web_port=12001, demo_port=12002, web_unit="preview", search_unit="indexer")
    ops.render(cfg, tmp_path)
    nginx = (tmp_path / "demo.conf").read_text()
    assert "auth_request /_kg_route;" in nginx and "internal;" in nginx
    assert "proxy_set_header Cookie $http_cookie" in nginx
    assert "proxy_pass_request_body off" in nginx and "proxy_pass_request_headers off" in nginx
    assert "$http_x_kg" not in nginx and "error_page" not in nginx
    assert "demo 127.0.0.1:12002;" in nginx and "legacy 127.0.0.1:12001;" in nginx
    assert "school.invalid" in nginx and "location = /login" in nginx
    web = (tmp_path / "preview.service").read_text()
    worker = (tmp_path / "indexer.service").read_text()
    for unit in (web, worker):
        assert "KG_SEARCH=demo" in unit and "KG_SEARCH_SOCKET=" in unit
        assert "User=preview" in unit and "ProtectSystem=strict" in unit
        assert "LoadCredential=database:" in unit and "PGPASSWORD" not in unit
        assert "EnvironmentFile" not in unit and "KG_DSN=" not in unit
    assert "LoadCredential=signer:" in web and "LoadCredential=stamp:" in web
    assert "signer:" not in worker and "stamp:" not in worker
    assert "127.0.0.1:12002" in web and "demo_gate:create_app()" in web
    assert "MemoryMax=" in worker and "RuntimeDirectoryMode=0700" in worker
    assert worker.count("ExecStart=") == 1 and "HF_HUB_OFFLINE=1" in worker


@pytest.mark.parametrize("bad", [
    {"site": "abc;return"}, {"web_unit": "bad\n"}, {"database": "bad/name"},
    {"db_port": 0}, {"db_port": 65536}, {"root": "../unsafe"}, {"unexpected": "x"},
])
def test_invalid_settings_rejected_before_render(config, tmp_path, bad):
    import demo_ops as ops
    with pytest.raises(ValueError):
        ops.render({**config, **bad}, tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.fixture
def installation(config, tmp_path):
    config.update(root=str(tmp_path / "app"), credentials_dir=str(tmp_path / "private"),
                  backup_dir=str(tmp_path / "backups"), cluster_id="12345")
    (tmp_path / "private").mkdir()
    for name in ("owner", "database", "stamp", "signer"):
        (tmp_path / "private" / name).write_text(secrets.token_hex())
    for version in ("first", "second"):
        base = tmp_path / "app/releases" / version
        (base / "scripts").mkdir(parents=True)
        (base / "scripts/kg.py").write_text(version)
        (base / "db").mkdir()
        (base / "db/schema.sql").write_text("same")
        for file in ("builder/index.html", "web/login.html", "ontology/ontology.json",
                     "scripts/webapp.py", "scripts/search_service.py"):
            (base / file).parent.mkdir(exist_ok=True)
            (base / file).write_text(version)
    (tmp_path / "app/current").symlink_to("releases/first")
    return config


def test_rejects_live_db_or_service_even_when_names_differ(config):
    import demo_ops as ops
    for key, other in (("db_port", "live_db_port"), ("database", "live_database"),
                       ("search_unit", "live_unit"), ("reader", "owner")):
        with pytest.raises(ValueError):
            ops.validate({**config, key: config[other]})


def test_init_requires_pinned_cluster_and_owner(installation, monkeypatch, tmp_path):
    import demo_ops as ops
    from psycopg.conninfo import conninfo_to_dict
    from unittest.mock import MagicMock
    cfg = installation
    owner = (tmp_path / "private/owner").read_text()
    calls = []
    connection = MagicMock()
    monkeypatch.setattr(ops.psycopg, "connect", connection)
    monkeypatch.setattr(ops.subprocess, "run", lambda args, **kw: calls.append((args, kw)))
    identity = (cfg["database"], cfg["owner"], cfg["cluster_id"], True, True)
    cursor = connection.return_value.__enter__.return_value.execute.return_value
    for index, value in enumerate(["other", "someone", "999", False, False]):
        cursor.fetchone.return_value = identity[:index] + (value,) + identity[index + 1:]
        with pytest.raises(RuntimeError):
            ops.initialize(cfg, tmp_path / "app/current")
        assert not calls
    cursor.fetchone.return_value = identity
    ops.initialize(cfg, tmp_path / "app/current")
    [(cmd, kw)] = calls
    assert cmd[-2:] == ["scripts/kg.py", "init"] and owner not in str(cmd)
    assert kw["check"] and kw["capture_output"]
    assert set(kw["env"]) == {"KG_DSN", "LANG"}
    dsn = conninfo_to_dict(kw["env"]["KG_DSN"])
    assert dsn["dbname"] == cfg["database"] and dsn["user"] == cfg["owner"]
    assert dsn["host"] == "127.0.0.1" and dsn["port"] == str(cfg["db_port"])


def test_backup_validates_dump_and_code_before_publication(installation, tmp_path, monkeypatch):
    import demo_ops as ops
    import tarfile
    from pathlib import Path
    from subprocess import CalledProcessError
    cfg = installation
    current = (tmp_path / "app/current").resolve()
    (current / "scripts/webapp.py").write_text("from reviews import validate_additions")
    (current / "scripts/reviews.py").write_text("pass")
    (current / ".env").write_text(secrets.token_hex())
    creds = {"user": cfg["owner"], "password": (tmp_path / "private/owner").read_text(),
             "dbname": cfg["database"], "port": cfg["db_port"], "host": "127.0.0.1"}
    monkeypatch.setattr(ops, "owner_connection", lambda c: creds)
    calls = []

    def pg(args, **kwargs):
        assert creds["password"] not in str(args)
        assert Path(args[0]).parent == Path(cfg["pg_bin"])
        calls.append(Path(args[0]).name)
        if calls[-1] == "pg_dump":
            assert kwargs["env"]["PGDATABASE"] == cfg["database"]
            kwargs["stdout"].write(b"archive")
        elif fail:
            raise CalledProcessError(1, args)
        else:
            assert kwargs["stdin"].read() == b"archive"
    monkeypatch.setattr(ops.subprocess, "run", pg)
    fail = True
    with pytest.raises(CalledProcessError):
        ops.backup(cfg)
    assert not list((tmp_path / "backups").glob("*/SHA256SUMS"))
    fail = False
    output = ops.backup(cfg)
    assert output.stat().st_mode & 0o077 == 0
    assert calls == ["pg_dump", "pg_restore"] * 2
    with tarfile.open(output / "program.tar") as tar:
        assert "scripts/reviews.py" in tar.getnames()
        assert "scripts/kg.py" in tar.getnames() and ".env" not in tar.getnames()
    assert "database.dump" in (output / "SHA256SUMS").read_text()
    ops.verify(output)
    (output / "program.tar").write_bytes(b"corrupt")
    with pytest.raises(RuntimeError):
        ops.verify(output)


def test_health_distinguishes_protected_root_from_authenticated_search(installation, monkeypatch):
    import demo_ops as ops
    from unittest.mock import MagicMock
    cfg = installation
    client = MagicMock()
    monkeypatch.setattr(ops, "HTTPConnection", lambda host, port, timeout: client)

    def response(status, header=None, body=b""):
        result = MagicMock(status=status)
        result.getheader.return_value = header
        result.read.return_value = body
        return result

    def probe(route="demo", available=True, anonymous=403):
        client.getresponse.side_effect = [
            response(200, body=b'<body data-cloud="true" data-account="DEMO">'), response(204, "demo"),
            response(anonymous), response(204, "legacy"), response(204, route),
            response(200, body=b'data-account="DEMO" data-search="true"'),
            response(200), response(200, body=json.dumps({"available": available, "ids": []}).encode())]
        ops.probe(cfg)
    for invalid in (dict(route="legacy"), dict(available=False), dict(anonymous=200)):
        with pytest.raises(RuntimeError):
            probe(**invalid)
    probe()
    sent = client.request.call_args_list[-6:]
    assert [item.args[1] for item in sent] == ["/", "/_kg_route", "/_kg_route", "/", "/api/graph", "/api/search"]
    assert all("Cookie" in item.kwargs["headers"] for item in sent[2:])
    assert not any(item.args[0] == "PUT" for item in sent)


@pytest.fixture
def rollout(installation, monkeypatch, tmp_path):
    import demo_ops as ops
    events = []
    backup_dir = tmp_path / "backups/demo-ready"
    backup_dir.mkdir(parents=True)
    current = tmp_path / "app/current"

    def record(event):
        events.append(event)
    monkeypatch.setattr(ops, "check_routing", lambda c: None)
    monkeypatch.setattr(ops, "backup", lambda c: record("backup") or backup_dir)
    monkeypatch.setattr(ops, "initialize", lambda c, p: record("init " + p.name))
    monkeypatch.setattr(ops, "fingerprint", lambda c: "same")
    def show(args, **kwargs):
        if "RuntimeDirectory" in args:
            names = {installation["search_unit"]: installation.get("encoder_runtime", installation["runtime_dir"]),
                     installation.get("demo_index_unit"): installation["runtime_dir"],
                     installation.get("live_index_unit"): installation.get("live_runtime")}
            return names[args[2]] + "\n"
        return "101\n"
    monkeypatch.setattr(ops.subprocess, "check_output", show)
    monkeypatch.setattr(ops, "query_socket", lambda directory, scope:
                        b"[]" if (directory == installation["runtime_dir"]) == (scope == "demo") else b"")
    monkeypatch.setattr(ops, "check_model", lambda c, pid: record("model check"))
    monkeypatch.setattr(ops, "healthy", lambda c: record("health " + current.resolve().name))
    monkeypatch.setattr(ops.subprocess, "run", lambda args, **kw: record(" ".join(args)))
    return installation, current, events


def test_rollout_arms_before_init_stops_old_worker_and_accepts(rollout):
    import demo_ops as ops
    cfg, current, events = rollout
    ops.deploy(cfg, "second")
    assert current.resolve().name == "second"
    assert events[0] == "backup"
    timer = next(i for i, s in enumerate(events) if s.startswith("systemd-run "))
    assert "--on-active=" in events[timer] and "rollback" in events[timer]
    stop = events.index("systemctl stop example-demo example-search")
    start = events.index("systemctl start example-search example-demo")
    assert timer < stop < events.index("init second") < start < events.index("health second")
    assert "example-live" not in str(events)
    with pytest.raises(RuntimeError):
        ops.deploy(cfg, "second")
    ops.accept(cfg)
    assert events.count("health second") == 2
    assert any(event.endswith(".timer") and "stop" in event for event in events)
    ops.rollback(cfg, "demo-ready")
    assert current.resolve().name == "second"


@pytest.mark.parametrize("fault", ["health", "init", "data"])
def test_failed_release_reverts_program_and_registry_without_restoring_over_data(rollout, fault, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout

    def check(c):
        if current.resolve().name == "second" and fault == "health":
            raise RuntimeError("unhealthy")

    def init(c, release):
        events.append("init " + release.name)
        if release.name == "second" and fault == "init":
            raise RuntimeError("failed init")

    monkeypatch.setattr(ops, "healthy", check)
    monkeypatch.setattr(ops, "initialize", init)
    if fault == "data":
        monkeypatch.setattr(ops, "fingerprint", lambda c: str(len(events)))
    with pytest.raises(RuntimeError):
        ops.deploy(cfg, "second")
    assert current.resolve().name == "first"
    assert "init first" in events and "pg_restore" not in str(events)
    assert "systemctl start example-search example-demo" in events


def test_timer_can_recover_an_interrupted_deployment_once(rollout):
    import demo_ops as ops
    cfg, current, events = rollout
    ops.deploy(cfg, "second")
    ops.rollback(cfg, "older-release")
    assert current.resolve().name == "second"
    ops.rollback(cfg, "demo-ready")
    ops.rollback(cfg, "demo-ready")
    assert current.resolve().name == "first" and events.count("init first") == 1


def test_curriculum_requires_reviewed_migration_before_legacy_init(rollout):
    import demo_ops as ops
    cfg, current, events = rollout
    new = current.parent / "releases/second"
    (new / "scripts/kg.py").write_text('ROOT / "db/curriculum.sql"')
    (new / "db/curriculum.sql").write_text("migration")
    with pytest.raises(ValueError, match="reviewed migration"):
        ops.deploy(cfg, "second")
    assert not events and current.resolve().name == "first"


def test_curriculum_sql_only_required_for_new_releases(rollout):
    import demo_ops as ops
    _, current, _ = rollout
    root = current.resolve()
    for manifest in (False, True):
        if manifest:
            (root / "manifest.json").write_text("{}")
        kg = root / "scripts/kg.py"
        kg.write_text("legacy")
        assert "db/curriculum.sql" not in ops.program_files(root)
        kg.write_text('ROOT / "db/curriculum.sql"')
        assert "db/curriculum.sql" in ops.program_files(root)


def test_refuse_unverified_backup_and_unsafe_release(rollout, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout
    for name in ("../escape", "/other", "first"):
        with pytest.raises(ValueError):
            ops.deploy(cfg, name)
    assert not events
    monkeypatch.setattr(ops, "backup", lambda c: pytest.fail("unexpected backup"))
    (current.parent / "releases/second/db/schema.sql").write_text("new migration")
    with pytest.raises(ValueError):
        ops.deploy(cfg, "second")
    assert current.resolve().name == "first"


def test_cli_serializes_operations_and_hides_diagnostics(installation, tmp_path, monkeypatch, capsys):
    import demo_ops as ops
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps(installation))
    sentinel = secrets.token_hex()
    calls = []
    def fail(c):
        calls.append("health")
        raise RuntimeError(sentinel)
    monkeypatch.setattr(ops, "healthy", fail)
    assert ops.main([str(cfg), "health"]) == 1
    output = capsys.readouterr()
    assert sentinel not in output.err + output.out and "health" in output.err
    assert calls == ["health"]
    assert ops.main([str(cfg), "render", str(tmp_path / "preview")]) == 0
    assert (tmp_path / "preview/demo.conf").is_file()


def test_failed_backup_does_not_arm_or_stop(rollout, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout
    def broken(c):
        raise RuntimeError("damaged")
    monkeypatch.setattr(ops, "backup", broken)
    with pytest.raises(RuntimeError):
        ops.deploy(cfg, "second")
    assert not events and not ops.pending(cfg).exists()


def mapping_for(file):
    s = file.stat()
    return f"1000-2000 r--p 00000000 {os.major(s.st_dev):02x}:{os.minor(s.st_dev):02x} {s.st_ino} {file}\n"


def test_worker_count_blocks_overlapping_model(installation, tmp_path):
    import demo_ops as ops
    proc = tmp_path / "proc"
    installation["model_dir"] = str(tmp_path)
    weights = tmp_path / "weights.safetensors"
    weights.touch()
    for pid in ("101", "202"):
        (proc / pid).mkdir(parents=True)
        (proc / pid / "maps").write_text(mapping_for(weights))
    with pytest.raises(RuntimeError):
        ops.check_model(installation, "101", proc)
    (proc / "202/maps").write_text("")
    ops.check_model(installation, "101", proc)
    with pytest.raises(RuntimeError):
        ops.check_model(installation, None, proc)
    (proc / "101/maps").write_text("")
    ops.check_model(installation, None, proc)


def test_bootstrap_is_only_for_an_empty_pinned_database(installation, tmp_path, monkeypatch):
    import demo_ops as ops
    from unittest.mock import MagicMock
    config = tmp_path / "settings.json"
    config.write_text(json.dumps(installation))
    monkeypatch.setattr(ops, "owner_connection", lambda c: {})
    conn = MagicMock()
    monkeypatch.setattr(ops.psycopg, "connect", conn)
    cursor = conn.return_value.__enter__.return_value.execute.return_value
    init = MagicMock()
    monkeypatch.setattr(ops, "initialize", init)
    command = [str(config), "init", "first"]
    cursor.fetchone.return_value = (True,)
    assert ops.main(command) == 1
    init.assert_not_called()
    cursor.fetchone.return_value = (False,)
    assert ops.main(command) == 0
    init.assert_called_once_with(installation, tmp_path / "app/releases/first")


def test_render_public_ports_from_settings(config, tmp_path):
    import demo_ops as ops
    config.update(http_port=10080, https_port=10443)
    ops.render(config, tmp_path)
    nginx = (tmp_path / "demo.conf").read_text()
    assert "listen 10080;" in nginx and "listen 10443 ssl;" in nginx
    assert ":10443$request_uri" in nginx


def test_private_installation_files_are_ignored():
    import subprocess
    for file in ("settings.json", "app.env", "private/owner", "database.dump", "program.tar",
                 "database", "signer", "stamp", "owner", "rendered/demo.conf"):
        subprocess.run(["git", "check-ignore", "-q", "--no-index", "deploy/demo/" + file],
                       cwd=ROOT, check=True)


def test_failed_final_health_check_immediately_reverts(rollout, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout
    ops.deploy(cfg, "second")

    def fail_new(c):
        if current.resolve().name == "second":
            raise RuntimeError("search unavailable")
    monkeypatch.setattr(ops, "healthy", fail_new)
    with pytest.raises(RuntimeError):
        ops.accept(cfg)
    assert current.resolve().name == "first" and not ops.pending(cfg).exists()


def test_wrong_timer_is_not_accepted_after_expiry(rollout, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout
    ops.deploy(cfg, "second")

    def expired(args, **kwargs):
        if "is-active" in args and args[-1].endswith(".timer"):
            raise RuntimeError("expired")
    monkeypatch.setattr(ops.subprocess, "run", expired)
    with pytest.raises(RuntimeError):
        ops.accept(cfg)
    assert current.resolve().name == "first"


def test_model_check_follows_cached_shards_and_counts_processes(installation, tmp_path):
    import demo_ops as ops
    model = tmp_path / "snapshot"
    model.mkdir()
    installation["model_dir"] = str(model)
    blob = tmp_path / "cache" / "abc123"
    blob.parent.mkdir()
    blob.write_bytes(b"weights")
    (model / "part-1.safetensors").symlink_to(blob)
    mapping = mapping_for(blob)
    proc = tmp_path / "proc"
    (proc / "101").mkdir(parents=True)
    (proc / "101/maps").write_text(mapping * 2)
    ops.check_model(installation, "101", proc)
    with pytest.raises(RuntimeError):
        ops.check_model(installation, None, proc)
    (proc / "202").mkdir()
    (proc / "202/maps").write_text(mapping)
    with pytest.raises(RuntimeError):
        ops.check_model(installation, "101", proc)


def test_unknown_signature_never_routes_a_login_to_the_legacy_database(credentials, monkeypatch):
    import demo_gate
    from flask import Flask

    monkeypatch.setattr(os, "environ", os.environ.copy())
    client = demo_gate.create_app().test_client()
    issuer = Flask(__name__)
    issuer.secret_key = secrets.token_hex()
    signer = issuer.session_interface.get_signing_serializer(issuer)
    cookie = signer.dumps({"account": "DEMO", "stamp": secrets.token_hex()})
    client.set_cookie("session", cookie)
    response = client.get("/_kg_route")
    assert response.status_code == 403
    assert "X-KG-Route" not in response.headers


def test_independent_router_checks_login_sessions_without_database_or_demo_web(credentials, monkeypatch):
    import demo_gate
    from webapp import create_app
    from werkzeug.security import generate_password_hash

    signer = secrets.token_hex()
    stamp = generate_password_hash("DEMO-local")
    monkeypatch.setenv("KG_WEB_SECRET", signer)
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("local-admin"))
    monkeypatch.setenv("KG_ACCESS_HASHES", json.dumps({"DEMO": stamp, "T01": generate_password_hash("T01-test")}))
    monkeypatch.setenv("KG_DEMO_DSN", "dbname=unused")
    login = create_app().test_client()
    (credentials / "signer").write_text(signer)
    (credentials / "stamp").write_text(stamp)
    (credentials / "database").unlink()
    router = demo_gate.create_router().test_client()
    assert router.get("/_kg_route").headers["X-KG-Route"] == "legacy"
    for code, expected in (("local-admin", "legacy"), ("T01-test", "legacy"), ("DEMO-local", "demo")):
        assert login.post("/login", data={"password": code}).status_code == 303
        router.set_cookie("session", login.get_cookie("session").value)
        response = router.get("/_kg_route", headers={"X-KG-Account": "DEMO"})
        assert response.status_code == 204 and response.headers["X-KG-Route"] == expected
    assert router.get("/api/graph").status_code == 404
    for file in ("stamp", "signer"):
        (credentials / file).write_text(secrets.token_hex())
        other = demo_gate.create_router().test_client()
        other.set_cookie("session", login.get_cookie("session").value)
        assert other.get("/_kg_route").status_code == 403


def test_nginx_keeps_identity_service_outside_demo_restart(config, tmp_path):
    import demo_ops as ops
    ops.render(config, tmp_path)
    nginx = (tmp_path / "demo.conf").read_text()
    assert f'127.0.0.1:{config["router_port"]}/_kg_route' in nginx
    unit = (tmp_path / (config["router_unit"] + ".service")).read_text()
    assert "demo_gate:create_router()" in unit
    assert "current" not in unit and "database:" not in unit and "KG_DB" not in unit
    for key, value in (("router_unit", config["web_unit"]), ("router_unit", config["live_unit"]),
                       ("router_port", config["demo_port"]), ("router_port", config["web_port"])):
        with pytest.raises(ValueError):
            ops.validate({**config, key: value})


@pytest.mark.parametrize("wrong", ["issuer", "router", None])
def test_health_checks_cookie_against_login_service_and_real_router(installation, monkeypatch, wrong):
    import demo_ops as ops
    from unittest.mock import MagicMock
    cfg = installation
    ports = []

    def connection(host, port, timeout):
        ports.append(port)
        client = MagicMock()
        response = client.getresponse.return_value
        response.status = 200 if port == cfg["web_port"] else 204
        response.read.return_value = (b'login' if wrong == 'issuer' else
                                      b'<body data-cloud="true" data-account="DEMO">')
        response.getheader.return_value = 'legacy' if wrong == 'router' else 'demo'
        return client

    monkeypatch.setattr(ops, "HTTPConnection", connection)
    if wrong:
        with pytest.raises(RuntimeError):
            ops.check_routing(cfg)
    else:
        ops.check_routing(cfg)
        assert ports == [cfg["web_port"], cfg["router_port"]]


def test_disagreeing_session_configuration_blocks_rollout_before_stop(rollout, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout

    def mismatch(c):
        raise RuntimeError("signature mismatch")

    monkeypatch.setattr(ops, "check_routing", mismatch)
    with pytest.raises(RuntimeError, match="signature mismatch"):
        ops.deploy(cfg, "second")
    assert not events and not ops.pending(cfg).exists()


def test_extra_model_blocks_rollout_before_stopping_services(rollout, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout

    def duplicate(c, pid):
        events.append(f"check {pid}")
        raise RuntimeError("duplicate")

    monkeypatch.setattr(ops, "check_model", duplicate)
    with pytest.raises(RuntimeError, match="duplicate"):
        ops.deploy(cfg, "second")
    assert "check 101" in events
    assert not any(s.startswith(("systemctl stop", "systemd-run", "init ")) for s in events)
    assert not ops.pending(cfg).exists() and current.resolve().name == "first"


@pytest.mark.parametrize("fault", ["model", "init"])
def test_failed_rollback_recovers_old_web_and_allows_retry(rollout, monkeypatch, fault):
    import demo_ops as ops
    cfg, current, events = rollout

    def check(c, pid):
        if pid is None:
            raise RuntimeError("model")

    def init(c, release):
        events.append("init " + release.name)
        raise RuntimeError("init")

    with monkeypatch.context() as failure:
        if fault == "model":
            failure.setattr(ops, "check_model", check)
        else:
            failure.setattr(ops, "initialize", init)
        with pytest.raises(RuntimeError, match=fault):
            ops.deploy(cfg, "second")
    assert current.resolve().name == "first" and ops.pending(cfg).exists()
    assert "systemctl start example-demo" in events
    assert not any("start" in s and "example-search" in s for s in events)
    assert "example-router" not in str(events) and "example-live" not in str(events)
    ops.rollback(cfg)
    assert not ops.pending(cfg).exists() and "health first" in events
    assert "systemctl start example-search example-demo" in events
    if fault == "model":
        assert not any(s.startswith("init ") for s in events)


@pytest.mark.parametrize("inactive", ["router_unit", "web_unit", "search_unit"])
def test_healthy_requires_each_service_to_be_active(installation, monkeypatch, inactive):
    import demo_ops as ops
    from subprocess import CalledProcessError
    cfg = installation
    monkeypatch.setattr(ops, "probe", lambda c: None)
    monkeypatch.setattr(ops, "check_running_model", lambda c: None)

    def run(args, **kwargs):
        # systemctl is-active succeeds if any listed unit is active.
        if args[1:] == ["is-active", cfg[inactive]] and kwargs.get("check"):
            raise CalledProcessError(3, args)

    monkeypatch.setattr(ops.subprocess, "run", run)
    with pytest.raises(CalledProcessError):
        ops.healthy(cfg)


def test_new_release_needs_review_and_capacity_modules_but_old_release_still_valid(installation):
    import demo_ops as ops
    first = ops.release(installation, "first")
    new = first.parent / "second"
    (new / "scripts/webapp.py").write_text("from service_guard import Gate\nfrom reviews import validate_additions")
    with pytest.raises(ValueError):
        ops.release(installation, "second")
    for module in ("reviews", "service_guard"):
        (new / f"scripts/{module}.py").write_text("pass")
    assert ops.release(installation, "second") == new


@pytest.fixture
def shared(config):
    config.update(json.loads((OPS / "shared.example.json").read_text()))
    return config


@pytest.mark.parametrize("fault", ["accept", "timer", "health"])
def test_shared_rollout_never_cycles_encoder_or_live_index(rollout, shared, fault, monkeypatch):
    import demo_ops as ops
    cfg, current, events = rollout
    assert shared is cfg
    checked = []
    monkeypatch.setattr(ops, "check_model", lambda c, pid: checked.append(pid))
    if fault == "health":
        def unhealthy(c):
            if current.resolve().name == "second":
                raise RuntimeError("unhealthy")
        monkeypatch.setattr(ops, "healthy", unhealthy)
        with pytest.raises(RuntimeError, match="unhealthy"):
            ops.deploy(cfg, "second")
    else:
        ops.deploy(cfg, "second")
        if fault == "timer":
            saved = json.loads((ops.pending(cfg).parent / "demo-ready/settings.json").read_text())
            ops.rollback(saved, "demo-ready")
        else:
            ops.accept(cfg)
    assert current.resolve().name == ("second" if fault == "accept" else "first")
    assert checked and set(checked) == {"101"}
    changes = [s.split()[2:] for s in events if s.startswith(("systemctl stop", "systemctl start"))]
    assert [cfg["web_unit"], cfg["demo_index_unit"]] in changes
    assert all(set(args) <= {cfg["web_unit"], cfg["demo_index_unit"], "demo-ready.timer"}
               for args in changes)
    assert not ops.pending(cfg).exists()


@pytest.mark.parametrize("field,source", [
    ("demo_index_unit", "search_unit"), ("demo_index_unit", "live_index_unit"),
    ("live_index_unit", "live_unit"), ("live_user", "web_unit"),
    ("live_runtime", "runtime_dir"), ("encoder_runtime", "live_runtime"),
    ("live_reader", "reader"), ("inference_group", "web_unit"),
])
def test_shared_rejects_aliases(shared, field, source):
    import demo_ops as ops
    ops.validate(shared)
    shared[field] = shared[source]
    with pytest.raises(ValueError):
        ops.validate(shared)


def test_shared_templates_separate_users_database_credentials_and_weights(shared, tmp_path):
    import demo_ops as ops
    ops.render(shared, tmp_path)

    def unit(key):
        return (tmp_path / (shared[key] + ".service")).read_text()
    encoder = unit("search_unit")
    assert "PrivateNetwork=yes" in encoder and "RestrictAddressFamilies=AF_UNIX" in encoder
    assert "LoadCredential" not in encoder and "KG_DB_" not in encoder and "KG_DSN" not in encoder
    assert "isolated.py encoder" in encoder and "HF_HUB_OFFLINE=1" in encoder
    for scope in ("live", "demo"):
        index = unit(scope + "_index_unit")
        live = scope == "live"
        expected = shared["live_password_file"] if live else shared["credentials_dir"] + "/database"
        other = shared["credentials_dir"] if live else shared["live_password_file"]
        assert "LoadCredential=database:" + expected in index and other not in index
        assert "User=" + shared["live_user" if live else "web_unit"] + "\n" in index
        assert "KG_DB_NAME=" + shared["live_database" if live else "database"] + " " in index
        assert "RuntimeDirectoryMode=0700" in index and "UMask=0077" in index
        assert "HF_HUB" not in index and "KG_EMBED_MODEL" not in index
        assert "isolated.py " + scope in index and "/current/" not in index
        assert "PartOf=" not in index and "Requires=" not in index and "Wants=" not in index
        client = (tmp_path / "live-search.env").read_text() if live else unit("web_unit")
        path = "/run/" + shared["live_runtime" if live else "runtime_dir"] + "/query.sock"
        assert path in index and path in client
        assert "/run/" + shared["encoder_runtime"] + "/encode.sock" in index
    assert "KG_SEARCH=live" in (tmp_path / "live-search.env").read_text()
    assert "limit_conn kg_web 16" in (tmp_path / "demo.conf").read_text()


def test_live_only_mode_ignores_legacy_demo_dsn(monkeypatch):
    import search_service
    monkeypatch.setenv("KG_SEARCH", "live")
    monkeypatch.setenv("KG_DEMO_DSN", "unused")
    assert list(search_service.databases()) == ["live"]


def test_old_settings_cannot_stop_shared_model(rollout, monkeypatch):
    import demo_ops as ops
    cfg, _, events = rollout
    monkeypatch.setattr(ops.subprocess, "check_output",
                        lambda args, **kw: "shared-encoder" if "RuntimeDirectory" in args else "101")
    with pytest.raises(RuntimeError, match="runtime"):
        ops.deploy(cfg, "second")
    assert not any(s.startswith(("systemctl stop", "systemd-run")) for s in events)


def test_rollback_with_wrong_settings_fails_before_any_stop(rollout, shared):
    import demo_ops as ops
    _, current, events = rollout
    ops.deploy(shared, "second")
    events.clear()
    with pytest.raises(RuntimeError, match="settings"):
        ops.rollback({**shared, "demo_index_unit": "wrong"})
    assert not events
    ops.rollback(shared)
    assert current.resolve().name == "first"


@pytest.mark.parametrize("key", ["live_index_unit", "search_unit"])
def test_shared_accept_rejects_changed_pid(rollout, shared, monkeypatch, key):
    import demo_ops as ops
    _, current, events = rollout
    ops.deploy(shared, "second")
    show = ops.subprocess.check_output

    def changed(args, **kwargs):
        if args[2] == shared[key] and "MainPID" in args:
            return "202"
        return show(args, **kwargs)
    monkeypatch.setattr(ops.subprocess, "check_output", changed)
    with pytest.raises(RuntimeError, match="restarted"):
        ops.accept(shared)
    assert current.resolve().name == "first"
    assert not any(shared[key] in s.split()[2:] for s in events if s.startswith("systemctl stop"))


@pytest.mark.parametrize("cross", [False, True])
def test_shared_health_checks_both_sockets_and_all_units(shared, monkeypatch, cross):
    import demo_ops as ops
    calls, active = [], []
    monkeypatch.setattr(ops, "probe", lambda c: None)
    monkeypatch.setattr(ops, "check_running_model", lambda c: None)
    monkeypatch.setattr(ops.subprocess, "run", lambda args, **k: active.append(args[-1]) if "is-active" in args else None)
    def query(runtime, scope):
        calls.append((runtime, scope))
        match = (runtime == shared["runtime_dir"]) == (scope == "demo")
        return b"[]" if match or cross else b""
    monkeypatch.setattr(ops, "query_socket", query)
    if cross:
        with pytest.raises(RuntimeError, match="scope"):
            ops.healthy(shared)
    else:
        ops.healthy(shared)
        assert set(active) == {shared[k] for k in shared if k.endswith("_unit")}
        assert set(calls) == {(shared[k], scope) for k in ("runtime_dir", "live_runtime")
                              for scope in ("demo", "live")}


@pytest.mark.parametrize("field,value", [
    ("inference_group", "root"), ("live_user", "root"), ("search_unit", "root"),
    ("web_unit", "root"), ("live_password_file", "/etc/example-demo/database"),
    ("search_root", "/srv/example-demo/current"), ("live_runtime", "."),
    ("encoder_runtime", "x" * 100),
])
def test_shared_settings_fail_closed(shared, field, value):
    import demo_ops as ops
    with pytest.raises(ValueError):
        ops.validate({**shared, field: value})


@pytest.mark.parametrize("fault", ["swapped", "cross_scope", "offline"])
def test_shared_preflight_refuses_wrong_scope_before_stopping_services(rollout, shared, monkeypatch, fault):
    import demo_ops as ops
    c, current, events = rollout
    # Pin the real service layout independently of the candidate configuration.
    dirs = {c["demo_index_unit"]: c["runtime_dir"], c["live_index_unit"]: c["live_runtime"],
            c["search_unit"]: c["encoder_runtime"]}
    scopes = {c["runtime_dir"]: "demo", c["live_runtime"]: "live"}
    if fault == "swapped":
        for a, b in (("demo_index_unit", "live_index_unit"), ("runtime_dir", "live_runtime")):
            c[a], c[b] = c[b], c[a]

    def reply(directory, scope):
        if fault == "offline":
            raise TimeoutError()
        return b"[]" if fault == "cross_scope" or scopes[directory] == scope else b""

    monkeypatch.setattr(ops.subprocess, "check_output", lambda args, **kw:
                        dirs[args[2]] if "RuntimeDirectory" in args else "101")
    monkeypatch.setattr(ops, "query_socket", reply)
    monkeypatch.setattr(ops, "healthy", ops.check_sockets)
    with pytest.raises((ValueError, RuntimeError, OSError)):
        ops.deploy(shared, "second")
    assert not any(e.startswith(("systemctl stop", "systemd-run")) for e in events), events
    assert current.resolve().name == "first"
    assert not ops.pending(c).exists()


@pytest.mark.parametrize("unavailable", ["live_index_unit", "search_unit"])
def test_shared_timer_restores_demo_before_checking_unavailable_services(rollout, shared, monkeypatch, unavailable):
    import demo_ops as ops
    from subprocess import CalledProcessError
    c, current, events = rollout
    ops.deploy(shared, "second")
    saved = json.loads((ops.pending(c).parent / "demo-ready/settings.json").read_text())
    show = ops.subprocess.check_output

    def unavailable_unit(args, **kw):
        if args[2] == c[unavailable]:
            raise CalledProcessError(1, args)
        return show(args, **kw)

    events.clear()
    with monkeypatch.context() as outage:
        outage.setattr(ops.subprocess, "check_output", unavailable_unit)
        outage.setattr(ops, "healthy", lambda cfg: ops.shared_pids(cfg))
        with pytest.raises(CalledProcessError):
            ops.rollback(saved, "demo-ready")
    assert current.resolve().name == "first"
    assert f'systemctl start {c["demo_index_unit"]} {c["web_unit"]}' in events
    assert ops.pending(c).exists()
    ops.rollback(saved, "demo-ready")
    assert not ops.pending(c).exists()
    for event in events:
        if event.startswith(("systemctl start", "systemctl stop")):
            assert set(event.split()[2:]) <= {c["web_unit"], c["demo_index_unit"]}


def test_shared_rollback_still_refuses_changed_demo_runtime(rollout, shared, monkeypatch):
    import demo_ops as ops
    c, current, events = rollout
    ops.deploy(shared, "second")
    events.clear()
    show = ops.subprocess.check_output
    monkeypatch.setattr(ops.subprocess, "check_output", lambda args, **kw:
                        c["live_runtime"] if args[2] == c["demo_index_unit"] else show(args, **kw))
    with pytest.raises(RuntimeError, match="runtime"):
        ops.rollback(c, "demo-ready")
    assert not events and ops.pending(c).exists()


def test_code_only_timer_restores_both_units_without_init_or_index_restart(rollout):
    import demo_ops as ops
    cfg, current, events = rollout
    cfg.update(json.loads((OPS / "shared.example.json").read_text()))
    with pytest.raises(ValueError):
        ops.deploy(cfg, "second", code_unit=cfg["live_unit"])
    assert not events
    ops.deploy(cfg, "second", code_unit="demo-mcp")
    assert current.resolve().name == "second"
    ops.rollback(cfg, "demo-ready")
    assert current.resolve().name == "first"
    assert events.count("systemctl stop example-demo demo-mcp") == 2
    assert events.count("systemctl start example-demo demo-mcp") == 2
    assert not any(e.startswith("init ") or "example-search" in e or "example-live" in e for e in events)


def test_program_files_support_model_settings_and_older_releases(tmp_path):
    import demo_ops as ops
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/kg.py").write_text("legacy")
    web = tmp_path / "scripts/webapp.py"
    for has_manifest in (False, True):
        if has_manifest:
            (tmp_path / "manifest.json").write_text("{}")
        web.write_text("from reviews import validate_additions")
        assert "scripts/model_settings.py" not in ops.program_files(tmp_path)
        web.write_text("from model_settings import ModelSettings")
        assert "scripts/model_settings.py" in ops.program_files(tmp_path)
