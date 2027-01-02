import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import kg  # noqa: E402

SAMPLE_PATH = ROOT / "data" / "sample_graph.json"


@pytest.fixture
def sample():
    """A fresh copy of the sample graph for each test."""
    return copy.deepcopy(json.loads(SAMPLE_PATH.read_text(encoding="utf-8")))


def share(conn, *ids):
    """Explicitly approve test data for the scope pinned in this disposable DB."""
    conn.execute("""
        UPDATE kg_ai_access SET audience='agent', scope=(SELECT scope FROM kg_ai_scope)
        WHERE id=ANY(%s)
    """, (list(ids),))


def share_sample(conn, scope="live"):
    conn.execute((ROOT / "db/ai_search.sql").read_text())
    conn.execute("TRUNCATE kg_ai_scope, kg_ai_vector, kg_ai_withheld")
    conn.execute("INSERT INTO kg_ai_scope(scope) VALUES (%s)", (scope,))
    share(conn, *(row[0] for row in conn.execute("SELECT id FROM kg_node")))


@pytest.fixture
def curriculum():
    nodes = [{"id": key, "label": "Philosophy", "subtype": sub,
              "props": {"name": name, "statement": "提供分工协商的机会"}}
             for key, sub, name in [
                 ("goal", "DevelopmentGoal", "分工协商"),
                 ("need", "DevelopmentNeed", "交往参与"),
                 ("exp", "KeyExperience", "比较方案"),
                 ("vision", "EducationVision", "乐于合作")]]
    nodes[0]["props"]["domain"] = ["社会", "语言"]
    edges = [dict(id=kind.lower(), type=kind, **{"from": src, "to": dst})
             for kind, src, dst in [("RESPONDS_TO", "goal", "need"),
                                    ("SUPPORTS_GOAL", "exp", "goal"),
                                    ("FULFILLS_VISION", "goal", "vision")]]
    return {"nodes": nodes, "edges": edges}
