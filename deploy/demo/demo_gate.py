"""Adapter for the isolated DEMO web and search services."""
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
            if not demo and app.session_interface.open_session(app, request).get("account") == "DEMO":
                abort(403)  # Never send a stale DEMO session to the legacy database.
            return "", 204, {"X-KG-Route": "demo" if demo else "legacy"}
        if not demo or request.path not in ("/", "/api/graph", "/api/search"):
            abort(403)

    return app


if __name__ == "__main__":
    # The search venv need not install Flask.
    import runpy
    configure_database()
    runpy.run_module("search_service", run_name="__main__")
