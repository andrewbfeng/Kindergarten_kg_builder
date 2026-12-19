"""Local Qwen service shared by the teacher website and its background indexer."""
import json
import logging
import os
import socket
import socketserver
import threading
from pathlib import Path

import psycopg

import kg

SOCKET = os.getenv("KG_SEARCH_SOCKET", "/run/kg-search/query.sock")


def databases():
    mode = os.getenv("KG_SEARCH")
    enabled = {}
    if mode in ("demo", "all") and os.getenv("KG_DEMO_DSN"):
        enabled["demo"] = os.environ["KG_DEMO_DSN"]
    if mode in ("live", "all"):
        enabled["live"] = kg.DSN
    return enabled


def index_agent_documents(conn, scope, model):
    """Use the existing index worker and encoder, never the website's input text."""
    if conn.execute("SELECT scope FROM public.kg_ai_binding").fetchone() != (scope,):
        raise ValueError("Agent index scope mismatch")
    conn.execute("""
        DELETE FROM public.kg_ai_vector v WHERE NOT EXISTS (
            SELECT FROM public.kg_ai_source s WHERE s.id=v.id AND s.fingerprint=v.fingerprint
        )""")
    while True:
        rows = conn.execute("""
            SELECT s.id, s.fingerprint, s.body FROM public.kg_ai_source s
            LEFT JOIN public.kg_ai_vector v USING (id, fingerprint)
            WHERE s.scope=%s AND v.id IS NULL ORDER BY s.id LIMIT 2
        """, (scope,)).fetchall()
        if not rows:
            return
        # The caller uses autocommit. Never hold a transaction during inference.
        vectors = kg.encode(model, [body for _, _, body in rows])
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO public.kg_ai_vector(id, fingerprint, embedding)
                SELECT id, fingerprint, %s::vector FROM public.kg_ai_source
                WHERE scope=%s AND id=%s AND fingerprint=%s
                ON CONFLICT (id) DO UPDATE SET fingerprint=excluded.fingerprint, embedding=excluded.embedding
            """, [(vector, scope, key, digest) for vector, (key, digest, _) in zip(vectors, rows, strict=True)])


def index_pending(model):
    for scope, dsn in databases().items():
        try:
            with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as conn:
                kg.embed_nodes(conn, model, batch=2)
                if os.getenv("KG_AI_SEARCH") == scope:
                    index_agent_documents(conn, scope, model)
        except Exception as exc:
            logging.warning("Indexing %s failed (%s), retrying next cycle", scope, type(exc).__name__)


def lookup(scope, query):
    """Web client. No model or database credentials cross the socket."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(SOCKET)
        sock.sendall(json.dumps([scope, query]).encode() + b"\n")
        with sock.makefile("rb") as reply:
            return json.loads(reply.readline())


class QueryHandler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        try:
            scope, query = json.loads(self.rfile.readline(8192))
            with psycopg.connect(databases()[scope], connect_timeout=2) as conn:
                hits = kg.search(conn, self.server.model, query)
            self.wfile.write(json.dumps([row[0] for row in hits]).encode() + b"\n")
        except Exception as exc:
            # Close the connection on error. Never log teacher queries or DSNs.
            logging.warning("Search unavailable (%s)", type(exc).__name__)


class SharedModel:
    """Serialize inference per batch so a full reindex can yield to queries."""
    def __init__(self):
        self.model = kg.load_model()
        self.model.max_seq_length = 512
        self.lock = threading.Lock()

    def encode(self, texts, **kwargs):
        with self.lock:
            return self.model.encode([text[:4096] for text in texts], **kwargs)


def run_indexer(model, wait):
    while True:
        index_pending(model)
        if wait(30):
            return


def create_server():
    Path(SOCKET).unlink(missing_ok=True)
    server = socketserver.UnixStreamServer(SOCKET, QueryHandler)
    server.model = SharedModel()
    return server


if __name__ == "__main__":
    if not databases():
        raise SystemExit("Enable KG_SEARCH=demo, live or all and configure the database first")
    with create_server() as server:
        stop = threading.Event()
        threading.Thread(target=run_indexer, args=(server.model, stop.wait), daemon=True).start()
        try:
            server.serve_forever()
        finally:
            stop.set()
