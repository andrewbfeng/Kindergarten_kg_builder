"""No real credentials, provider calls or teaching records."""
import os
import secrets
import hashlib

import pytest
import psycopg
from cryptography.fernet import Fernet

import webapp
from conftest import ROOT, kg, share_sample
from test_ai_relationships import upgraded
from test_ai_sharing import API, app, batch, rows
from test_reviews import login, school
from test_sharing_checks import activity, inspect_node

SETTINGS = "/api/model-settings"
SCHEMA = ROOT / "db/model_settings.sql"
URL = "https://school.test/v1"
OTHER = "https://other.test/v1"
MODEL = dict(provider="园内平台", model="small", base_url=URL, api_key="secret-example")
OFF = dict(enabled=False, model_id="", policy="standard")


def configure(env, scope="live"):
    env.setenv("KG_MODEL_SETTINGS_SCOPE", scope)
    env.setenv("KG_MODEL_CONFIG_KEY", Fernet.generate_key().decode())
    env.setenv("KG_MODEL_ALLOWED_URLS", URL + "," + OTHER)


@pytest.fixture
def settings(upgraded, monkeypatch):
    configure(monkeypatch)
    with kg.connect() as db:
        db.execute("DROP TABLE IF EXISTS kg_model_settings")
        db.execute(SCHEMA.read_text())
    return webapp.create_app()


def change(state, action="save", **kw):
    return dict(action=action, revision=state["revision"], **kw)


def test_settings_are_scoped_encrypted_and_never_return_a_key(settings, monkeypatch):
    for account in ("T01", "T03"):
        other = login(settings, account)
        assert 'data-models="true"' not in other.get("/").text
        assert other.post(SETTINGS, json={"action":"read"}).status_code == 403
    owner = login(settings, "OWNER")
    assert 'data-models="true"' in owner.get("/").text
    initial = owner.post(SETTINGS, json={"action":"read"}).json
    assert initial["review"] == OFF and initial["models"] == []
    assert initial["endpoints"] == [URL, OTHER]
    assert owner.post(SETTINGS, json={"revision": initial["revision"]}).status_code == 400
    save = change(initial, profile=MODEL)
    assert owner.post(SETTINGS, json=save, headers={"Sec-Fetch-Site":"cross-site"}).status_code == 403
    response = owner.post(SETTINGS, json=save)
    assert response.status_code == 200 and MODEL["api_key"] not in response.text
    state = response.json
    [record] = state["models"]
    assert set(record) == {"id","provider","model","base_url"}
    assert owner.post(SETTINGS, json=save).status_code == 409
    assert state == owner.post(SETTINGS, json={"action":"read"}).json
    with kg.connect() as db:
        db.execute(SCHEMA.read_text())
        sealed, = db.execute("SELECT sealed FROM kg_model_settings").fetchone()
        assert MODEL["api_key"].encode() not in bytes(sealed)
        assert MODEL["api_key"].encode() in Fernet(os.environ["KG_MODEL_CONFIG_KEY"]).decrypt(bytes(sealed))
    edit = dict(record, api_key="", model="large")
    assert owner.post(SETTINGS, json=change(state, profile=dict(edit, base_url=OTHER))).status_code == 400
    for url in ("http://school.test/v1","https://school.test/v1/other","https://127.0.0.1/v1"):
        assert owner.post(SETTINGS, json=change(state, profile=dict(MODEL, base_url=url))).status_code == 400
    state = owner.post(SETTINGS, json=change(state, profile=edit)).json
    assert state["models"] == [dict(record, model="large")]
    state = owner.post(SETTINGS, json=change(state, profile=dict(MODEL, base_url=OTHER))).json
    assert len(state["models"]) == 2
    state = owner.post(SETTINGS, json=change(state,"delete",id=record["id"])).json
    assert [x["base_url"] for x in state["models"]] == [OTHER]
    monkeypatch.setenv("KG_MODEL_CONFIG_KEY", Fernet.generate_key().decode())
    assert login(webapp.create_app(), "OWNER").post(SETTINGS, json={"action":"read"}).status_code == 503
    with kg.connect() as db:
        db.execute("UPDATE kg_ai_scope SET scope='demo'")
    assert owner.post(SETTINGS, json={"action":"read"}).status_code == 503


def test_advice_requires_current_consent_and_never_auto_grants(settings, monkeypatch):
    calls = []

    def assess(self, item):
        calls.append((self.key, self.model, self.policy, item))
        return "unavailable" if self.key == "bad" else "clear"

    monkeypatch.setattr(webapp.PrivacyReviewer, "assess", assess)
    owner = login(settings, "OWNER")
    with kg.connect() as db:
        activity(db, "art", "每个小朋友都画画", dialogue="private")
    item = rows(owner)["art"]
    state = owner.post(SETTINGS, json={"action":"read"}).json
    assert owner.post(SETTINGS, json=change(state, "test", profile=MODEL)).json == {"ok":True}
    assert "画画" not in str(calls) and "private" not in str(calls)
    assert owner.post(SETTINGS, json=change(state, "test", profile=dict(MODEL, api_key="bad"))).json == {"ok":False}
    assert owner.post(SETTINGS, json=change(state, "test", profile=dict(MODEL,base_url="https://blocked.test"))).status_code == 400
    state = owner.post(SETTINGS, json=change(state, profile=MODEL)).json
    [record] = state["models"]
    assert not owner.post(API, json=inspect_node(item)).json["model_enabled"]
    review = dict(enabled=True, model_id=record["id"], policy="context")
    for bad in (dict(review, enabled="yes"), dict(review, model_id=""), dict(review, policy="ignore")):
        assert owner.post(SETTINGS, json=change(state, "review", review=bad)).status_code == 400
    state = owner.post(SETTINGS, json=change(state, "review", review=review)).json
    assert state["review"] == review
    second = login(webapp.create_app(), "OWNER")
    assert second.get(API).json["model_enabled"]
    first = second.post(API, json=inspect_node(item)).json
    assert first["model_revision"] == state["revision"] and URL in first["destination"]
    assert second.post(API, json=inspect_node(item, "privacy")).status_code == 409
    state = owner.post(SETTINGS, json=change(state, profile=dict(record, api_key="new"))).json
    assert not state["review"]["enabled"]
    state = owner.post(SETTINGS, json=change(state, "review", review=review)).json
    assert second.post(API, json=inspect_node(item, "privacy", model_revision=first["model_revision"])).status_code == 409
    assert len(calls) == 2
    checked = second.post(API, json=inspect_node(item, "privacy", model_revision=state["revision"]))
    assert checked.json["hint"] == "clear"
    assert calls[-1][:3] == ("new","small","context")
    assert "private" not in str(calls[-1]) and "画画" in str(calls[-1])
    assert rows(owner)["art"]["audience"] == "internal"
    assert owner.post(API, json=batch([rows(owner)["art"]])).status_code == 409
    state = owner.post(SETTINGS, json=change(state,"delete",id=record["id"])).json
    assert not state["review"]["enabled"] and not second.get(API).json["model_enabled"]


def test_demo_requires_management_key_even_for_read_and_test(school, monkeypatch):
    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not demo:
        pytest.skip("requires isolated demo")
    assert demo != kg.DSN
    with monkeypatch.context() as changes:
        changes.setattr(kg, "DSN", demo)
        kg.cmd_init(None)
        with kg.connect() as db:
            db.execute("TRUNCATE kg_node CASCADE")
            share_sample(db, "demo")
            db.execute("DROP TABLE IF EXISTS kg_model_settings")
            db.execute(SCHEMA.read_text())
    configure(monkeypatch, "demo")
    monkeypatch.setenv("KG_AI_SHARING", "demo")
    monkeypatch.setenv("KG_MCP_SCOPE", "demo")
    code = secrets.token_urlsafe(32)
    monkeypatch.setenv("KG_AI_DEMO_KEY_SHA256", hashlib.sha256(code.encode()).hexdigest())
    demo_app = webapp.create_app()
    assert login(demo_app,"OWNER").post(SETTINGS, json={"action":"read"}).status_code == 404
    client = login(demo_app,"DEMO")
    html = client.get("/").text
    assert 'data-models="true"' not in html
    assert 'data-models="verify"' in html
    for action in ("read","test","save","review","delete"):
        assert client.post(SETTINGS, json={"action":action,"key":"wrong"}).status_code == 403
    state = client.post(SETTINGS, json={"action":"read","key":code}).json
    assert state["models"] == []
    assert client.post(SETTINGS, json=change(state,profile=MODEL,key=code)).status_code == 200


def test_bad_settings_disable_advice_without_breaking_manual_review(settings,monkeypatch):
    monkeypatch.setenv("KG_MODEL_CONFIG_KEY", "bad")
    monkeypatch.setenv("KG_AI_REVIEW_ENABLED", "true")
    monkeypatch.setenv("KG_AI_REVIEW_BASE_URL", URL)
    monkeypatch.setenv("KG_AI_REVIEW_API_KEY","legacy")
    monkeypatch.setenv("KG_AI_REVIEW_MODEL","old")
    owner = login(webapp.create_app(), "OWNER")
    with kg.connect() as db:
        activity(db, "x", "请小朋友")
    assert owner.post(SETTINGS, json={"action":"read"}).status_code == 503
    item = rows(owner)["x"]
    assert not owner.post(API, json=inspect_node(item)).json["model_enabled"]
    assert owner.post(API, json=batch([item],"reviewed")).status_code == 200


def test_web_role_can_update_only_sealed_config(settings):
    from model_settings import ModelSettings
    with kg.connect() as db, db.transaction(force_rollback=True):
        if not db.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("needs disposable cluster administrator")
        db.execute("CREATE ROLE kg_model_test NOLOGIN")
        assert not db.execute("SELECT has_table_privilege('kg_model_test','kg_model_settings','SELECT')").fetchone()[0]
        db.execute("GRANT SELECT ON kg_ai_binding,kg_model_settings TO kg_model_test")
        db.execute("GRANT UPDATE(revision,sealed) ON kg_model_settings TO kg_model_test")
        db.execute("SET LOCAL ROLE kg_model_test")
        assert db.execute("""SELECT has_column_privilege(current_user,'kg_model_settings','scope','UPDATE'),
                              has_table_privilege(current_user,'kg_model_settings','DELETE')""").fetchone() == (False,False)
        store = ModelSettings("live")
        state = store.read(db)
        new = store.update(db, state, change(state,profile=MODEL))
        assert new == store.public(store.read(db))


def test_no_approved_service_still_allows_admin_to_view_settings(settings, monkeypatch):
    monkeypatch.delenv("KG_MODEL_ALLOWED_URLS")
    monkeypatch.setattr(webapp.PrivacyReviewer, "assess", lambda *_: pytest.fail("unexpected model call"))
    site = webapp.create_app()
    owner = login(site, "OWNER")
    assert 'data-models="true"' in owner.get("/").text
    result = owner.post(SETTINGS, json={"action":"read"})
    assert result.status_code == 200
    state = result.json
    assert state["endpoints"] == [] and state["models"] == [] and state["review"] == OFF
    assert not owner.get(API).json["model_enabled"]
    for action in ("test", "save"):
        assert owner.post(SETTINGS, json=change(state, action, profile=MODEL)).status_code == 400
    assert owner.post(SETTINGS, json=change(state, "review", review=dict(OFF, enabled=True))).status_code == 400
    for account in ("T01", "T03"):
        teacher = login(site, account)
        assert 'data-models=' not in teacher.get("/").text
        for action in ("read", "test", "save", "delete", "review"):
            assert teacher.post(SETTINGS, json={"action":action}).status_code == 403
