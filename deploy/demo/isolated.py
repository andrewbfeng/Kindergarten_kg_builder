"""Only the encoder loads weights. Each indexer serves one private website socket."""
import grp
import json
import os
from pathlib import Path
import socket
import socketserver
import sys
import threading

from psycopg.conninfo import make_conninfo

import kg
import search_service as search


def check_environment():
    if any(key in os.environ for key in ("KG_DSN", "KG_DEMO_DSN", "PGPASSWORD", "PGPASSFILE")):
        raise ValueError("Unexpected database settings")


class Encode(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        try:
            batch = json.loads(self.rfile.readline(110000))
            if not isinstance(batch, list) or not 1 <= len(batch) <= 2:
                return
            if any(not isinstance(x, str) or len(x) > 4096 for x in batch):
                return
            vectors = self.server.model.encode(batch, normalize_embeddings=True)
            rows = [[float(x) for x in row] for row in vectors]
            self.wfile.write(json.dumps(rows, allow_nan=False).encode() + b'\n')
        except Exception:
            return


class Remote:
    def encode(self, texts, *, normalize_embeddings):
        if not normalize_embeddings:
            raise ValueError('Normalization required')
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(30)
            sock.connect(os.environ['KG_ENCODER_SOCKET'])
            sock.sendall(json.dumps([x[:4096] for x in texts]).encode() + b'\n')
            with sock.makefile('rb') as reader:
                return json.loads(reader.readline(100000))


def configure(scope):
    check_environment()
    if scope not in ('demo', 'live'):
        raise ValueError('Invalid database scope')
    password = (Path(os.environ['CREDENTIALS_DIRECTORY']) / 'database').read_text().rstrip('\n')
    port = int(os.environ['KG_DB_PORT'])
    if not password or not 0 < port <= 65535:
        raise ValueError('Invalid database configuration')
    dsn = make_conninfo(host='127.0.0.1', port=port, dbname=os.environ['KG_DB_NAME'],
                        user=os.environ['KG_DB_USER'], password=password)
    if scope == 'live':
        kg.DSN = dsn
    else:
        os.environ['KG_DEMO_DSN'] = dsn
    os.environ['KG_SEARCH'] = scope
    if list(search.databases()) != [scope]:
        raise ValueError('Unexpected database mapping')


def run(mode):
    if mode == 'encoder':
        check_environment()
        if 'CREDENTIALS_DIRECTORY' in os.environ:
            raise ValueError('Encoder cannot have credentials')
        path = os.environ['KG_ENCODER_SOCKET']
        group = grp.getgrnam(os.environ['KG_INFERENCE_GROUP']).gr_gid
        model = search.SharedModel()
        model.encode(['预热'], normalize_embeddings=True)
        Path(path).unlink(missing_ok=True)
        with socketserver.UnixStreamServer(path, Encode) as server:
            os.chown(path, -1, group)
            os.chmod(path, 0o660)
            server.model = model
            server.serve_forever()
    else:
        configure(mode)
        model = Remote()
        Path(search.SOCKET).unlink(missing_ok=True)
        with socketserver.UnixStreamServer(search.SOCKET, search.QueryHandler) as server:
            server.model = model
            threading.Thread(target=search.run_indexer, args=(model, threading.Event().wait), daemon=True).start()
            server.serve_forever()


if __name__ == '__main__':
    # Never echo libpq errors, credentials or text from the graph.
    sys.excepthook = lambda t, v, b: print('Service failed', t.__name__, file=sys.stderr)
    run(sys.argv[1])
