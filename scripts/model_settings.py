"""Per-school model profiles. Only the Web service owns the encryption key."""
import json
import os
import re
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from flask import abort


def approved_base(base):
    try:
        url = urlsplit(base)
        return (url.scheme == "https" and bool(url.hostname) and url.port != 0
                and url.username is None and not url.query and not url.fragment
                and bool(re.fullmatch(r"https://[a-zA-Z0-9.:\[\]-]+(?:/[a-zA-Z0-9._-]+)*", base))
                and not any(x in (".", "..") for x in url.path.split("/")))
    except ValueError:
        return False


class ModelSettings:
    def __init__(self, scope):
        self.scope = scope
        self.endpoints = list(dict.fromkeys(s.strip().rstrip("/") for s in
                                            os.getenv("KG_MODEL_ALLOWED_URLS", "").split(",") if s.strip()))
        try:
            self.cipher = Fernet(os.getenv("KG_MODEL_CONFIG_KEY", ""))
        except ValueError:
            self.cipher = None

    def read(self, conn):
        if not self.cipher or not self.endpoints or not all(map(approved_base, self.endpoints)):
            abort(503)
        row = conn.execute("""SELECT revision::text,sealed FROM public.kg_model_settings
                              JOIN public.kg_ai_binding USING(scope) WHERE scope=%s""", (self.scope,)).fetchone()
        if not row:
            abort(503)
        revision, sealed = row
        if sealed is None:
            return dict(scope=self.scope, revision=revision, models=[],
                        review=dict(enabled=False, model_id="", policy="standard"))
        try:
            state = json.loads(self.cipher.decrypt(bytes(sealed)))
        except (InvalidToken, ValueError):
            abort(503)
        if state["scope"] != self.scope or state["revision"] != revision:
            abort(503)
        return state

    def public(self, state):
        return dict(revision=state["revision"], review=state["review"], endpoints=self.endpoints,
                    models=[{k: p[k] for k in ("id","provider","model","base_url")} for p in state["models"]])

    def profile(self, state, data):
        if not isinstance(data, dict) or set(data) - {"id","provider","model","api_key","base_url"}:
            abort(400)
        if not all(isinstance(v, str) for v in data.values()) or data.get("base_url") not in self.endpoints:
            abort(400)
        if not all(re.fullmatch(r"[^\x00-\x1f\x7f]{1,128}", data.get(k, "").strip())
                   for k in ("provider", "model")):
            abort(400)
        old = next((p for p in state["models"] if p["id"] == data.get("id")), None)
        if "id" in data and not old:
            abort(409)
        key = data.get("api_key", "")
        if not key and old and old["base_url"] == data["base_url"]:
            key = old["api_key"]
        if not re.fullmatch(r"[!-~]{1,4096}", key):
            abort(400)
        return dict(id=old["id"] if old else uuid4().hex, provider=data["provider"].strip(),
                    model=data["model"].strip(), base_url=data["base_url"], api_key=key)

    def selected(self, state):
        review = state["review"]
        if review["enabled"]:
            return next((p for p in state["models"] if p["id"] == review["model_id"]
                         and p["base_url"] in self.endpoints), None)

    def update(self, conn, state, data):
        models, review = state["models"], state["review"]
        if data["action"] == "save":
            profile = self.profile(state, data.get("profile"))
            if "id" not in data["profile"]:
                if len(models) >= 32:
                    abort(400)
                models.append(profile)
            else:
                previous = next(p for p in models if p["id"] == profile["id"])
                if previous != profile and review["model_id"] == profile["id"]:
                    review["enabled"] = False
                previous.update(profile)
        elif data["action"] == "delete":
            old = next((p for p in models if p["id"] == data.get("id")), None)
            if not old:
                abort(409)
            models.remove(old)
            if review["model_id"] == old["id"]:
                review.update(enabled=False, model_id="")
        elif data["action"] == "review":
            selected = data.get("review")
            if (not isinstance(selected, dict) or selected.keys() != review.keys()
                    or not isinstance(selected["enabled"], bool)
                    or selected["policy"] not in ("standard", "context")
                    or selected["model_id"] not in ["", *(p["id"] for p in models)]):
                abort(400)
            review.update(selected)
            if review["enabled"] and not self.selected(state):
                abort(400)
        else:
            abort(400)
        previous_revision = state["revision"]
        state["revision"] = str(uuid4())
        sealed = self.cipher.encrypt(json.dumps(state).encode())
        updated = conn.execute("""UPDATE public.kg_model_settings SET revision=%s, sealed=%s
                                  WHERE scope=%s AND revision::text=%s""",
                               (state["revision"], sealed, self.scope, previous_revision))
        if updated.rowcount != 1:
            abort(409)
        return self.public(state)
