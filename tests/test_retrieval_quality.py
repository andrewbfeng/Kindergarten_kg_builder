"""Offline retrieval contract. All requests stay in process and use disposable DBs."""
import hashlib
import json
import os

import pytest

from conftest import kg
from test_agent_api import api


def test_score_ranking_empty_results_and_disclosure():
    from retrieval_quality import measure

    spec = {"kind": "search", "expect": ["target"]}
    nodes = [{"id": "distractor"}, {"id": "target"}]
    visible = {"distractor": {}, "target": {}}
    result = {"nodes": nodes, "mode": "hybrid", "fallback": None}
    scored = measure(spec, result, visible)
    assert scored["rank"] == 2 and scored["rr"] == .5 and scored["hit"]
    assert not scored["passed"] and not scored["leak"]
    assert measure(spec, dict(result, nodes=nodes[::-1]), visible)["passed"]
    empty = dict(spec, expect=[])
    assert measure(empty, dict(result, nodes=[]), visible)["passed"]
    assert not measure(empty, result, visible)["passed"]
    response = dict(result, nodes=[{"id": "target"}, {"id": "secret-id"}])
    denied = measure(spec, response, visible)
    assert denied["leak"] and not denied["passed"] and "secret-id" not in str(denied)
    assert measure(spec, dict(response, nodes=[{"id": "target", "name": "PRIVATE_MARKER"}]), visible)["leak"]


def test_score_citations_links_and_fallback():
    from retrieval_quality import measure

    doc = dict(id="a", label="Case", name="示例", fields={})
    visible = {"a": doc, "r": {}}
    spec = dict(kind="context", expect=["a"], resources=[], fallback="encoder_unavailable")
    version = hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    citation = dict(doc, source="/#kg=live&node=a", version=version)
    result = dict(cases=[citation], resources=[], relations=[], mode="keyword", fallback="encoder_unavailable")
    assert measure(spec, result, visible)["passed"]
    for bad in [dict(source="/#kg=demo&node=a"), dict(version="fake"), dict(fields={"extra":"unapproved"})]:
        scored = measure(spec, dict(result, cases=[dict(citation, **bad)]), visible)
        assert scored["citation_errors"] == 1 and not scored["passed"]
    assert not measure(spec, dict(result, mode="hybrid", fallback=None), visible)["passed"]
    edge = {"src":"a","type":"USES_RESOURCE","dst":"r"}
    links = dict(kind="related", expect=["r"], links=[["a","USES_RESOURCE","r"]])
    assert measure(links, {"edges":[edge]}, visible)["passed"]
    assert not measure(links, {"edges":[dict(edge, type="OTHER")]}, visible)["passed"]
    assert measure(links, {"edges":[dict(edge, dst="hidden")]}, visible)["leak"]


def test_comparison_reports_drift_and_failures_without_raw_content():
    from retrieval_quality import compare, summarize

    spec = {"scenario":"title", "kind":"search", "expect":["target"]}
    a = dict(nodes=[{"id":"target"}], mode="hybrid", fallback=None)
    b = dict(a, nodes=[{"id":"PRIVATE_MARKER"}])
    row = compare(spec, {"mcp":a, "api":b}, {"mcp":5, "api":10}, {"target":{}})
    assert not row["equal"] and not row["passed"]
    report = summarize([row], "fixture-v1", "stub")
    assert report["failures"] == report["differences"] == 1
    assert report["api"]["leaks"] == 1 and report["mcp"]["leaks"] == 0
    assert report["api"]["hit_at_3"] == 0 and report["mcp"]["mrr"] == 1
    assert report["api"]["p95_ms"] == 10
    assert "PRIVATE_MARKER" not in str(report) and "target" not in str(report)


@pytest.mark.parametrize("real", [False, True] if os.getenv("KG_EVAL_MODEL_DIR") else [False])
def test_offline_baseline(request, monkeypatch, real, capsys):
    from retrieval_baseline import run

    report = run(request.getfixturevalue("api"), monkeypatch, os.getenv("KG_EVAL_MODEL_DIR") if real else None)
    with capsys.disabled():
        print("\nKG_QUALITY " + json.dumps(report, sort_keys=True), flush=True)
    assert {r["scenario"] for r in report["rows"]} >= {
        "title", "synonym", "citation", "age", "related", "empty", "private",
        "untrusted", "withdrawn", "pending", "offline", "ranking", "empty_hybrid",
    }
    assert report["api"]["leaks"] == report["mcp"]["leaks"] == 0
    assert report["differences"] == 0
    for channel in ("mcp", "api"):
        assert report[channel]["hit_at_3"] == report[channel]["mrr"] == 1
        assert report[channel]["citation_errors"] == 0 and report[channel]["fallbacks"] == 4
    assert not [r["scenario"] for r in report["rows"] if not r["passed"]]


def test_real_model_requires_a_local_copy_and_never_reports_its_path(tmp_path, monkeypatch):
    from retrieval_baseline import local_encoder

    def load():
        assert os.environ["HF_HUB_OFFLINE"] == os.environ["TRANSFORMERS_OFFLINE"] == "1"
        assert kg.EMBED_MODEL == str(tmp_path)
        return "local model"

    monkeypatch.setattr(kg, "load_model", load)
    with pytest.raises(ValueError):
        local_encoder("remote/missing", monkeypatch)
    (tmp_path / "config.json").write_text("{}")
    model, identifier = local_encoder(str(tmp_path), monkeypatch)
    assert model == "local model" and identifier.startswith("local-") and str(tmp_path) not in identifier


def test_non_structured_disclosure_fails_even_with_identical_structured_content():
    from retrieval_quality import compare

    spec = dict(scenario="title", kind="search", expect=["ok"])
    data = dict(nodes=[{"id":"ok"}], mode="hybrid", fallback=None)
    row = compare(spec, {"mcp":data,"api":data}, {"mcp":1,"api":1}, {"ok":{}}, exposed={"mcp"})
    assert row["equal"] and not row["passed"]
    assert row["mcp"]["leak"] and not row["api"]["leak"]
