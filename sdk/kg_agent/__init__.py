"""Read-only client for the v1 knowledge API."""
import os
import re
import ssl
import time
from urllib.parse import urlsplit

import httpx


class APIError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__({2: "请检查参数和 HTTPS 服务配置", 3: "未获授权，请检查令牌、有效期和权限",
                          4: "未找到入口或可见记录", 5: "服务繁忙，请稍后重试",
                          6: "连接、证书或服务响应异常"}[code])


class Client:
    def __init__(self, url=None, token=None, *, timeout=18, transport=None):
        url = url or os.getenv("KG_API_URL", "")
        token = token or os.getenv("KG_API_TOKEN", "")
        try:
            dest = urlsplit(url)
            if (dest.scheme != "https" or not dest.hostname or dest.username is not None
                    or dest.query or dest.fragment or not dest.path.endswith("/api/v1/knowledge/")
                    or not re.fullmatch(r"kg_[A-Za-z0-9_-]{43}", token) or not 0 < timeout <= 120):
                raise APIError(2)
            self._client = httpx.Client(base_url=url, timeout=timeout, follow_redirects=False,
                                        trust_env=False, verify=ssl.create_default_context(),
                                        headers={"Authorization": "Bearer "+token}, transport=transport)
        except (ValueError, OSError, httpx.InvalidURL):
            raise APIError(2) from None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._client.close()

    def _post(self, operation, params):
        # All four POST operations are read-only. Never retry unknown operations.
        if operation not in ("search", "related", "node", "context"):
            raise APIError(2)
        for attempt in range(3):
            try:
                reply = self._client.post(operation, json=params)
            except (httpx.HTTPError, OSError):
                raise APIError(6) from None
            status = reply.status_code
            if status == 200:
                try:
                    value = reply.json()
                except ValueError:
                    raise APIError(6) from None
                if not isinstance(value, dict):
                    raise APIError(6)
                return value, reply.headers.get("X-Next-Offset")
            if status == 503 and attempt < 2:
                delay = reply.headers.get("Retry-After", "")
                if delay and (not re.fullmatch("[0-9]{1,2}", delay) or int(delay) > 10):
                    raise APIError(5)
                time.sleep(max(2**attempt, int(delay or 0)))
                continue
            raise APIError({400:2, 401:3, 403:3, 404:4, 413:2, 415:2, 429:5, 503:5}.get(status, 6))

    def _pages(self, operation, field, params):
        merged = None
        offset = 0
        while True:
            page, following = self._post(operation, dict(params, offset=offset))
            if not isinstance(page.get(field), list):
                raise APIError(6)
            if merged is None:
                merged = page
            else:
                if page.get("mode") != merged.get("mode") or page.get("fallback") != merged.get("fallback"):
                    raise APIError(6)
                merged[field].extend(page[field])
            offset += len(page[field])
            if offset > params["limit"]:
                raise APIError(6)
            if following is None:
                return merged
            if not page[field] or following != str(offset) or offset >= params["limit"]:
                raise APIError(6)

    def search(self, query, *, label=None, limit=10, page_size=20):
        return self._pages("search", "nodes", dict(query=query, label=label, limit=limit, page_size=page_size))

    def related(self, node_id, *, relation=None, limit=10, page_size=20):
        return self._pages("related", "edges", dict(node_id=node_id, relation=relation,
                                                   limit=limit, page_size=page_size))

    def node(self, node_id):
        return self._post("node", {"node_id": node_id})[0]

    def context(self, topic, *, age_group=None, prefer_community_resources=False, limit=3):
        return self._post("context", dict(topic=topic, age_group=age_group,
                                         prefer_community_resources=prefer_community_resources, limit=limit))[0]
