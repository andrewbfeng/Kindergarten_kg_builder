"""Read a teaching case and its resources over HTTPS. No database or LLM required."""
import argparse
import asyncio
import json

from kg_mcp_stdio import connect


async def lookup(query):
    async with connect() as client:
        async def call(name, **arguments):
            result = await client.call_tool(name, arguments)
            if result.isError or result.structuredContent is None:
                raise RuntimeError(f"{name} 未返回有效数据")
            return result.structuredContent

        hits = await call("search_nodes", query=query, label="Case", limit=1)
        if not hits["nodes"]:
            return {"case": None, "resources": []}

        node_id = hits["nodes"][0]["id"]
        case = await call("get_node", node_id=node_id)
        links = await call("related_nodes", node_id=node_id, relation="USES_RESOURCE", limit=20)
        return {"case": case, "resources": links["edges"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?", default="午睡")
    args = parser.parse_args()
    try:
        result = asyncio.run(lookup(args.query))
    except Exception:
        # Transport exceptions may include request data. Keep CLI diagnostics safe to share.
        raise SystemExit("查询失败。请检查 KG_MCP_URL、证书、KG_MCP_TOKEN 和查询参数。") from None
    print(json.dumps(result, ensure_ascii=False, indent=2))
