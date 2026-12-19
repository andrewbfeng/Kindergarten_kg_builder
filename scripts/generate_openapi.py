"""Generate the v1 contract from the same request models as the service."""
import json
from pathlib import Path
from agent_api import BASE, ROUTES


def contract():
    doc = {"openapi": "3.1.0", "info": {"title": "园本知识只读 API", "version": "1.0.0"},
           "security": [{"bearer": []}], "paths": {},
           "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}}}
    string = {"type": "string"}
    obj = {"type": "object"}
    rows = {"type": "array", "items": obj}
    mode = {"mode": {"enum": ["hybrid", "keyword"]}, "fallback": {"type": ["string", "null"]}}
    outputs = {
        "search": {"nodes": rows, **mode},
        "node": {"id": string, "label": string, "name": string, "props": obj},
        "related": {"edges": rows},
        "context": {**mode, "truncated": {"type": "boolean"},
                    **{k: rows for k in ("cases", "activities", "resources", "theories",
                                         "guidelines", "philosophies", "relations")}}}
    for path, (model, operation, collection) in ROUTES.items():
        result = {"type": "object", "properties": outputs[path], "required": list(outputs[path])}
        responses = {"200": {"description": "仅当前账号已获准的共享投影",
                             "content": {"application/json": {"schema": result}}}}
        if collection:
            responses["200"]["headers"] = {"X-Next-Offset": {
                "description": "同一 limit 结果集的下一页偏移量，末页省略", "schema": {"type": "integer"}}}
        for status, description in {"400": "参数错误", "401": "令牌无效或过期", "403": "权限或来源不符",
                                    "404": "无可见节点", "413": "超过 16 KiB", "415": "需要 JSON",
                                    "503": "并发受限、超时或暂不可用"}.items():
            responses[status] = {"description": description, "content": {"application/json": {"schema": {
                "type": "object", "required": ["error"], "properties": {"error": string}}}}}
        responses["503"]["headers"] = {"Retry-After": {"schema": {"type": "integer"}}}
        doc["paths"][BASE+path] = {"post": {
            "operationId": operation,
            "description": "knowledge:read。处理上限 12 秒，与 MCP 共用并发限制。列表以 limit 限定结果总数。",
            "requestBody": {"required": True, "content": {"application/json": {"schema": model.model_json_schema()}}},
            "responses": responses}}
    return doc


if __name__ == "__main__":
    output = Path(__file__).resolve().parents[1] / "docs/openapi.json"
    output.write_text(json.dumps(contract(), ensure_ascii=False, indent=2) + "\n")
