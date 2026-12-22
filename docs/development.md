# Development notes

What we know about this repository: how it fits together, how to test it, and the traps we already hit.
Codex reads [`AGENTS.md`](../AGENTS.md) and Claude Code reads [`CLAUDE.md`](../CLAUDE.md). See the [README](../README.md) for user instructions.

## Source of truth
- `ontology/ontology.json` defines node labels, subtypes, properties and relationships. Change the model there, never only in code.
- After editing `ontology/ontology.json` or `data/sample_graph.json`, run `python scripts/sync_builder.py`: the builder embeds both. `tests/test_sync.py` fails if you forget.
- `builder/index.html` must stay one self-contained file that works offline when double-clicked (no CDN, no build step).

## Tests
Run everything with `./scripts/test.sh`.

| Test | Covers | Needs |
|---|---|---|
| `tests/test_kg.py` | ontology validation, Cypher export | Python, pytest |
| `tests/test_sync.py` | builder embeds the current ontology and sample data | Python, pytest |
| `tests/test_deploy.py` | compose binds to localhost and reads the password from `.env`; `deploy/up.sh` refuses weak passwords; `deploy/backup.sh` writes and prunes dumps (fake `docker`); shellcheck | Python, pytest, `shellcheck-py` |
| `tests/test_isolated.py` | Shared encoder protocol, credential separation and cross-scope rejection | Unix sockets and a stub model |
| `tests/test_demo_ops.py` | DEMO sessions, routing templates, DB identity, backup integrity, health checks, model count and rollback | Python 3.11+, Git, pytest, fake systemd and PostgreSQL commands |
| `tests/test_embed.py` | `kg.py embed`/`search` with a stub model: fills missing vectors, skips unchanged ones, query instruction format, vector size | pytest; DB parts need `KG_TEST_DSN` |
| `tests/test_search.py`, `tests/test_web.py` | Local model socket, indexing, account isolation and fallback | Set both `KG_TEST_DSN` and `KG_TEST_DEMO_DSN` to distinct disposable databases |
| `tests/test_mcp.py`, `tests/test_mcp_tokens.py` | Personal tokens, revocation, isolation, MCP tool discovery, field filtering, authorization, HTTPS and a real stdio child process | MCP SDK, OpenSSL CLI and both disposable test databases |
| `tests/test_ai_sharing.py` | Builder sharing, demo key, batch rollback, MCP visibility and database grants | Both disposable databases, cluster admin for the temporary role test |
| `tests/test_sharing_checks.py` | Field-level screening, privacy, anonymous role approval and revocation | Disposable PostgreSQL + pgvector, MCP SDK |
| `tests/test_revisions.py` | Ontology discovery, versioned patches, concurrent revocation, human review and re-sharing | Both disposable databases and MCP SDK |
| `tests/test_reviews.py`, `tests/test_capacity.py` | Draft isolation, concurrent review, atomic publication, overload rejection and recovery | MCP SDK and both disposable databases |
| `tests/test_db.py` | schema, loader, edge trigger, export round-trip, gap view, example queries | Postgres + pgvector, `KG_TEST_DSN` |
| `tests/builder.test.mjs` | builder smoke test in Chromium, export without dialog | Node 22, Playwright + Chromium |

Setup:
```bash
pip install -r requirements-dev.txt
npm install && npx playwright install chromium
```
- DB tests only run when `KG_TEST_DSN` points at a **throw-away** database. They delete all graph data there:
  `KG_TEST_DSN=postgresql://kg:kg@localhost:5432/kg_test ./scripts/test.sh`
- **CI:** `.github/workflows/test.yml` runs the same tests on every push to `main` or a `claude/**` branch and on every pull request (Postgres + pgvector as a service, so the DB tests always run there).
- Deployment tests use local fixtures. Check rendered units with `systemd-analyze verify` and Nginx with `nginx -t` on a disposable Linux host. Follow [the DEMO runbook](deploy-demo.md) to rehearse a failed health check, timeout, database restore and a successful release before rollout. Never use production credentials or databases for tests.
- Chromium can't reproduce Safari-only behaviour. Changes to export or download code also need a manual check in Safari on macOS: export JSON, and confirm a `.json` (not `.download`) appears in Downloads.

## Embeddings
- Model: **Qwen3-Embedding-0.6B**, 1024 dimensions, loaded in bfloat16 on CPU (about 1.2 GB). All vectors in the database come from this model. Vectors from different models can't be compared: if you change the model, clear them all (`UPDATE kg_node SET embedding = NULL`) and run `embed` again.
- `kg.py embed` fills `kg_node.embedding` where it is NULL. `kg.py load` clears a node's vector when its text changes, so re-running `embed` only redoes those. A concurrent change during inference discards the outdated result and retries the new content.
- Documents are embedded as their `content` (name if SQL NULL) with no instruction; questions use `Instruct: …\nQuery:…` (`query_text` in `scripts/kg.py`).
- Libraries are in `requirements-embed.txt`, kept out of CI; tests use a stub model. Server setup: `docs/deploy-tencent.md`, "Semantic search".
- Not done yet: splitting long texts into `kg_chunk` (decided: later).
- Not covered by automated tests: the real model. Manual check: run `embed`, then `search "帮助孩子午睡入睡"` should list nap-related nodes first.

## Known constraints
- **Safari + a page opened from disk (`file://`):** downloads must use `data:` URLs. A `blob:` URL from such a page is not reliably fetched by Safari and leaves a stuck `.download` file. See the comment above `saveBlob` in `builder/index.html`.
- **macOS quarantine:** exported files get the "downloaded from the internet" mark; double-clicking one with an editor as default app shows a Gatekeeper warning. Expected; see the README section "Opening exported files on macOS" (issue #1).
- **Builder data is per file location:** the builder autosaves to the browser's localStorage, keyed by the page's address. A copy of `index.html` in another folder, or served from `localhost`, starts with its own data.

## Backlog
GitHub **Issues** are the backlog: new requirements and bugs both start as an issue, using the **Feature request** or **Bug report** form.
- Labels: `feature`, `improvement`, `bug`, `question`, `priority: high`.
- Milestones: one per release (e.g. `v0.2.0`). Put the issues planned for that release in it.
- Each issue → branch → pull request with `Fixes #<n>` → CI green → merge. When the milestone is done, release it (below).

## Releases
Teachers download the builder from GitHub **Releases**, not from the repository files. That way everyone has one official copy, and the header (e.g. "KG Builder v0.1.0") shows which one.
1. In a pull request, bump `APP_VERSION` in `builder/index.html` (MAJOR.MINOR.PATCH: MAJOR = ontology change that breaks old exports, MINOR = new features, PATCH = fixes) and add release notes `docs/releases/v<APP_VERSION>.md` (Chinese + English). Merge it once CI is green.
2. Do the manual Safari export check on `main`.
3. Publish: on GitHub open **Actions → release → Run workflow**, keep branch `main`, click **Run workflow**.
   `.github/workflows/release.yml` checks that `docs/releases/v<APP_VERSION>.md` exists and the tag doesn't exist yet, then creates tag `v<APP_VERSION>` and the GitHub Release with `builder/index.html` and `start-builder.command` attached.
   (Pushing the tag yourself, `git tag v<APP_VERSION> && git push origin v<APP_VERSION>` on `main`, runs the same workflow.)
