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
    monkeypatch.setattr(ops.subprocess, "check_output", lambda *a, **kw: "101\n")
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
