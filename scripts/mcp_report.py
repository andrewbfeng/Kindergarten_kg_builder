"""Render a local aggregate report from one MCP service's audit stream. No raw log output."""
import argparse
from collections import Counter
import re
import sys


OPS = {"authenticate", "reject", "tools/list", "get_ontology", "get_node", "search_nodes",
       "related_nodes", "search_knowledge", "get_teaching_context", "validate_draft",
       "check_connection", "list_drafts", "save_draft", "propose_revision", "unknown",
       "api.search_knowledge", "api.get_teaching_context", "api.related_nodes", "api.get_node"}
OUTCOMES = {"ok": "成功", "error": "工具错误", "denied": "拒绝", "invalid": "预检未通过",
            "capacity": "并发已满", "cooldown": "数据库冷却", "database": "数据库故障"}
AUDIT = re.compile(r"\btime=\d+ account=\S+ client=\S+ operation=(\S+) result=(\S+)\s*$")
REQUEST = re.compile(r'\] "(GET|POST) (\S+) HTTP/[0-9.]+" ([1-5]\d\d) ')


def section(title, counts):
    parts = [f"<section><h2>{title}</h2>"]
    if not counts:
        parts.append("<p>没有可用记录。请检查时间范围和日志设置。</p>")
    else:
        parts.append("<table><tr><th>操作</th><th>结果</th><th>次数</th></tr>")
        for (op, result), count in counts.most_common():
            parts.append(f"<tr><td>{op}</td><td>{OUTCOMES.get(result, result)}</td><td>{count}</td></tr>")
        parts.append("</table>")
    return "".join(parts) + "</section>"


def dashboard(audit, nginx, scope):
    live = scope == "live"
    entry = "/mcp-live" if live else "/mcp"
    api = "/api-live/v1/knowledge/" if live else "/api/v1/knowledge/"
    operations, http = Counter(), Counter()
    for line in audit:
        m = AUDIT.search(line)
        if m and m[1] in OPS and (m[2] in OUTCOMES or re.fullmatch("[1-5][0-9]{2}", m[2])):
            operations[m[1], m[2]] += 1
    for line in nginx:
        m = REQUEST.search(line)
        if m and (m[2] == entry or m[2].startswith(api)):
            http[m[1] + (" MCP" if m[2] == entry else " REST"), m[3]] += 1
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>知识库服务诊断</title><style>
body{max-width:760px;margin:auto;padding:24px;background:#f4f7fb;color:#19304a;font:16px/1.6 system-ui}
h1{font-size:26px}h2{font-size:19px}section{background:white;border-radius:12px;padding:16px;margin:16px 0}
table{width:100%;border-collapse:collapse}td,th{border-bottom:1px solid #dde5ee;text-align:left;padding:6px;
overflow-wrap:anywhere}td:last-child,th:last-child{text-align:right;font-variant-numeric:tabular-nums}
th{color:#346599}p{color:#476079}</style><body><h1>""" + ("正式库" if live else "DEMO") + """ · 服务诊断</h1>
<p>统计所选单一服务的输入日志。一次请求可产生多条事件，不能将事件数相加当作请求量。</p>""" + (
        section("工具、鉴权和应用拒绝", operations) + section("网关 HTTP 状态", http)
    ) + """<p>HTTP 成功仍可能有工具错误。网关未记录时无法推断请求量。
出现 503 请对照应用拒绝与代理限流记录，写请求超时先查稿件状态。</p></body></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True, choices=("live", "demo"))
    parser.add_argument("--nginx", type=argparse.FileType("r", errors="replace"))
    args = parser.parse_args()
    print(dashboard(sys.stdin, args.nginx or (), args.scope))
