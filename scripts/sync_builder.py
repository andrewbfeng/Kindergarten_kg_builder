#!/usr/bin/env python3
"""Embed ontology/ontology.json and data/sample_graph.json into builder/index.html.

Run after editing the ontology or the sample data:
    python scripts/sync_builder.py
The builder stays a single self-contained file that works offline (double-click to open).
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
html_path = ROOT / "builder" / "index.html"


def compact(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    # keep "</script>" from ever appearing inside the inline script
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


html = html_path.read_text(encoding="utf-8")
for marker, src in (("ONTOLOGY", ROOT / "ontology" / "ontology.json"),
                    ("SAMPLE", ROOT / "data" / "sample_graph.json")):
    pattern = re.compile(rf"/\*{marker}_START\*/.*?/\*{marker}_END\*/", re.S)
    if not pattern.search(html):
        raise SystemExit(f"marker {marker} not found in {html_path}")
    payload = compact(src)
    html = pattern.sub(lambda _m: f"/*{marker}_START*/{payload}/*{marker}_END*/", html)
html_path.write_text(html, encoding="utf-8")
print(f"updated {html_path.relative_to(ROOT)}")
