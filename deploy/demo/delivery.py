"""Pull only successful, attested main builds. Install alongside trusted demo_ops."""
import argparse
import fcntl
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

import bundle
import demo_ops as ops
import demo_check

REPO = "andrewbfeng/Kindergarten_kg_builder"
WORKFLOW = "test.yml"


def secret(name):
    return (Path(os.environ["CREDENTIALS_DIRECTORY"]) / name).read_text().strip()


def gh(*args):
    # A dedicated locked account gets only the read-only GitHub credential.
    with tempfile.TemporaryDirectory() as home:
        shutil.chown(home, user="kg-fetch", group="kg-fetch")
        return subprocess.run(["/usr/bin/gh", *args], cwd="/", user="kg-fetch", group="kg-fetch",
                              extra_groups=[], timeout=60, check=True, capture_output=True,
                              env={"HOME": home, "GH_PROMPT_DISABLED": "1",
                                   "GH_TOKEN": secret("github")}).stdout


def api(path):
    return json.loads(gh("api", f"repos/{REPO}/{path}"))


def head():
    sha = api("commits/main")["sha"]
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Invalid head")
    return sha


def download(sha, previous=None):
    if sha != head():
        raise ValueError("Stale build")
    if previous and api(f"compare/{previous}...{sha}?per_page=1")["status"] != "ahead":
        raise ValueError("Non-forward deployment")
    runs = api(f"actions/workflows/{WORKFLOW}/runs?branch=main&event=push&head_sha={sha}&per_page=1")
    run, = runs["workflow_runs"]
    if (run["head_repository"]["full_name"] != REPO or run["head_sha"] != sha or
            run["head_branch"] != "main" or run["event"] != "push" or
            run["status"] != "completed" or run["conclusion"] != "success"):
        raise ValueError("No successful main push")
    entries = api(f"actions/runs/{int(run['id'])}/artifacts")["artifacts"]
    item, = [a for a in entries if a["name"] == "kg-demo-" + sha and not a["expired"]]
    if item["size_in_bytes"] > 2 * bundle.LIMIT:
        raise ValueError("Oversize")
    raw = gh("api", f"repos/{REPO}/actions/artifacts/{int(item['id'])}/zip")
    if len(raw) != item["size_in_bytes"] or "sha256:" + bundle.digest(raw) != item["digest"]:
        raise ValueError("Artifact checksum mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entry, = archive.infolist()
        if entry.filename != "demo.tar" or entry.file_size > bundle.LIMIT:
            raise ValueError("Unexpected artifact")
        data = archive.read(entry)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "demo.tar"
        path.write_bytes(data)
        path.chmod(0o444)
        Path(folder).chmod(0o711)
        gh("attestation", "verify", str(path), "--repo", REPO, "--deny-self-hosted-runners",
           "--signer-workflow", f"{REPO}/.github/workflows/{WORKFLOW}",
           "--source-ref", "refs/heads/main", "--source-digest", sha)
    return data


def check_backup(c, name):
    if not re.fullmatch(r"demo-[a-zA-Z0-9_-]+", name):
        raise ValueError("Unexpected backup")
    folder = Path(c["backup_dir"]) / name
    if folder.resolve() != folder:
        raise ValueError("Unexpected backup location")
    ops.verify(folder)
    print("Backup checksums verified", name)


def check_consumers(c, unit, target, *, proc=Path("/proc"), private=ops.HERE.parent):
    """A common code-only root. Keep the old Web tree inaccessible to MCP."""
    root = Path(c["root"])
    for consumer in (c["web_unit"], unit):
        pid = ops.running_pid(consumer)
        blocked = ops.unit_property(consumer, "InaccessiblePaths").split()
        if (ops.unit_property(consumer, "WorkingDirectory") != str(root / "current/scripts")
                or ops.unit_property(consumer, "User") in ("", "0", "root")
                or str(root) not in ops.unit_property(consumer, "ReadOnlyPaths").split()
                or any(root.is_relative_to(p.lstrip("-")) for p in blocked)
                or (consumer == unit and str(private) not in blocked)
                or (proc / pid / "cwd").resolve(strict=True) != target / "scripts"):
            raise RuntimeError("Wrong consumer, isolation or version")
    if (root.resolve() != root or root.is_relative_to(private)
            or any(p.resolve().is_relative_to(root) for p in
                   (private, Path(c["backup_dir"]), Path(c["credentials_dir"])))):
        raise RuntimeError("Expected a separate code root")
    flags = Path(c["credentials_dir"]) / "revisions.env"
    files = ops.unit_property(c["web_unit"], "EnvironmentFiles").split()
    if (str(flags) not in files or flags.resolve() != flags or not flags.is_file()
            or flags.read_text().strip() != "KG_MCP_REVISIONS=demo"
            or any(Path(p.lstrip("-")).is_relative_to(root) for p in files)):
        raise RuntimeError("Expected stable Web revision settings")


def audit(c, unit, live_mcp, case, sha, access='write'):
    current = Path(c["root"]) / "current"
    target = ops.release(c, sha)
    if not current.is_symlink() or current.resolve() != target:
        raise RuntimeError("Unexpected current")
    doc = bundle.verify(target, sha)
    ops.check_layout(c)
    ops.healthy(c)
    check_consumers(c, unit, target)
    stable = {u: ops.running_pid(u) for u in
              (c["live_unit"], live_mcp, c["router_unit"], c["demo_index_unit"])}
    stable.update(ops.shared_pids(c))
    graph = ops.fingerprint(c)
    state = demo_check.snapshot(c)
    demo_check.probe(state, case, lambda *args: demo_check.post(c, secret("mcp"), *args), access)
    print(f"Verified DEMO {sha} v{doc['version']} graph={graph}")
    return stable, graph, state


def run(c, unit, live_mcp, case, mode, access='write'):
    if ops.pending(c).exists():
        raise RuntimeError("Pending deployment")
    releases = Path(c["root"]) / "releases"
    old = (releases.parent / "current").resolve(strict=True).name
    base = bundle.verify(releases / old, old)
    if mode == "check":
        audit(c, unit, live_mcp, case, old, access)
        return
    sha = head()
    if mode == "apply" and sha == old:
        print("Already current", sha)
        return
    target = releases / sha
    if sha != old and target.exists():
        raise RuntimeError("Previously staged release requires review")
    data = download(sha, previous=old if old != sha else None)
    with tempfile.TemporaryDirectory(dir=releases if mode == "apply" else None) as tmp:
        staged = Path(tmp) / "candidate"
        bundle.install(data, sha, staged, base)
        before = audit(c, unit, live_mcp, case, old, access)
        if head() != sha:
            raise RuntimeError("Head changed")
        if mode == "plan":
            if old == sha and bundle.verify(staged, sha) != base:
                raise RuntimeError("Baseline mismatch")
            print("Plan verified", sha)
            return
        staged.rename(target)
    ops.deploy(c, sha, code_unit=unit)
    try:
        if audit(c, unit, live_mcp, case, sha, access) != before or head() != sha:
            raise RuntimeError("Deployment drift")
        ops.accept(c)
    except Exception:
        ops.rollback(c)
        raise
    print("Accepted DEMO", sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("unit")
    parser.add_argument("live_mcp")
    parser.add_argument("mode", choices=("plan", "check", "apply"))
    parser.add_argument("--case")
    parser.add_argument("--access", choices=("read", "drafts", "write"), default="write")
    parser.add_argument("--backup", help="also verify a named backup under backup_dir")
    args = parser.parse_args()
    try:
        c = json.loads(args.config.read_text())
        ops.validate(c)
        for unit in (args.unit, args.live_mcp):
            ops.check_code_unit(c, unit)
        if args.unit == args.live_mcp or c["rollback_seconds"] < 900:
            raise ValueError("Unsafe settings")
        with (Path(c["backup_dir"]) / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.backup:
                check_backup(c, args.backup)
            run(c, args.unit, args.live_mcp, args.case, args.mode, args.access)
        return 0
    except Exception as exc:
        print(f"DEMO {args.mode} failed ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
