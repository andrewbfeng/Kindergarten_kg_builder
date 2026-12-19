import json
import secrets
import sys

import httpx
import pytest

from conftest import ROOT

sys.path.insert(0, str(ROOT/"sdk"))
URL = "https://school.invalid/api/v1/knowledge/"


def test_sdk_bounded_retries_redaction_and_pagination(monkeypatch):
    import kg_agent as sdk
    token = "kg_"+secrets.token_urlsafe(32)
    calls, waits = [], []
    monkeypatch.setattr(sdk.time, "sleep", waits.append)

    def handler(request):
        assert request.headers["Authorization"] == "Bearer "+token
        calls.append(json.loads(request.content))
        if len(calls) < 3:
            return httpx.Response(503, headers={"Retry-After":"1"}, text=token)
        return httpx.Response(200, json={"nodes":[{"id":"one"}], "mode":"keyword","fallback":"index_pending"})

    with sdk.Client(URL, token, transport=httpx.MockTransport(handler)) as api:
        assert api.search("test")["nodes"] == [{"id":"one"}]
        assert len(calls) == 3 and waits == [1,2]
    for status, code in ((302,6),(400,2),(403,3),(404,4),(429,5),(503,5)):
        with sdk.Client(URL, token, transport=httpx.MockTransport(
                lambda req: httpx.Response(status, text=token))) as api:
            with pytest.raises(sdk.APIError) as err:
                api.search("test")
            assert err.value.code == code and token not in str(err.value)
    with sdk.Client(URL, token, transport=httpx.MockTransport(
            lambda req: httpx.Response(200, headers={"X-Next-Offset":"0"}, json={"nodes":[]}))) as api:
        with pytest.raises(sdk.APIError):
            api.search("test")
    for url in ("http://invalid/api/v1/knowledge/", URL+"?token="+token, URL+"../"):
        with pytest.raises(sdk.APIError) as err:
            sdk.Client(url, token)
        assert token not in str(err.value)


def test_sdk_requests_match_openapi_and_do_not_follow_redirects():
    import jsonschema
    import kg_agent as sdk
    spec = json.loads((ROOT/"docs/openapi.json").read_text())
    used = set()

    def handler(request):
        assert request.method == "POST"
        schema = spec["paths"][request.url.path]["post"]["requestBody"]["content"]["application/json"]["schema"]
        jsonschema.validate(json.loads(request.content), schema)
        used.add(request.url.path)
        return httpx.Response(200, json={"nodes":[], "edges":[]})
    token = "kg_"+secrets.token_urlsafe(32)
    with sdk.Client(URL, token, transport=httpx.MockTransport(handler)) as client:
        client.search("午睡")
        client.context("午睡", age_group="中班", prefer_community_resources=True)
        client.node("cs-nap")
        client.related("cs-nap")
    assert used == set(spec["paths"])


def test_sdk_returns_safe_error_on_timeout_and_invalid_credentials(monkeypatch, capsys):
    import kg_agent as sdk
    from kg_agent.__main__ import main

    secret = "kg_"+secrets.token_urlsafe(32)
    def slow(request):
        raise httpx.ReadTimeout(secret)
    with sdk.Client(URL, secret, transport=httpx.MockTransport(slow)) as api:
        with pytest.raises(sdk.APIError) as err:
            api.context("test")
        assert err.value.code == 6 and secret not in str(err.value)
    monkeypatch.setattr(sys,"argv",["kg-agent","node","abc","--token",secret])
    with pytest.raises(SystemExit) as exit:
        main()
    assert exit.value.code == 2 and secret not in capsys.readouterr().err
