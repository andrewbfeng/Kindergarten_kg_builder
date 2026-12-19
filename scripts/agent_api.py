"""Read-only v1 routes on the authenticated MCP application and its query service."""
import asyncio
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse

from knowledge import Limit, Text


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Page(Input):
    limit: Limit = 10
    page_size: Limit = 20
    offset: Annotated[int, Field(ge=0, le=19)] = 0


class Search(Page):
    query: Text
    label: Text | None = None


class Related(Page):
    node_id: Text
    relation: Text | None = None


class Node(Input):
    node_id: Text


class Context(Input):
    topic: Text
    age_group: Text | None = None
    prefer_community_resources: bool = False
    limit: Annotated[int, Field(ge=1, le=5)] = 3


ROUTES = {"search": (Search, "search_knowledge", "nodes"),
          "related": (Related, "related_nodes", "edges"),
          "node": (Node, "get_node", None),
          "context": (Context, "get_teaching_context", None)}
BASE = "/api/v1/knowledge/"


def register(app, service, audit):
    async def query(request):
        route = request.url.path.rsplit("/", 1)[-1]
        schema, operation, collection = ROUTES[route]
        identity = request.scope["state"]
        headers = {"Cache-Control": "no-store"}

        def reply(status, value):
            audit(identity, "api."+operation, status)
            return JSONResponse(value, status_code=status, headers=headers)

        if "origin" in request.headers or "cookie" in request.headers:
            return reply(403, {"error": "forbidden"})
        if request.headers.get("content-type", "").split(";")[0].lower() != "application/json":
            return reply(415, {"error": "json_required"})
        try:
            async with asyncio.timeout(12):
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 16384:
                        return reply(413, {"error": "too_large"})
                    body.extend(chunk)
                params = schema.model_validate_json(body).model_dump()
                if collection:
                    size, offset = params.pop("page_size"), params.pop("offset")
                result = await getattr(service, operation)(**params)
                if collection:
                    items = result[collection]
                    if offset + size < len(items):
                        headers["X-Next-Offset"] = str(offset + size)
                    result[collection] = items[offset:offset+size]
                return reply(200, result)
        except ValidationError:
            return reply(400, {"error": "invalid_request"})
        except ValueError:
            if route == "node":
                return reply(404, {"error": "not_found"})
            return reply(400, {"error": "invalid_request"})
        except PermissionError:
            return reply(403, {"error": "forbidden"})
        except (RuntimeError, TimeoutError):
            headers["Retry-After"] = "1"
            return reply(503, {"error": "unavailable"})

    for route in ROUTES:
        app.add_route(BASE + route, query, methods=["POST"])
