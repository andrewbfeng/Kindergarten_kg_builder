"""Offline planning for new MCP drafts. No credentials, network or write operations."""
from copy import deepcopy
from dataclasses import dataclass, field
import json
import re

LIMIT = 16384


def _wire(tool, args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args}}
    return json.dumps(body, ensure_ascii=False).encode()


def _size(body):
    if isinstance(body, str):
        return len(body.encode())
    if isinstance(body, bytes):
        return len(body)
    raise TypeError("编码器需要返回请求体的 UTF-8 字节或文本")


@dataclass
class Batch:
    arguments: dict = field(repr=False)
    wire_bytes: int
    wait_for: list[str]


def plan(prefix, nodes, edges, *, budget=12288, encode=_wire):
    """Use a unique stable prefix. Pass the host's pure JSON-RPC encoder for exact sizing."""
    if (not re.fullmatch(r"[\w.-]{1,100}", prefix) or not 0 < budget <= LIMIT
            or not isinstance(nodes, list) or not isinstance(edges, list) or not (nodes or edges)):
        raise ValueError("请核对稿号前缀、请求大小预算和稿件内容")
    nodes, edges = deepcopy(nodes), deepcopy(edges)
    for rows, keys in ((nodes, ("id", "label")), (edges, ("id", "type", "from", "to"))):
        if not all(isinstance(row, dict) and all(isinstance(row.get(k), str)
                   and re.fullmatch(r"[\w.-]{1,128}", row[k]) for k in keys) for row in rows):
            raise ValueError("请核对 ID、类型及关系端点")
        if len({row["id"] for row in rows}) != len(rows):
            raise ValueError("批次间存在重复 ID")
    if len({(e["from"], e["type"], e["to"]) for e in edges}) != len(edges):
        raise ValueError("批次间存在重复关系")

    batches = []
    owners = {}

    def add(batch, key, item):
        args = batch.arguments
        trial = {**args, key: args[key] + [item]}
        graph = {k: trial[k] for k in ("nodes", "edges")}
        size = max(_size(encode(tool, trial)) for tool in ("validate_draft", "save_draft"))
        if size > budget or len(json.dumps(graph, ensure_ascii=False).encode()) > LIMIT:
            return False
        batch.arguments = trial
        batch.wire_bytes = size
        return True

    def append(key, item):
        # Append only to a batch of the same kind. Cross-batch links must wait.
        if batches and (key == "nodes" or not batches[-1].arguments["nodes"]):
            if add(batches[-1], key, item):
                return batches[-1]
        args = dict(draft_id=f"{prefix}-{len(batches)+1:04d}", revision=0, nodes=[], edges=[])
        batch = Batch(args, 0, [])
        if not add(batch, key, item):
            raise ValueError(f"{item['id']} 单项超限，请核对预算或由老师决定如何调整原稿")
        batches.append(batch)
        return batch

    for node in nodes:
        owners[node["id"]] = append("nodes", node)
    for edge in edges:
        deps = [owners[edge[k]] for k in ("from", "to") if edge[k] in owners]
        if deps and deps[0] is deps[-1] and add(deps[0], "edges", edge):
            continue
        links = append("edges", edge)
        for dep in deps:
            key = dep.arguments["draft_id"]
            if key not in links.wait_for:
                links.wait_for.append(key)
    return batches


def checkpoint(batches, *, scope, profile):
    """Keep this structural plan locally. profile is a trusted local alias, never a credential."""
    if scope not in ("demo", "live") or not isinstance(profile, str) or not profile.strip():
        raise ValueError("请指定原库和账号对应的本机配置别名")
    rows = []
    for batch in batches:
        args = batch.arguments
        rows.append(dict(draft_id=args["draft_id"], revision=1, wait_for=batch.wait_for.copy(),
                         wire_bytes=batch.wire_bytes,
                         nodes=[{"id": n["id"], "label": n["label"]} for n in args["nodes"]],
                         edges=[{k: e[k] for k in ("id", "type", "from", "to")} for e in args["edges"]]))
    return dict(scope=scope, profile=profile, batches=rows)


def guidance(code):
    """Translate a transport status or tool error category, never raw exception text."""
    if code == "oversize":
        code = 413
    return {
        "missing": "当前对话未挂载工具，请检查助手设置",
        401: "请检查原地址和安全存储的授权，勿发送令牌",
        403: "缺少权限，请核对原账号及工具授权",
        413: "确认未保存后只缩小失败批次，单项超限请老师处理",
        429: "限流，请稍后核对稿件状态",
        503: "服务繁忙，请稍后核对稿件状态",
        "invalid": "请按预检中的批次、序号和字段修正，再次确认",
        "duplicate_case": "请核对当前库的案例主节点，补录不要新建案例",
        "conflict": "请核对稿号、版本和内容，不要自动覆盖",
    }.get(code, "结果未确认，请核对原账号和历史稿件") + "。勿自动重投。"


def _keys(row):
    return ({("node", n["id"]) for n in row["nodes"]}
            | {("edge", e["id"]) for e in row["edges"]}
            | {(e["type"], e["from"], e["to"]) for e in row["edges"]})


async def recover(manifest, profile, call):
    """Read-only. call(name, arguments) returns MCP structuredContent or raises on failure."""
    if not profile or profile != manifest["profile"]:
        raise ValueError("请切回原账号的本机配置")

    async def read(name, **args):
        try:
            result = await call(name, args)
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            raise ValueError(guidance(status)) from None
        if not isinstance(result, dict):
            raise ValueError(guidance(None))
        return result

    info = await read("check_connection")
    if manifest["scope"] not in ("demo", "live") or info.get("scope") != manifest["scope"]:
        raise ValueError("知识库不匹配，请检查连接")
    if (info.get("summary_only") is not True or not isinstance(info.get("tools"), list)
            or "list_drafts" not in info["tools"]):
        raise ValueError(guidance(403))

    saved, owners = {}, {}
    for status in ("approved", "pending", "rejected"):
        after = 0
        while True:
            page = await read("list_drafts", status=status, after=after, summary_only=True)
            if "next_after" not in page or not isinstance(page.get("drafts"), list):
                raise ValueError(guidance(None))
            for row in page["drafts"]:
                try:
                    key = row["draft_id"]
                    items = _keys(row)
                    if not isinstance(key, str) or not {"status", "revision", "revision_targets"} <= row.keys():
                        raise ValueError(guidance(None))
                except (TypeError, KeyError):
                    raise ValueError(guidance(None)) from None
                if key in saved or row["status"] != status or "graph" in row:
                    raise ValueError(guidance("conflict"))
                saved[key] = row
                for item in items:
                    owners.setdefault(item, set()).add(key)
            cursor = page["next_after"]
            if cursor is None:
                break
            if not isinstance(cursor, int) or cursor <= after:
                raise ValueError(guidance(None))
            after = cursor

    states = {}
    for expected in manifest["batches"]:
        key = expected["draft_id"]
        row = saved.get(key)
        if any(owners.get(item, set()) - {key} for item in _keys(expected)):
            state = "conflict"
        elif row:
            matches = not row["revision_targets"] and all(
                row[k] == expected[k] for k in ("revision", "nodes", "edges"))
            state = row["status"] if matches else "conflict"
        elif any(states.get(dep) != "approved" for dep in expected["wait_for"]):
            state = "waiting"
        else:
            # Absence cannot distinguish a lost request from an in-flight write.
            state = "unconfirmed"
        states[key] = state
    return states


if __name__ == "__main__":
    # Read only from stdin. Never put teaching text in command arguments or output.
    import sys
    try:
        source = json.load(sys.stdin.buffer)
        batches = plan(source["prefix"], source["nodes"], source["edges"],
                       budget=source.get("budget", 12288))
        result = checkpoint(batches, scope=source["scope"], profile=source["profile"])
        sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
    except (KeyError, TypeError, AttributeError, UnicodeError, json.JSONDecodeError):
        sys.exit("请核对 UTF-8 格式及投稿计划参数")
    except ValueError as exc:
        sys.exit(str(exc))
