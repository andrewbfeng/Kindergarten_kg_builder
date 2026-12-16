"""builder/index.html must embed the current ontology and sample data.

If this fails, run:  python scripts/sync_builder.py
"""
import json
import re

from conftest import ROOT, SAMPLE_PATH

HTML = (ROOT / "builder" / "index.html").read_text(encoding="utf-8")


def embedded(marker):
    m = re.search(rf"/\*{marker}_START\*/(.*?)/\*{marker}_END\*/", HTML, re.S)
    assert m, f"marker {marker} missing in builder/index.html"
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_builder_has_current_ontology():
    expected = json.loads((ROOT / "ontology" / "ontology.json").read_text(encoding="utf-8"))
    assert embedded("ONTOLOGY") == expected, "run: python scripts/sync_builder.py"


def test_builder_has_current_sample():
    expected = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    assert embedded("SAMPLE") == expected, "run: python scripts/sync_builder.py"
