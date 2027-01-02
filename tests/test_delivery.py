"""No external requests, host credentials or real systemd units."""
import io
import json
import subprocess
import sys
import tarfile

import pytest

from conftest import ROOT

OPS = ROOT / "deploy/demo"
sys.path.insert(0, str(OPS))


def test_package_pins_commit_files_and_policy(tmp_path, monkeypatch):
    import bundle
    assert "scripts/agent_api.py" in bundle.FILES
    assert "scripts/model_settings.py" in bundle.FILES
    assert "scripts/graph_history.py" in bundle.FILES
    assert "db/curriculum.sql" in bundle.FIXED
    # Build a real committed fixture, including new runtime modules before the first commit.
    import shutil
    repo = tmp_path / "repo"
    for name in bundle.FILES:
        (repo / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, repo / name)
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
    git("init", "-q")
    git("add", ".")
    git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "fixture")
    sha = git("rev-parse", "HEAD")
    monkeypatch.setattr(bundle, "__file__", str(repo / "deploy/demo/bundle.py"))
    output = tmp_path / "demo.tar"
    bundle.build(sha, output)
    with tarfile.open(output) as archive:
        assert set(archive.getnames()) == set(bundle.FILES) | {"manifest.json"}
    folder = tmp_path / "release"
    doc = bundle.install(output.read_bytes(), sha, folder)
    assert doc["sha"] == sha and doc["version"]
    assert (folder / "scripts/kg_mcp.py").is_file()
    assert bundle.verify(folder, sha) == doc
    import demo_ops
    assert set(demo_ops.program_files(folder)) == set(bundle.NAMES)
    with pytest.raises(ValueError):
        bundle.install(output.read_bytes(), "0" * 40, tmp_path / "bad")
    with pytest.raises(ValueError):
        bundle.install(output.read_bytes(), sha, tmp_path / "bad-policy", dict(doc, policy="other"))
    extra = folder / "scripts/override.py"
    extra.touch()
    with pytest.raises(ValueError):
        bundle.verify(folder, sha)
    extra.unlink()
    (folder / "builder/index.html").write_text("changed")
    with pytest.raises(ValueError):
        bundle.verify(folder, sha)
    with tarfile.open(output, "a") as archive:
        archive.addfile(tarfile.TarInfo("../escape"), io.BytesIO())
    with pytest.raises(ValueError):
        bundle.install(output.read_bytes(), sha, tmp_path / "unsafe")
    assert not (tmp_path / "escape").exists()


def test_workflow_only_builds_after_main_tests():
    import yaml
    cfg = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    job = cfg["jobs"]["demo-package"]
    assert set(job["needs"]) == {"python", "builder"}
    assert "github.event_name == 'push'" in job["if"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "github.repository == 'andrewbfeng/Kindergarten_kg_builder'" in job["if"]
    assert job["permissions"] == {"contents": "read", "id-token": "write", "attestations": "write"}
    assert job["runs-on"] == "ubuntu-latest"
    checkout, build, attest, upload = job["steps"]
    assert checkout["with"]["persist-credentials"] is False
    assert "bundle.py" in build["run"]
    assert attest["uses"].startswith("actions/attest-build-provenance@")
    assert upload["with"]["path"] == attest["with"]["subject-path"]
    assert upload["with"]["name"] == "kg-demo-${{ github.sha }}"


def test_only_successful_current_push_and_verified_archive(monkeypatch):
    import delivery as d
    import zipfile
    sha = "a" * 40
    run = dict(id=5, head_sha=sha, event="push", head_branch="main", status="completed",
               conclusion="success", head_repository={"full_name": d.REPO})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("demo.tar", b"demo")
    data = out.getvalue()
    calls = []

    def gh(*args):
        calls.append(args)
        if args[0] == "attestation":
            assert args[2] and "--deny-self-hosted-runners" in args
            assert args[args.index("--source-ref")+1] == "refs/heads/main"
            assert args[args.index("--source-digest")+1] == sha
            assert args[args.index("--signer-workflow")+1] == d.REPO + "/.github/workflows/test.yml"
            return b""
        if args[1].endswith("/zip"):
            return data
        if args[1].endswith("/artifacts"):
            return json.dumps({"artifacts": [dict(id=7, expired=False, name="kg-demo-"+sha,
                                                  size_in_bytes=len(data), digest="sha256:"+d.bundle.digest(data))]})
        if "runs?" in args[1]:
            return json.dumps({"workflow_runs": [run]})
        if "compare/" in args[1]:
            return '{"status":"behind"}'
        return json.dumps({"sha": sha})

    monkeypatch.setattr(d, "gh", gh)
    assert d.download(sha) == b"demo"
    assert calls[-1][0] == "attestation"
    with pytest.raises(ValueError):
        d.download("b"*40)
    with pytest.raises(ValueError):
        d.download(sha, previous="b"*40)
    for key, value in (("event", "pull_request"), ("conclusion", "failure"),
                       ("head_branch", "other"), ("head_sha", "b"*40)):
        original = run[key]
        run[key] = value
        with pytest.raises(ValueError):
            d.download(sha)
        run[key] = original


def test_readonly_acceptance_against_disposable_graph(monkeypatch, capsys):
    import argparse
    import asyncio
    import os
    import httpx
    import kg_mcp
    import knowledge
    import demo_check as check
    import psycopg
    from conftest import SAMPLE_PATH, kg, share_sample

    dsn = os.getenv("KG_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable database")
    monkeypatch.setattr(kg, "DSN", dsn)
    kg.cmd_init(None)
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=True, force=False))
    monkeypatch.setattr(check.ops, "owner_connection", lambda c: {"conninfo": dsn})
    with psycopg.connect(dsn, autocommit=True) as db:
        share_sample(db, "demo")
        for script in ("mcp_drafts", "mcp_revisions"):
            db.execute((ROOT / f"db/{script}.sql").read_text())
        db.execute("UPDATE kg_ai_access SET audience='internal',scope=NULL WHERE id='cs-blocks'")
        with pytest.raises(RuntimeError, match="index"):
            check.snapshot({})
        db.execute("""INSERT INTO kg_ai_vector SELECT id,fingerprint,
                       array_fill(1.0, ARRAY[1024])::vector FROM kg_ai_source""")
        state = check.snapshot({})
        assert "cs-nap" in state["visible"] and "cs-blocks" not in state["visible"]
        for script in ("ai_sharing", "ai_relationships"):
            db.execute((ROOT / f"db/{script}.sql").read_text())
        try:
            migrated = check.snapshot({})
            assert migrated["links"] == state["links"]
            db.execute("UPDATE kg_ai_edge_access SET revision=gen_random_uuid()")
            assert check.snapshot({}) != migrated
        finally:
            db.execute("DROP TABLE kg_ai_edge_access CASCADE")
            db.execute((ROOT / "db/ai_search.sql").read_text())
        db.execute("UPDATE kg_ai_scope SET scope='live'")
        with pytest.raises(RuntimeError, match="scope"):
            check.snapshot({})
        db.execute("UPDATE kg_ai_scope SET scope='demo'")

    async def encode(*args):
        return [1.] * 1024

    monkeypatch.setattr(knowledge, "query_vector", encode)
    responses = {}

    async def post(request):
        app = kg_mcp.create_server(dsn, drafts=True, revisions=True, search_scope="demo",
                                   encoder_socket="test").streamable_http_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"
        ) as client:
            response = await client.post("/mcp", json=request,
                                         headers={"Accept": "application/json, text/event-stream"})
            return response.json()["result"]

    def rpc(path, request, expected):
        if path == "/mcp-live":
            assert expected == 401
            return
        name = request.get("params", {}).get("name", "list")
        key = (name, json.dumps(request.get("params")))
        if key not in responses:
            responses[key] = asyncio.run(post(request))
        return responses[key]

    check.probe(state, "cs-nap", rpc)
    catalog = next(v for (k, _), v in responses.items() if k == "list")
    full = catalog["tools"]
    catalog["tools"] = [t for t in full if t["name"] not in ("save_draft", "propose_revision", "validate_draft", "list_drafts")]
    check.probe(state, "cs-nap", rpc, access="read")
    with pytest.raises(RuntimeError):
        check.probe(state, "cs-nap", rpc, access="write")
    catalog["tools"] = [t for t in full if t["name"] not in ("save_draft", "propose_revision", "validate_draft")]
    check.probe(state, "cs-nap", rpc, access="drafts")
    with pytest.raises(RuntimeError):
        check.probe(state, "cs-nap", rpc, access="read")
    catalog["tools"] = full
    with pytest.raises(RuntimeError):
        check.probe(state, "cs-nap", rpc, access="read")
    result = next(v for (k, _), v in responses.items() if k == "search_knowledge")["structuredContent"]
    result["mode"] = "keyword"
    with pytest.raises(RuntimeError):
        check.probe(state, "cs-nap", rpc)
    result["mode"] = "hybrid"
    result["nodes"].append({"id": "cs-blocks"})
    with pytest.raises(RuntimeError):
        check.probe(state, "cs-nap", rpc)
    assert "cs-nap" not in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["plan", "apply", "drift", "stale", "pending", "repeat"])
def test_delivery_gate(monkeypatch, tmp_path, mode):
    import delivery as d
    old, new = "a"*40, "b"*40
    root = tmp_path / "releases"
    (root / old).mkdir(parents=True)
    (tmp_path / "current").symlink_to(root / old)
    cfg = dict(root=str(tmp_path), backup_dir=str(tmp_path))
    events = []
    if mode == "pending":
        d.ops.pending(cfg).touch()
    if mode == "repeat":
        (root / new).mkdir()
    monkeypatch.setattr(d.bundle, "verify", lambda p, sha: {"sha": sha})
    monkeypatch.setattr(d.bundle, "install", lambda data, sha, folder, base: folder.mkdir())
    monkeypatch.setattr(d, "download", lambda sha, previous: b"verified")
    monkeypatch.setattr(d, "audit", lambda *args: "changed" if mode == "drift" and events else "stable")
    monkeypatch.setattr(d.ops, "deploy", lambda c, name, code_unit: events.append(("deploy", name, code_unit)))
    monkeypatch.setattr(d.ops, "rollback", lambda c: events.append("rollback"))
    monkeypatch.setattr(d.ops, "accept", lambda c: events.append("accept"))
    heads = iter([new, "c"*40] if mode == "stale" else [new]*5)
    monkeypatch.setattr(d, "head", lambda: next(heads))
    if mode in ("plan", "apply"):
        d.run(cfg, "demo-mcp", "live-mcp", None, mode)
    else:
        with pytest.raises(RuntimeError):
            d.run(cfg, "demo-mcp", "live-mcp", None, "apply")
    if mode in ("apply", "drift"):
        assert events == [("deploy", new, "demo-mcp"), "rollback" if mode == "drift" else "accept"]
    else:
        assert events == []
        assert (root / new).exists() == (mode == "repeat")


def test_pull_timer_is_opt_in_and_service_bounded():
    service = (OPS / "delivery.service").read_text()
    timer = (OPS / "delivery.timer").read_text()
    assert "Type=oneshot" in service and "TimeoutStartSec=600" in service
    assert "LoadCredential=github:" in service and "LoadCredential=mcp:" in service
    assert "ProtectSystem=strict" in service and " %i" in service
    assert "Unit=kg-delivery@apply.service" in timer and "OnUnitInactiveSec=" in timer


def test_gh_only_runs_as_dedicated_reader(monkeypatch, tmp_path):
    import delivery as d
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    (tmp_path / "github").write_text("reader")
    (tmp_path / "mcp").write_text("demo-only")
    monkeypatch.setattr(d.shutil, "chown", lambda *a, **kw: None)

    def command(args, **kw):
        assert args == ["/usr/bin/gh", "api", "dummy"]
        assert kw["user"] == kw["group"] == "kg-fetch" and kw["extra_groups"] == []
        assert kw["env"]["GH_TOKEN"] == "reader" and "demo-only" not in str(kw)
        return subprocess.CompletedProcess(args, 0, b"data")
    monkeypatch.setattr(d.subprocess, "run", command)
    assert d.gh("api", "dummy") == b"data"


def test_download_user_has_isolated_writable_home(monkeypatch, tmp_path):
    import delivery as d
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    (tmp_path / "github").write_text("reader")
    seen = []
    monkeypatch.setattr(d.shutil, "chown", lambda path, **kw: seen.append(path))
    def execute(args, **kw):
        assert kw["env"]["HOME"] == seen[0] and d.Path(seen[0]).is_dir()
        return subprocess.CompletedProcess(args, 0, b"data")
    monkeypatch.setattr(d.subprocess, "run", execute)
    d.gh("attestation", "verify")
    assert not d.Path(seen[0]).exists()


def test_audit_requires_correct_consumer_and_stable_unit_names(monkeypatch, tmp_path):
    import delivery as d
    target = tmp_path / "new"
    target.mkdir()
    (tmp_path / "current").symlink_to(target)
    cfg = dict(root=str(tmp_path), web_unit="web")
    monkeypatch.setattr(d.ops, "release", lambda c, sha: target)
    monkeypatch.setattr(d.bundle, "verify", lambda folder, sha: {})
    monkeypatch.setattr(d.ops, "check_layout", lambda c: None)
    monkeypatch.setattr(d.ops, "healthy", lambda c: None)
    monkeypatch.setattr(d.ops, "running_pid", lambda u: "1")
    monkeypatch.setattr(d.ops, "unit_property", lambda u, k: "other")
    with pytest.raises(RuntimeError):
        d.audit(cfg, "demo-mcp", "live-mcp", None, "new")


@pytest.mark.parametrize("fault", ["blocked", "legacy", "missing", "wrong", "writable", "private", "ok"])
def test_independent_code_root(monkeypatch, tmp_path, fault):
    import delivery as d
    root = tmp_path / "code"
    web = tmp_path / "web"
    settings = web / "private"
    settings.mkdir(parents=True)
    target = root / "releases" / ("a"*40)
    (target / "scripts").mkdir(parents=True)
    (root / "current").symlink_to(target)
    flags = settings / "revisions.env"
    if fault != "missing":
        flags.write_text("KG_MCP_REVISIONS=demo\n")
    cfg = dict(root=str(root), web_unit="web", credentials_dir=str(settings),
               backup_dir=str(tmp_path / "backup"))
    properties = dict(WorkingDirectory=str(root / "current/scripts"), User="app",
                      ReadOnlyPaths="" if fault == "writable" else str(root),
                      InaccessiblePaths={"blocked": str(root), "private": ""}.get(fault, str(web)),
                      EnvironmentFiles=str(target/"revisions.env" if fault == "legacy" else flags)
                      + " (ignore_errors=no)")
    monkeypatch.setattr(d.ops, "unit_property", lambda u, k: properties[k])
    monkeypatch.setattr(d.ops, "running_pid", lambda u: u)
    proc = tmp_path / "proc"
    for u in ("web", "mcp"):
        (proc / u).mkdir(parents=True)
        (proc / u / "cwd").symlink_to(web if fault == "wrong" and u == "mcp" else target / "scripts")
    if fault == "ok":
        d.check_consumers(cfg, "mcp", target, proc=proc, private=web)
    else:
        with pytest.raises(RuntimeError):
            d.check_consumers(cfg, "mcp", target, proc=proc, private=web)


def test_readonly_check_verifies_named_backup_without_switching(tmp_path, monkeypatch):
    import delivery as d
    archive = tmp_path / "demo-1"
    archive.mkdir()
    for f in ("database.dump", "program.tar"):
        (archive / f).write_bytes(b"archive")
    (archive / "SHA256SUMS").write_text(d.ops.manifest(archive))
    cfg = {"backup_dir": str(tmp_path)}
    d.check_backup(cfg, archive.name)
    (archive / "program.tar").write_bytes(b"corrupt")
    with pytest.raises(RuntimeError):
        d.check_backup(cfg, archive.name)
    with pytest.raises(ValueError):
        d.check_backup(cfg, "../other")


def test_hosted_systemd_isolation():
    """Use transient non-root consumers on the disposable GitHub Ubuntu VM."""
    import os
    from pathlib import Path
    import tempfile
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or not Path("/run/systemd/system").is_dir():
        pytest.skip("requires the disposable hosted Ubuntu VM")
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        base = Path(tmp)
        base.chmod(0o755)
        code, web = base / "code", base / "web"
        web.mkdir()
        (web / "marker").touch()
        flags = web / "revisions.env"
        flags.write_text("KG_MCP_REVISIONS=demo\n")
        for version in ("old", "new"):
            scripts = code / version / "scripts"
            scripts.mkdir(parents=True)
            (scripts / version).touch()
            scripts.chmod(0o777)  # isolate the effect of the read-only mount
        import demo_ops as ops
        for version in ("old", "new", "old"):
            ops.point_current(code / "current", code / version)
            for role in ("web", "mcp"):
                restrictions = (f"InaccessiblePaths={web}" if role == "mcp"
                                else f"EnvironmentFile={flags}")
                script = ('test ! -e "$1/marker"' if role == "mcp"
                          else 'test "$KG_MCP_REVISIONS" = demo')
                subprocess.run(["sudo", "-n", "systemd-run", "--wait", "--pipe",
                                "--collect", "-p", "User=nobody", "-p", restrictions,
                                "-p", f"ReadOnlyPaths={code}",
                                "-p", f"WorkingDirectory={code}/current/scripts",
                                "/bin/sh", "-ec", 'test -r "$2"; test ! -w .; ' + script,
                                "probe", str(web), version], check=True, timeout=25)
