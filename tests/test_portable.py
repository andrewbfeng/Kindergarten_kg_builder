"""A source and an empty receiving database, never a running site."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import psycopg
import pytest
from cryptography.fernet import Fernet

from conftest import ROOT, kg

sys.path.insert(0, str(ROOT / "deploy"))
import portable


@pytest.fixture
def pair():
    dsns = [os.getenv(k) for k in ("KG_TEST_DSN", "KG_TEST_DEMO_DSN")]
    if not all(dsns):
        pytest.skip("needs two disposable databases")
    assert dsns[0] != dsns[1]
    # Use fresh temporary databases, leaving other integration fixtures intact.
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    with psycopg.connect(dsns[0], autocommit=True) as db:
        if not db.execute("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("requires CREATEDB in disposable test cluster")
        names = ["kg_transfer_" + os.urandom(6).hex() for _ in range(2)]
        for name in names:
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield [make_conninfo(dsns[0], dbname=name) for name in names]
        finally:
            for name in names:
                db.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def test_install_and_restore_into_new_database_only(pair, sample, tmp_path):
    # Use an account that cannot match the ISO time separator and UTC hour (e.g. T01).
    src, dest = pair
    key = Fernet.generate_key()
    out = tmp_path / "school.kgb"
    portable.install(src, "live")
    with psycopg.connect(src) as db:
        assert kg.read_graph(db.cursor()) == dict(nodes=[], edges=[])
        kg.upsert_graph(db.cursor(), sample)
        db.execute("UPDATE kg_ai_access SET audience='agent', scope='live'")
        db.execute("INSERT INTO kg_mcp_draft(author,draft_id,graph) VALUES ('T0173429','draft','{}')")
        db.execute("""INSERT INTO kg_mcp_token(account,digest,suffix)
                      VALUES ('T0173429',repeat('a',64),'abcd')""")
        db.execute("""INSERT INTO kg_agent_client(account,name,access,digest,suffix,expires_at)
                      VALUES ('T0173429','Device','read',repeat('b',64),'abcd',now()+interval '1 day')""")
        db.execute("UPDATE kg_node SET embedding=array_fill(1.0,ARRAY[1024])::vector")
        before = kg.read_graph(db.cursor())
        access = db.execute("SELECT * FROM kg_ai_access ORDER BY id").fetchall()
    report = portable.backup(src, "live", out, key)
    assert report["counts"]["kg_node"] == len(sample["nodes"])
    assert out.stat().st_mode & 0o077 == 0
    # Short IDs can occur in random base64. Require one complete Fernet token
    # without any extra plaintext, then check the authenticated payload.
    encrypted = out.read_bytes()
    assert base64.urlsafe_b64encode(base64.urlsafe_b64decode(encrypted)) == encrypted
    payload = Fernet(key).decrypt(encrypted)
    tables = json.loads(payload)["tables"]
    assert "T0173429" in tables["kg_mcp_draft"]
    assert "kg_mcp_token" not in tables and "kg_agent_client" not in tables
    assert b"Device" not in payload
    assert "T0173429" not in json.dumps(report)
    with pytest.raises(FileExistsError):
        portable.backup(src, "live", out, key)
    with pytest.raises(ValueError):
        portable.restore(dest, "demo", out, key)
    with pytest.raises(ValueError):
        portable.restore(dest, "live", out, Fernet.generate_key())
    damaged = tmp_path / "truncated.kgb"
    damaged.write_bytes(out.read_bytes()[:-10])
    with pytest.raises(ValueError):
        portable.restore(dest, "live", damaged, key)
    with pytest.raises(ValueError):
        portable.restore(src, "live", out, key)
    result = portable.restore(dest, "live", out, key)
    assert result["counts"] == report["counts"]
    with psycopg.connect(dest) as db:
        assert kg.read_graph(db.cursor()) == before
        assert db.execute("SELECT * FROM kg_ai_access ORDER BY id").fetchall() == access
        assert db.execute("SELECT count(embedding) FROM kg_node").fetchone()[0] == len(before["nodes"])
        for table in ("kg_mcp_token","kg_agent_client"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        assert db.execute("SELECT author,draft_id FROM kg_mcp_draft").fetchall() == [("T0173429","draft")]
        db.execute("INSERT INTO kg_mcp_draft(author,draft_id,graph) VALUES ('T0173429','next','{}')")
    with pytest.raises(ValueError):
        portable.install(dest, "live")


def test_encrypted_transfer_validation_and_rollback(pair, tmp_path):
    src, dest = pair
    portable.install(src, "demo")
    key = Fernet.generate_key()
    archive = tmp_path/"backup.kgb"
    with psycopg.connect(src) as db:
        kg.upsert_graph(db.cursor(), dict(nodes=[{"id":"a", "label":"Activity",
            "props":{"name":"纸艺","photos":["s3://sample/photo.jpg"]}}], edges=[]))
        db.execute("UPDATE kg_model_settings SET sealed='secret'::bytea")
    with pytest.raises(ValueError):
        portable.backup(src, "live", archive, key)
    report = portable.backup(src, "demo", archive, key)
    assert report["external_reference_fields"] == 1 and report["model_key_required"]
    assert "s3://" not in str(report)
    document = portable.read_backup(archive, "demo", key)
    document["checks"]["shared"] = "invalid"
    archive.write_bytes(Fernet(key).encrypt(json.dumps(document).encode()))
    with pytest.raises(ValueError, match="Verification failed"):
        portable.restore(dest, "demo", archive, key)
    with psycopg.connect(dest) as db:
        assert db.execute("SELECT to_regclass('public.kg_node')").fetchone() == (None,)
    document["schema"] = "future"
    archive.write_bytes(Fernet(key).encrypt(json.dumps(document).encode()))
    with pytest.raises(ValueError, match="mismatch"):
        portable.read_backup(archive, "demo", key)


def test_release_contains_tracked_runtime_without_local_secrets(tmp_path, monkeypatch):
    import shutil
    repo = tmp_path / "repo"
    repo.mkdir()
    for folder in ("builder","db","web","scripts","ontology","deploy","docs"):
        shutil.copytree(ROOT / folder, repo / folder, ignore=shutil.ignore_patterns("__pycache__"))
    for path in ROOT.glob("requirements*.txt"):
        shutil.copyfile(path, repo/path.name)
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
    git("init", "-q")
    (repo/".env").write_text("private")
    git("add", ".")
    git("-c","user.name=Test","-c","user.email=test@example.org","commit","-qm","test")
    (repo/"scripts/webapp.py").write_text("uncommitted")
    monkeypatch.setattr(portable, "ROOT", repo)
    out = tmp_path/"site.tar.gz"
    report = portable.package(out)
    assert report["commit"] == git("rev-parse", "HEAD")
    with tarfile.open(out) as archive:
        assert ".env" not in archive.getnames()
        assert archive.extractfile("scripts/webapp.py").read() == (ROOT/"scripts/webapp.py").read_bytes()
        assert {"builder/index.html","deploy/portable.py","docs/portable.md","VERSION.json"} <= set(archive.getnames())
    with pytest.raises(FileExistsError):
        portable.package(out)


def test_cli_checks_credential_permissions_and_redacts_dsn(tmp_path):
    path = tmp_path / "backup.key"
    cmd = [sys.executable,str(ROOT / "deploy/portable.py")]
    subprocess.run([*cmd,"keygen","--key",str(path)], check=True)
    assert path.stat().st_mode & 0o077 == 0
    path.chmod(0o644)
    result = subprocess.run([*cmd,"backup","--scope","live","--key",str(path),"--file",str(tmp_path/"file")],
        env={**os.environ,"KG_PORTABLE_DSN":"secret-value"}, capture_output=True, text=True)
    assert result.returncode and "secret-value" not in result.stderr and "0600" in result.stderr


def test_receiver_role_boundary_and_history_transfer(pair, tmp_path):
    from psycopg import sql
    src, dest = pair
    portable.install(src, "live")
    with psycopg.connect(src) as db:
        # Also exercise preservation when the history migration is installed.
        if (ROOT / "db/graph_history.sql").exists():
            db.execute("""INSERT INTO kg_graph_version(actor,author,source,counts,affected,changes)
                          VALUES ('T01','T01','web','{}','{}','{}')""")
            db.execute("INSERT INTO kg_undo_request(version_id,requester) VALUES (1,'T01')")
    key = Fernet.generate_key()
    out = tmp_path/"transfer.kgb"
    portable.backup(src, "live", out, key)
    portable.restore(dest, "live", out, key)
    with psycopg.connect(dest) as db, db.transaction(force_rollback=True):
        if not db.execute("SELECT rolcreaterole OR rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("requires CREATEROLE in disposable test cluster")
        web, mcp = ["kg_role_"+os.urandom(6).hex() for _ in range(2)]
        for role in (web,mcp):
            db.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
        with pytest.raises(ValueError):
            portable.grant(db, "demo", web, mcp)
        with pytest.raises(ValueError):
            portable.grant(db, "live", web, web)
        portable.grant(db, "live", web, mcp)
        db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(web)))
        db.execute("INSERT INTO kg_node(id,label,name) VALUES ('n','Activity','Test')")
        if (ROOT / "db/graph_history.sql").exists():
            assert db.execute("SELECT requester FROM kg_undo_request").fetchone() == ("T01",)
            assert db.execute("""INSERT INTO kg_graph_version(actor,author,source,counts,affected,changes)
                             VALUES ('T02','T02','web','{}','{}','{}') RETURNING id""").fetchone() == (2,)
        db.execute("RESET ROLE")
        db.execute("""INSERT INTO kg_mcp_draft(author,draft_id,status,graph,reviewer,decided_at)
                      VALUES ('T01','only','approved','{"nodes":[{"id":"n","label":"Activity"},
                      {"id":"absent","label":"Activity"}],"edges":[]}', 'OWNER', now())""")
        db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(mcp)))
        assert db.execute("SELECT * FROM kg_mcp_current_additions").fetchall() == [("T01","n","Activity",None)]
        assert db.execute("SELECT count(*) FROM kg_ai_current").fetchone() == (0,)
        assert not db.execute("SELECT has_table_privilege('kg_node','SELECT')").fetchone()[0]
        assert not db.execute("SELECT has_table_privilege('kg_node','DELETE')").fetchone()[0]
        assert not db.execute("SELECT has_column_privilege('kg_mcp_draft','status','UPDATE')").fetchone()[0]


def test_model_mismatch_requires_explicit_rebuild(pair, tmp_path, monkeypatch):
    src, dest = pair
    key = Fernet.generate_key()
    out = tmp_path/"old.kgb"
    portable.install(src, "live")
    with psycopg.connect(src) as db:
        db.execute("""INSERT INTO kg_node(id,label,name,embedding)
                      VALUES ('n','Activity','演练',array_fill(1.0,ARRAY[1024])::vector)""")
    portable.backup(src, "live", out, key)
    monkeypatch.setenv("KG_PORTABLE_MODEL_ID", "different-1024-contract")
    with pytest.raises(ValueError, match="model"):
        portable.restore(dest, "live", out, key)
    portable.restore(dest, "live", out, key, rebuild=True)
    with psycopg.connect(dest) as db:
        assert db.execute("SELECT id,embedding FROM kg_node").fetchone() == ("n", None)


def test_course_portable_round_trip(pair, curriculum, tmp_path):
    src, dest = pair
    key = Fernet.generate_key()
    out = tmp_path / "course.kgb"
    portable.install(src, "demo")
    with psycopg.connect(src) as db:
        kg.upsert_graph(db.cursor(), curriculum)
        before = kg.read_graph(db.cursor())
    portable.backup(src, "demo", out, key)
    portable.restore(dest, "demo", out, key)
    with psycopg.connect(dest) as db:
        assert kg.read_graph(db.cursor()) == before
        assert not db.execute("SELECT * FROM kg_ai_link").fetchall()
