"""Bridge local stdio clients to the school's HTTPS MCP service."""
import asyncio
import os
from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server


async def serve(remote):
    bridge = Server("Kindergarten KG")

    @bridge.list_tools()
    async def tools():
        return (await remote.list_tools()).tools

    @bridge.call_tool()
    async def call(name, arguments):
        return await remote.call_tool(name, arguments)

    async with stdio_server() as (stdin, stdout):
        await bridge.run(stdin, stdout, bridge.create_initialization_options())


@asynccontextmanager
async def connect():
    """Open one authenticated session for a local bridge or a custom agent."""
    url = os.getenv("KG_MCP_URL", "")
    endpoint = httpx.URL(url)
    if endpoint.scheme != "https" or not endpoint.host or endpoint.userinfo or endpoint.query or endpoint.fragment:
        raise ValueError("KG_MCP_URL must be an HTTPS endpoint without credentials, query or fragment")
    token = os.getenv("KG_MCP_TOKEN")
    if not token:
        raise ValueError("KG_MCP_TOKEN is required")
    headers = {"Authorization": "Bearer " + token}
    async with httpx.AsyncClient(headers=headers, timeout=15) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as remote:
                await remote.initialize()
                yield remote


async def main():
    async with connect() as remote:
        await serve(remote)


if __name__ == "__main__":
    asyncio.run(main())
