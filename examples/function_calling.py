"""A model only sees tool() and the result. The application owns the URL and bearer."""
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import jsonschema


def tool():
    spec = json.loads((Path(__file__).resolve().parents[1]/"docs/openapi.json").read_text())
    route = spec["paths"]["/api/v1/knowledge/search"]["post"]
    return {"type": "function", "function": {
        "name": route["operationId"], "description": "在已获授权的园本知识中检索，保留节点 ID",
        "parameters": route["requestBody"]["content"]["application/json"]["schema"]}}


async def dispatch(client, url, token, name, arguments):
    entry = tool()["function"]
    base = urlsplit(url)
    if (name != entry["name"] or base.scheme != "https" or not base.hostname or base.username
            or base.query or base.fragment or not base.path.endswith("/api/v1/knowledge/")):
        raise ValueError("Unsupported operation or endpoint")
    args = json.loads(arguments)
    if not jsonschema.Draft202012Validator(entry["parameters"]).is_valid(args):
        raise ValueError("Invalid tool input")
    reply = await client.post(url+"search", json=args, headers={"Authorization": "Bearer "+token},
                              timeout=16, follow_redirects=False)
    if reply.status_code != 200:
        raise ValueError(f"Knowledge service HTTP {reply.status_code}")
    return reply.json()


async def example():
    # Replace this synthetic function call with the model's function.name and arguments.
    async with httpx.AsyncClient(trust_env=False) as client:
        result = await dispatch(client, os.environ["KG_API_URL"], os.environ["KG_API_TOKEN"],
                                "search_knowledge", '{"query":"社区公园春游","label":"Case"}')
        print(json.dumps({"mode": result["mode"], "ids": [n["id"] for n in result["nodes"]]}))


if __name__ == "__main__":
    try:
        asyncio.run(example())
    except (KeyError, ValueError, httpx.HTTPError):
        raise SystemExit("请核对服务配置、证书和授权。") from None
