"""All transfers use temporary databases and synthetic identities."""
import hashlib
import json
import os
import subprocess
import sys

import psycopg
from psycopg import sql
import pytest
import pyrage

from conftest import ROOT, kg
from test_portable import pair, portable
from test_reviews import login, school
import webapp
import backup_admin as ops

API = "/api/backups"


def test_sealed_portable_backup_and_offline_drill(pair, tmp_path):
    src, dest = pair
    portable.install(src, "demo")
    with psycopg.connect(src) as db:
        kg.upsert_graph(db.cursor(), dict(nodes=[{"id":"sample", "label":"Activity",
            "props":{"name":"纸艺","photos":["s3://secret/photo.jpg"]}}], edges=[]))
    owner = pyrage.x25519.Identity.generate()
    recipient = str(owner.to_public())
    with pytest.raises(ValueError):
        ops.create(tmp_path, src, "live", recipient)
    report = ops.create(tmp_path, src, "demo", recipient)
    assert report["nodes"] == report["references"] == 1
    assert report["edges"] == report["versions"] == report["drafts"] == 0
    assert "s3://" not in str(report) and "纸艺" not in str(report)
    folder = tmp_path / report["id"]
    assert folder.stat().st_mode & 0o077 == 0
    assert ops.verify(folder, "demo") == report
    with pytest.raises(ValueError):
        ops.verify(folder, "live")
    with pytest.raises(pyrage.DecryptError):
        ops.drill(folder, dest, "demo", pyrage.x25519.Identity.generate())
    receipt = ops.drill(folder, dest, "demo", owner)
    assert receipt["id"] == report["id"] and receipt["digest"] == report["digest"]
    with psycopg.connect(dest) as db:
        assert db.execute("SELECT name FROM kg_node").fetchone()[0] == "纸艺"
    with pytest.raises(ValueError):
        ops.drill(folder, dest, "demo", owner)
    (folder / "key.age").write_bytes(b"bad")
    with pytest.raises(ValueError):
        ops.verify(folder, "demo")


def test_jobs_bound_to_scope_backup_and_trusted_drill(pair, tmp_path):
    src, dest = pair
    portable.install(src, "demo")
    owner = pyrage.x25519.Identity.generate()
    service = ops.Jobs(tmp_path, src, "demo", str(owner.to_public()))
    assert service.handle("demo", "status")["latest"] is None
    for args in [("live", "create"), ("demo", "restore"), ("demo","verify")]:
        with pytest.raises(ValueError):
            service.handle(*args)
    assert service.handle("demo", "create")["running"] == "create"
    with pytest.raises(ValueError):
        service.handle("demo", "create")
    service.job.result(10)
    status = service.handle("demo", "status")
    latest = status["latest"]
    assert latest["verified"] and not status["drill"] and not latest["rebuild"]
    assert "schema" not in latest and "model" not in latest
    with pytest.raises(ValueError):
        service.handle("demo", "verify", "f"*32)
    with pytest.raises(ValueError):
        service.handle("demo", "create")  # cooldown
    folder = tmp_path / latest["id"]
    receipt = ops.drill(folder, dest, "demo", owner)
    for bad in [dict(receipt, scope="live"), dict(receipt, digest="bad"), dict(receipt,id="../x")]:
        with pytest.raises(ValueError):
            ops.record(tmp_path, "demo", bad)
    ops.record(tmp_path, "demo", dict(receipt, secret="never return"))
    status = service.handle("demo", "status")
    assert status["drill"]["completed"] == receipt["completed"]
    assert "secret" not in str(status)
    (folder/"data.kgb").write_bytes(b"broken")
    assert service.handle("demo", "verify", latest["id"])["running"] == "verify"
    service.job.result(10)
    restarted = ops.Jobs(tmp_path, src, "demo", str(owner.to_public()))
    status = restarted.handle("demo", "status")
    assert status["failed"] == "verify" and not status["latest"]["verified"]
    with pytest.raises(ValueError):
        ops.Jobs(tmp_path, src, "live", str(owner.to_public()))


def test_only_admin_can_send_fixed_commands(school, monkeypatch, tmp_path):
    owner = login(school, "OWNER")
    assert owner.post(API, json={"action":"status"}).status_code == 404
    monkeypatch.setenv("KG_BACKUP_SOCKET", str(tmp_path/"absent.sock"))
    monkeypatch.setenv("KG_BACKUP_SCOPE","live")
    app = webapp.create_app()
    for teacher in ("T01", "T03"):
        teacher = login(app, teacher)
        assert 'data-backups="true"' not in teacher.get("/").text
        assert teacher.post(API, json={"action":"status"}).status_code == 403
    owner = login(app, "OWNER")
    assert 'data-backups="true"' in owner.get("/").text
    for body in [dict(action="restore"), dict(action="create", path="/tmp"), dict(action="verify"),
                 dict(action="status", scope="demo"), dict(action=[]), dict(action="verify", id="../x")]:
        assert owner.post(API, json=body).status_code == 400
    assert owner.post(API, json=dict(action="create"), headers={"Sec-Fetch-Site":"cross-site"}).status_code == 403
    assert login(app, "DEMO").post(API, json=dict(action="status")).status_code == 404
    response = owner.post(API, json=dict(action="status"))
    assert response.status_code == 503 and "absent.sock" not in response.text


def test_demo_requires_management_code_and_socket_scope(school, pair, tmp_path, monkeypatch):
    import threading
    monkeypatch.setenv("KG_MCP_SCOPE", "demo")
    monkeypatch.setenv("KG_AI_SHARING", "demo")
    monkeypatch.setenv("KG_BACKUP_SCOPE", "demo")
    code = "a"*43
    monkeypatch.setenv("KG_AI_DEMO_KEY_SHA256", hashlib.sha256(code.encode()).hexdigest())
    path = str(tmp_path / "test.sock")
    monkeypatch.setenv("KG_BACKUP_SOCKET", path)
    demo = login(webapp.create_app(), "DEMO")
    assert 'data-backups="verify"' in demo.get("/").text
    for key in ("", "b"*43):
        assert demo.post(API, json=dict(action="create", key=key)).status_code == 403
    portable.install(pair[0],"demo")
    jobs = ops.Jobs(tmp_path, pair[0], "demo", str(pyrage.x25519.Identity.generate().to_public()))
    with ops.server(path, jobs) as worker:
        thread = threading.Thread(target=worker.serve_forever, daemon=True)
        thread.start()
        try:
            def command(action):
                return demo.post(API, json=dict(action=action, key=code))
            response = command("create")
            assert response.json["running"] == "create" and code not in response.text
            jobs.job.result(10)
            assert command("status").json["latest"]["nodes"] == 0
            assert command("create").status_code == 409
            monkeypatch.setenv("KG_MCP_SCOPE","live")
            monkeypatch.setenv("KG_BACKUP_SCOPE","live")
            owner = login(webapp.create_app(), "OWNER")
            assert owner.post(API, json=dict(action="status")).status_code == 503
        finally:
            worker.shutdown()
            thread.join()


def test_operator_cli_round_trip_and_failure_redaction(pair, tmp_path):
    src, dest = pair
    portable.install(src, "live")
    owner = pyrage.x25519.Identity.generate()
    report = ops.create(tmp_path, src, "live", str(owner.to_public()))
    def cli(action, payload, *args):
        return subprocess.run([sys.executable, str(ROOT/"deploy/backup_admin.py"), action,
            "--scope","live","--folder",str(tmp_path), *args], input=payload, capture_output=True,
            env=dict(os.environ, KG_DRILL_DSN=dest), text=True)
    wrong = cli("drill", "secret-example", "--id",report["id"])
    assert wrong.returncode and "secret-example" not in wrong.stderr and not wrong.stdout
    result = cli("drill", "# generated\n"+str(owner)+"\n", "--id",report["id"])
    assert result.returncode == 0 and json.loads(result.stdout)["id"] == report["id"]
    assert str(owner) not in result.stdout + result.stderr
    assert cli("record", result.stdout).returncode == 0
    assert json.loads((tmp_path/"drill.json").read_bytes()) == json.loads(result.stdout)


def test_service_preflight_requires_scoped_read_only_source(pair):
    src, _ = pair
    portable.install(src, "live")
    with psycopg.connect(src) as db:
        with pytest.raises(ValueError):
            ops.check_source(db, "live")  # database owner
        if not db.execute("SELECT rolcreaterole OR rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("needs CREATEROLE in the disposable cluster")
        role = sql.Identifier("kg_backup_" + os.urandom(5).hex())
        db.execute(sql.SQL("CREATE ROLE {}").format(role))
        db.execute(sql.SQL("""GRANT SELECT ON kg_node, kg_edge, kg_chunk, kg_mcp_draft, kg_ai_withheld,
            kg_ai_access, kg_ai_edge_access, kg_ai_vector, kg_model_settings, kg_history_start,
            kg_graph_version, kg_undo_request, kg_ai_binding, kg_label, kg_rel_type, kg_ai_current,
            kg_ai_link TO {}""").format(role))
        db.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
        ops.check_source(db, "live")
        with pytest.raises(ValueError):
            ops.check_source(db, "demo")
        assert portable.snapshot(db, "live")["counts"]["kg_node"] == 0
        db.execute("RESET ROLE")
        db.execute(sql.SQL("GRANT SELECT(digest) ON kg_agent_client TO {}").format(role))
        db.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
        with pytest.raises(ValueError):
            ops.check_source(db, "live")
        db.rollback()
