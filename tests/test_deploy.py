"""Server deployment files: docker-compose.yml and deploy/*.sh (no real Docker needed)."""
import gzip
import os
import shutil
import subprocess
import time

import pytest
import yaml

from conftest import ROOT

SCRIPTS = sorted((ROOT / "deploy").glob("*.sh"))
FAKE_DOCKER = """#!/bin/bash
# stand-in for docker: logs its arguments, prints a fake dump for pg_dump
echo "$*" >> "$FAKE_LOG"
case "$*" in *pg_dump*) echo "-- fake dump";; esac
"""


def test_compose_binds_localhost_and_reads_password_from_env():
    db = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]["db"]
    assert all(str(p).startswith("127.0.0.1:") for p in db["ports"]), "Postgres must not listen on public interfaces"
    assert "${POSTGRES_PASSWORD" in db["environment"]["POSTGRES_PASSWORD"]


def test_env_example_has_no_real_password():
    text = (ROOT / ".env.example").read_text()
    assert "POSTGRES_PASSWORD=change-me" in text


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_pass_shellcheck(script):
    if not shutil.which("shellcheck"):
        pytest.skip("shellcheck not installed (pip install -r requirements-dev.txt)")
    subprocess.run(["shellcheck", str(script)], check=True)


@pytest.fixture
def sandbox(tmp_path):
    """A copy of the repo's deploy files plus a fake `docker` on PATH."""
    shutil.copytree(ROOT / "deploy", tmp_path / "deploy")
    shutil.copy(ROOT / "docker-compose.yml", tmp_path)
    shutil.copy(ROOT / ".env.example", tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_LOG=str(tmp_path / "docker.log"))
    return tmp_path, env


def run(sandbox, script, extra_env=None):
    root, env = sandbox
    return subprocess.run(["bash", str(root / "deploy" / script)], env={**env, **(extra_env or {})},
                          capture_output=True, text=True)


def test_up_refuses_without_env_file(sandbox):
    r = run(sandbox, "up.sh")
    assert r.returncode != 0 and ".env" in r.stderr


def test_up_refuses_default_password(sandbox):
    root, _ = sandbox
    for weak in ("change-me", "kg"):
        (root / ".env").write_text(f"POSTGRES_PASSWORD={weak}\n")
        r = run(sandbox, "up.sh")
        assert r.returncode != 0 and "password" in r.stderr.lower()


def test_up_starts_db_with_strong_password(sandbox):
    root, _ = sandbox
    (root / ".env").write_text("POSTGRES_PASSWORD=Xq7-long-random-secret\n")
    r = run(sandbox, "up.sh")
    assert r.returncode == 0, r.stderr
    assert "compose up -d db" in (root / "docker.log").read_text()


def test_backup_writes_dump_and_keeps_14_days(sandbox):
    root, _ = sandbox
    backups = root / "backups"
    backups.mkdir()
    old = backups / "kg-20200101-000000.sql.gz"
    old.write_bytes(b"x")
    os.utime(old, (time.time() - 20 * 86400,) * 2)
    recent = backups / "kg-recent.sql.gz"
    recent.write_bytes(b"x")
    r = run(sandbox, "backup.sh", {"BACKUP_DIR": str(backups)})
    assert r.returncode == 0, r.stderr
    new = [p for p in backups.glob("kg-*.sql.gz") if p not in (old, recent)]
    assert len(new) == 1 and gzip.decompress(new[0].read_bytes()) == b"-- fake dump\n"
    assert not old.exists(), "backups older than 14 days are removed"
    assert recent.exists()


def test_kg_runs_local_cli_without_interpreting_password(sandbox):
    root, env = sandbox
    password = "secret/$(exit 42)@pw"
    (root / ".env").write_text(f"POSTGRES_PASSWORD={password}\n")
    python = root / ".venvs/kg/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("""#!/bin/bash
set -eu
test "$PGPASSWORD" = "$EXPECTED"
test "$KG_DSN" = 'host=127.0.0.1 port=5432 user=kg dbname=kg'
test "$#" = 3 && test "$1" = scripts/kg.py && test "$2" = search && test "$3" = '午睡 入睡'
""")
    python.chmod(0o755)
    subprocess.run(["bash", str(root / "deploy/kg.sh"), "search", "午睡 入睡"],
                   env={**env, "HOME": str(root), "EXPECTED": password}, check=True)


def test_install_search_stages_website_and_private_worker_without_enabling(tmp_path):
    log = tmp_path / "calls"
    for tool in ("install", "systemctl"):
        fake = tmp_path / tool
        fake.write_text('#!/bin/bash\necho "$0 $*" >> "$LOG"\n')
        fake.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", LOG=str(log))
    subprocess.run(["bash", str(ROOT / "deploy/install-search.sh")], env=env, check=True)
    calls = log.read_text()
    for path in ("scripts/search_service.py", "scripts/webapp.py", "builder/index.html", "deploy/kg-search.service"):
        assert path in calls
    assert "daemon-reload" in calls and "enable" not in calls and "restart" not in calls
    unit = (ROOT / "deploy/kg-search.service").read_text()
    assert "RuntimeDirectory=kg-search" in unit and "RuntimeDirectoryMode=0700" in unit
    assert "HF_HUB_OFFLINE=1" in unit and "MemoryMax=" in unit


def test_mcp_workers_are_supervised_and_use_bounded_private_listener():
    unit = (ROOT / "deploy/kg-mcp.service").read_text()
    for setting in ("Restart=on-failure", "--workers 2", "--host 127.0.0.1", "--no-access-log",
                    "--backlog 32", "KG_MCP_MAX_INFLIGHT=6", "NoNewPrivileges=yes"):
        assert setting in unit
    assert "KG_MCP_TOKEN" not in unit


def test_mcp_client_routes_match_both_nginx_locations():
    import re
    server = (ROOT / "docs/mcp.md").read_text()
    client = (ROOT / "docs/mcp-clients.md").read_text()
    routes = set(re.findall(r"^location = (/mcp[^ ]*) \{", server, re.M))
    assert routes == {"/mcp", "/mcp-live"}
    for heading in ("## 1.", "## 5."):
        section = client.split(heading, 1)[1].split("\n## ", 1)[0]
        assert set(re.findall(r"(/mcp(?:-live)?)`", section)) == routes
