"""Exercise the local encoder protocol without loading model weights or using host credentials."""
import json
import os
import secrets
import socket
import socketserver
import sys
import threading
from unittest.mock import patch

import pytest
from psycopg.conninfo import conninfo_to_dict

from conftest import ROOT, kg
from test_embed import StubModel
import search_service as search

sys.path.insert(0, str(ROOT / "deploy/demo"))


@pytest.fixture
def clean(monkeypatch, tmp_path):
    for key in ("KG_DSN", "KG_DEMO_DSN", "PGPASSWORD", "PGPASSFILE", "KG_SEARCH", "CREDENTIALS_DIRECTORY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(kg, "DSN", "unused")
    monkeypatch.setenv("KG_ENCODER_SOCKET", str(tmp_path / "model.sock"))
    monkeypatch.setenv("KG_DB_NAME", "school")
    monkeypatch.setenv("KG_DB_USER", "reader")
    monkeypatch.setenv("KG_DB_PORT", "15432")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    (tmp_path / "database").write_text(secrets.token_hex())


@pytest.mark.parametrize("scope,other", [("demo", "live"), ("live", "demo")])
def test_worker_connects_only_to_its_own_scope(scope, other, clean, monkeypatch, tmp_path):
    import isolated
    with patch.dict(os.environ):
        isolated.configure(scope)
        assert list(search.databases()) == [scope]
        db = conninfo_to_dict(search.databases()[scope])
        assert (db["host"], db["port"], db["dbname"], db["user"]) == ("127.0.0.1", "15432", "school", "reader")
        assert db["password"] == (tmp_path / "database").read_text()
        monkeypatch.setattr(search, "SOCKET", str(tmp_path / "q"))
        monkeypatch.setattr(search.psycopg, "connect", lambda *a, **kw: pytest.fail("wrong database"))
        with socketserver.UnixStreamServer(search.SOCKET, search.QueryHandler) as server:
            t = threading.Thread(target=server.handle_request, daemon=True)
            t.start()
            with pytest.raises(ValueError):
                search.lookup(other, "example")
            t.join(2)
            assert not t.is_alive()


@pytest.mark.parametrize("key", ["KG_DSN", "KG_DEMO_DSN", "PGPASSWORD"])
def test_no_inherited_database_or_combined_mode(clean, monkeypatch, key):
    import isolated
    with pytest.raises(ValueError):
        isolated.configure("all")
    monkeypatch.setenv(key, "unexpected")
    with pytest.raises(ValueError):
        isolated.configure("live")
    with pytest.raises(ValueError):
        isolated.run("encoder")


def test_encoder_rejects_credentials_before_loading_weights(clean):
    import isolated
    with pytest.raises(ValueError):
        isolated.run("encoder")


def test_single_encoder_serves_both_clients_and_rejects_non_text(clean, monkeypatch):
    import isolated
    loads = []
    stub = StubModel()
    monkeypatch.setattr(kg, "load_model", lambda: loads.append(True) or stub)
    path = os.environ["KG_ENCODER_SOCKET"]
    with socketserver.UnixStreamServer(path, isolated.Encode) as server:
        server.model = search.SharedModel()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for invalid in ({"scope": "live"}, [], ["x"] * 3, [["x"]], ["x" * 4097]):
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(2)
                    client.connect(path)
                    client.sendall(json.dumps(invalid).encode() + b"\n")
                    assert client.recv(1) == b""
            assert not stub.calls
            assert kg.encode(isolated.Remote(), ["午睡", "绘画"])[0].startswith("[1,0,")
            assert kg.encode(isolated.Remote(), ["a" * 5000])[0].startswith("[0,1,")
            assert stub.calls == [["午睡", "绘画"], ["a" * 4096]]
            assert loads == [True]
        finally:
            server.shutdown()
            thread.join(2)
