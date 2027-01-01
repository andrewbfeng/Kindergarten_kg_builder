"""Adapter for the isolated DEMO web and search services."""
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets

from psycopg.conninfo import make_conninfo


def credential(name):
    value = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / name).read_text().rstrip("\n")
    if not value:
        raise ValueError("Missing service credential")
    return value


def configure_database():
    if os.environ.get("KG_SEARCH") != "demo" or "KG_DSN" in os.environ or "PGPASSWORD" in os.environ:
        raise ValueError("Expected isolated DEMO environment")
    if not 0 < int(os.environ["KG_DB_PORT"]) <= 65535:
        raise ValueError("Invalid database port")
    os.environ["KG_DEMO_DSN"] = make_conninfo(
        host="127.0.0.1", port=os.environ["KG_DB_PORT"], dbname=os.environ["KG_DB_NAME"],
        user=os.environ["KG_DB_USER"], password=credential("database"))


def create_router():
    """Always-on session check, independent of both versioned DEMO processes."""
    from flask import Flask, abort, request, session

    app = Flask(__name__, static_folder=None)
    app.secret_key = credential("signer")
    app.config.update(PERMANENT_SESSION_LIFETIME=timedelta(hours=12), SESSION_REFRESH_EACH_REQUEST=False)
    stamp = hashlib.sha256(credential("stamp").encode()).hexdigest()

    @app.get("/_kg_route")
    def route():
        if app.config["SESSION_COOKIE_NAME"] not in request.cookies:
            return "", 204, {"X-KG-Route": "legacy"}
        account = session.get("account")
        if not account:
            abort(403)
        if account == "DEMO" and session.get("stamp") != stamp:
            abort(403)
        # The selected upstream still validates its own session and account.
        return "", 204, {"X-KG-Route": "demo" if account == "DEMO" else "legacy"}

    return app


def create_app():
    from flask import abort, request, session
    from webapp import create_app as teacher_app

    configure_database()
    os.environ.update(KG_WEB_SECRET=credential("signer"), KG_TEACHER_HASH=secrets.token_hex(),
                      KG_ACCESS_HASHES=json.dumps({"DEMO": credential("stamp")}))
    app = teacher_app()

    @app.before_request
    def require_demo():
        # webapp.protect has already checked the signature and current account stamp.
        demo = session.get("account") == "DEMO"
        if request.path == "/_kg_route":
            if not demo and app.config["SESSION_COOKIE_NAME"] in request.cookies:
                # protect() clears non-DEMO sessions. Distinguish a signed live
                # account from a stale DEMO cookie or a mismatched signing key.
                original = app.session_interface.open_session(app, request)
                if not original.get("account") or original["account"] == "DEMO":
                    abort(403)
            return "", 204, {"X-KG-Route": "demo" if demo else "legacy"}
        if not demo or request.path not in ("/", "/api/graph", "/api/search", "/api/mcp-token", "/api/agent-clients", "/api/reviews",
                                         "/api/ai-sharing", "/api/model-settings", "/api/history", "/api/backups"):
            abort(403)

    return app


if __name__ == "__main__":
    # The search venv need not install Flask.
    import runpy
    configure_database()
    runpy.run_module("search_service", run_name="__main__")
