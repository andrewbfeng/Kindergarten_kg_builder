"""Client-side planning runs before any gateway request, without credentials."""
import asyncio
import json
import subprocess
import sys

import pytest
from conftest import ROOT
from test_reviews import PATH, decision, issue, login, mcp, school

sys.path.insert(0, str(ROOT / "sdk"))
from kg_agent import submission as sub


def activity(key, content):
    return {"id": key, "label": "Activity", "props": {"name": "观察", "content": content}}


LINK = {"id": "l", "from": "c", "to": "a", "type": "HAS_ACTIVITY", "props": {"sequence": "1"}}
CASE = {"id": "c", "label": "Case", "props": {"name": "观察雨", "purpose": "下雨了"}}


def test_complete_request_byte_boundary_and_escaped_multibyte_data():
    def wire(tool, args):
        request = {"jsonrpc": "2.0", "method": "tools/call", "id": "some request",
                   "params": {"name": tool, "arguments": args}, "_meta": "客户端" * 30}
        return json.dumps(request, ensure_ascii=False).encode()

    def sized(padding):
        return sub.plan("trip", [activity("a", '雨🌧"\n\\' + "a" * padding)], [],
                        budget=16384, encode=wire)[0]

    start = sized(0)
    assert start.wire_bytes == len(wire("validate_draft", start.arguments))
    assert start.wire_bytes > len(wire("save_draft", start.arguments))
    padding = 16384 - start.wire_bytes
    assert sized(padding).wire_bytes == 16384
    with pytest.raises(ValueError, match="a.*超限") as error:
        sized(padding + 1)
    assert "雨" not in str(error.value)
    # A compact transport may fit where the application's spaced JSON does not.
    with pytest.raises(ValueError, match="a.*超限"):
        sub.plan("big", [activity("a", "字" * 5500)], [], encode=lambda *_: b"tiny")
    with pytest.raises(ValueError):
        sub.plan("bad", [CASE], [], budget=16385)


def test_text_encoder_cannot_undercount_utf8_and_input_edits_do_not_change_a_plan():
    def encode(tool, args):
        return json.dumps({"tool": tool, "args": args}, ensure_ascii=False)

    node = activity("a", "观察" * 400)
    with pytest.raises(ValueError, match="超限"):
        sub.plan("trip", [node], [], budget=1500, encode=encode)
    original = sub.plan("trip", [node], [LINK])
    node["props"]["content"] = "changed"
    assert original[0].arguments["nodes"][0]["props"]["content"] == "观察" * 400


def test_repeatable_batches_preserve_input_and_only_wait_for_cross_batch_refs():
    nodes = [CASE, activity("a", "细节" * 400), activity("b", "细节" * 1660)]
    edges = [LINK, dict(LINK, id="l2", to="b")]
    before = json.dumps([nodes, edges])
    batches = sub.plan("case-1", nodes, edges)
    assert batches == sub.plan("case-1", nodes, edges)
    assert len(batches) == 3
    first, second, links = batches
    assert first.arguments["edges"] == [LINK] and not first.wait_for
    assert second.arguments["nodes"] == nodes[2:]
    assert links.arguments["nodes"] == [] and links.arguments["edges"] == edges[1:]
    assert set(links.wait_for) == {first.arguments["draft_id"], second.arguments["draft_id"]}
    assert all(b.wire_bytes <= 12288 and b.arguments["revision"] == 0 for b in batches)
    assert before == json.dumps([nodes, edges])
    assert len({b.arguments["draft_id"] for b in batches}) == 3
    for ns, es in [([], []), ([CASE, CASE], []), ([], [LINK, LINK]),
                   ([], [LINK, dict(LINK, id="other")])]:
        with pytest.raises(ValueError):
            sub.plan("invalid", ns, es)
    assert not sub.plan("extra", [], [LINK])[0].wait_for

def test_recover_reads_all_pages_without_replaying_unknown_writes():
    batches = sub.plan("field", [CASE, activity("a", "观察" * 115)], [LINK], budget=970)
    manifest = sub.checkpoint(batches, scope="live", profile="local-1")
    assert "下雨了" not in json.dumps(manifest, ensure_ascii=False)
    first, second, links = manifest["batches"]
    saved = [dict(row, id=i, status="pending", revision=1, revision_targets=[])
             for i, row in enumerate([first, second], 1)]
    calls = []
    info = {"scope": "live", "summary_only": True, "tools": ["list_drafts", "save_draft", "validate_draft"]}

    async def call(name, args):
        calls.append(name)
        if name == "check_connection":
            return info
        assert name == "list_drafts" and args["summary_only"] is True
        rows = [r for r in saved if r["status"] == args["status"] and r["id"] > args["after"]]
        return {"drafts": rows[:1], "next_after": rows[0]["id"] if len(rows) > 1 else None}

    def states():
        return asyncio.run(sub.recover(manifest, "local-1", call))

    a, b, c = [m["draft_id"] for m in manifest["batches"]]
    assert states() == {a: "pending", b: "pending", c: "waiting"}
    assert calls.count("list_drafts") == 4
    for row in saved:
        row["status"] = "approved"
    assert states() == {a: "approved", b: "approved", c: "unconfirmed"}
    saved[1]["revision"] = 2
    assert states()[b] == "conflict"
    saved[1].update(revision=1, status="rejected")
    assert states()[b] == "rejected"
    saved[0]["nodes"] = []
    assert states()[a] == "conflict"
    saved[1]["draft_id"] = "other"
    assert states()[b] == "conflict"
    saved.clear()
    assert states()[a] == "unconfirmed"
    calls.clear()
    with pytest.raises(ValueError, match="账号"):
        asyncio.run(sub.recover(manifest, "local-2", call))
    assert not calls
    for change in (dict(scope="demo"), dict(summary_only=False), dict(tools=[])):
        base = info.copy()
        info.update(change)
        with pytest.raises(ValueError):
            states()
        info.update(base)
    assert "list_drafts" not in calls


def test_recovery_interruption_and_diagnostic_actions_never_expose_raw_errors():
    manifest = sub.checkpoint(sub.plan("rain", [CASE], []), scope="live", profile="one")
    attempts = []

    async def fail(name, args):
        attempts.append(name)
        if name == "check_connection":
            return {"scope": "live", "summary_only": True, "tools": ["list_drafts"]}
        raise TimeoutError("sensitive")

    with pytest.raises(ValueError, match="未确认") as error:
        asyncio.run(sub.recover(manifest, "one", fail))
    assert attempts == ["check_connection", "list_drafts"] and "sensitive" not in str(error.value)
    for code, hint in [("duplicate_case", "主节点"), (401, "授权"), (403, "权限"), (413, "缩"), (429, "稍后"), (503, "稍后"),
                       ("conflict", "版本"), ("invalid", "预检"), ("timeout", "未确认"), ("missing", "挂载")]:
        assert hint in sub.guidance(code)
    assert "sensitive" not in sub.guidance("sensitive")


@pytest.mark.parametrize("status", [401, 413, 429, 503])
def test_recovery_http_error_without_retries(status):
    import httpx
    manifest = sub.checkpoint(sub.plan("rain", [CASE], []), scope="live", profile="one")
    calls = []

    async def fail(name, args):
        calls.append(name)
        request = httpx.Request("POST", "https://example.invalid/private")
        httpx.Response(status, request=request).raise_for_status()

    with pytest.raises(ValueError) as err:
        asyncio.run(sub.recover(manifest, "one", fail))
    assert calls == ["check_connection"]
    assert str(err.value) == sub.guidance(status) and "private" not in str(err.value)


def test_recovery_refuses_incomplete_summary():
    manifest = sub.checkpoint(sub.plan("rain", [CASE], []), scope="live", profile="one")

    async def call(name, args):
        if name == "check_connection":
            return dict(scope="live", summary_only=True, tools=["list_drafts"])
        return {"drafts": [{"draft_id": "rain-0001", "status": "approved"}], "next_after": None}

    with pytest.raises(ValueError, match="未确认"):
        asyncio.run(sub.recover(manifest, "one", call))

def test_local_stdin_plan_is_structural_and_does_not_echo_content():
    data = dict(prefix="rain", nodes=[CASE], edges=[], scope="demo", profile="local")
    def cli():
        return subprocess.run([sys.executable, ROOT/"sdk/kg_agent/submission.py"],
                              input=json.dumps(data), capture_output=True, text=True)
    result = cli()
    assert result.returncode == 0
    assert json.loads(result.stdout)["batches"][0]["nodes"] == [{"id": "c", "label": "Case"}]
    assert "下雨了" not in result.stdout + result.stderr
    data["nodes"] = [activity("a", "密" * 6000)]
    result = cli()
    assert result.returncode and "a 单项超限" in result.stderr and "密" not in result.stderr
    assert "缩" in sub.guidance("oversize")


def test_large_graph_survives_lost_response_and_manual_approval(school):
    teacher, reviewer = login(school, "T01"), login(school, "T03")
    token = issue(teacher)
    targets = [activity(f"ac-{i}", "记录观察结果。" * 120) for i in range(5)]
    targets += [{"id": f"rs-{i}", "label": "Resource",
                 "props": {"name": f"材料{i}", "is_community": False, "description": "材料" * 120}}
                for i in range(17)]
    nodes = [CASE, *targets, dict(CASE, id="another-case", props=dict(CASE["props"], name="观察云"))]
    edges = [dict(LINK, id=f"edge-{i}", to=n["id"], type="HAS_ACTIVITY" if i < 5 else "USES_RESOURCE",
                  props={"sequence": str(i+1)} if i < 5 else {}) for i,n in enumerate(targets)]
    assert len(json.dumps(nodes, ensure_ascii=False).encode()) > 16384
    batches = sub.plan("forest", nodes, edges)
    manifest = sub.checkpoint(batches, scope="live", profile="original")
    assert any(batch.wait_for for batch in batches)

    def recover():
        async def content(name, args):
            assert name in ("check_connection", "list_drafts")
            result = await asyncio.to_thread(mcp, token, name, **args)
            return result["structuredContent"]
        return asyncio.run(sub.recover(manifest, "original", content))

    # Simulate losing the first save response. A new session only has the local plan.
    first = batches[0].arguments
    assert mcp(token, "validate_draft", **first)["structuredContent"]["valid"]
    mcp(token, "save_draft", **first)
    states = recover()
    assert states[first["draft_id"]] == "pending"
    assert "waiting" in states.values()
    for batch in batches:
        args = batch.arguments
        for dep in batch.wait_for:
            assert states[dep] == "approved"
        if states[args["draft_id"]] != "pending":
            assert mcp(token, "validate_draft", **args)["structuredContent"]["valid"]
            assert not mcp(token, "save_draft", **args)["isError"]
        [row] = reviewer.get(PATH).json["drafts"]
        assert reviewer.post(PATH, json=decision(row)).status_code == 200
        states = recover()
        assert states[args["draft_id"]] == "approved"
    assert set(states.values()) == {"approved"}
    assert len(mcp(token, "list_drafts", status="approved")["structuredContent"]["drafts"]) == len(batches)
    graph = teacher.get("/api/graph").json["graph"]
    for key, items in [("nodes", nodes), ("edges", edges)]:
        for item in items:
            [actual] = [x for x in graph[key] if x["id"] == item["id"]]
            assert actual["props"] == item["props"]
