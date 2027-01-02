"""Build a DEMO-only archive from committed blobs. Never package a working tree."""
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile

AUTO = ("builder/index.html", "web/login.html", "scripts/webapp.py", "scripts/kg_mcp.py",
        "scripts/agent_api.py", "scripts/knowledge.py", "scripts/reviews.py", "scripts/service_guard.py")
FIXED = ("db/schema.sql", "db/curriculum.sql", "ontology/ontology.json", "scripts/kg.py", "scripts/search_service.py",
         "scripts/model_settings.py", "scripts/graph_history.py")
FILES = AUTO + FIXED
NAMES = (*FILES, "manifest.json")
LIMIT = 8 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def build(sha, output):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=Path(__file__).resolve().parents[2])

    if not re.fullmatch("[a-f0-9]{40}", sha) or git("rev-parse", "HEAD").decode().strip() != sha:
        raise ValueError("Unexpected checkout")
    locked = []
    files = {}
    for entry in git("ls-tree", "-rz", sha).split(b"\0")[:-1]:
        header, raw = entry.split(b"\t", 1)
        name = raw.decode()
        if name not in AUTO and (name.startswith(("db/", "scripts/", "deploy/", ".github/",
                                                   "ontology/", "requirements")) or
                                 name in ("docker-compose.yml", "package.json", "package-lock.json")):
            locked.append(entry)
        if name in FILES:
            if not header.startswith(b"100"):
                raise ValueError("Expected a regular file")
            files[name] = git("cat-file", "blob", sha + ":" + name)
    version = re.search(rb"const APP_VERSION = '([0-9]+\.[0-9]+\.[0-9]+)'", files[AUTO[0]])
    doc = dict(sha=sha, version=version[1].decode(), policy=digest(b"\0".join(locked)),
               files={name: digest(files[name]) for name in FILES})
    files["manifest.json"] = json.dumps(doc, sort_keys=True).encode()
    with tarfile.open(output, "w", format=tarfile.USTAR_FORMAT) as archive:
        for name in NAMES:
            info = tarfile.TarInfo(name)
            info.size = len(files[name])
            archive.addfile(info, io.BytesIO(files[name]))
    if Path(output).stat().st_size > LIMIT:
        raise ValueError("Package too large")


def verify(folder, sha):
    allowed = set(NAMES) | {str(Path(n).parent) for n in FILES}
    if any(p.is_symlink() or str(p.relative_to(folder)) not in allowed for p in folder.rglob("*")):
        raise ValueError("Unexpected release contents")
    for name in NAMES:
        path = folder / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("Invalid file")
    doc = json.loads((folder / "manifest.json").read_bytes())
    if (doc["sha"] != sha or not re.fullmatch("[a-f0-9]{40}", sha)
            or doc["files"] != {n: digest((folder / n).read_bytes()) for n in FILES}):
        raise ValueError("Commit or file mismatch")
    return doc


def install(data, sha, folder, baseline=None):
    if len(data) > LIMIT:
        raise ValueError("Oversize")
    folder.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for name in NAMES:
            item = archive.next()
            if not item or item.name != name or item.type != tarfile.REGTYPE or not 0 <= item.size <= LIMIT:
                raise ValueError("Unexpected archive entry")
            path = folder / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(archive.extractfile(item).read())
        if archive.next():
            raise ValueError("Extra archive entry")
    doc = verify(folder, sha)
    if baseline and (doc["policy"] != baseline["policy"] or
                     any(doc["files"][n] != baseline["files"][n] for n in FIXED)):
        raise ValueError("Manual upgrade required")
    return doc


if __name__ == "__main__":
    build(*sys.argv[1:])
