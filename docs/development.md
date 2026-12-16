# Development notes

What we know about this repository: how it fits together, how to test it, and the traps we already hit.
General working rules are in [`CLAUDE.md`](../CLAUDE.md); user-facing instructions are in the [README](../README.md).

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
| `tests/test_db.py` | schema, loader, incremental embeddings and cosine search (fake model), edge trigger, export round-trip, gap view, example queries | Postgres + pgvector, `KG_TEST_DSN` |
| `tests/builder.test.mjs` | builder smoke test in Chromium, export without dialog | Node 22, Playwright + Chromium |

Setup:
```bash
pip install -r requirements-dev.txt
npm install && npx playwright install chromium
```
- DB tests only run when `KG_TEST_DSN` points at a **throw-away** database. They delete all graph data there:
  `KG_TEST_DSN=postgresql://kg:kg@localhost:5432/kg_test ./scripts/test.sh`
- **CI:** `.github/workflows/test.yml` runs the same tests on every push to `main` or a `claude/**` branch and on every pull request (Postgres + pgvector as a service, so the DB tests always run there).
- `deploy/` is tested with a fake `docker` only. Changes there also need a manual run on a real server (see `docs/deploy-tencent.md`, take a snapshot first).
- Chromium can't reproduce Safari-only behaviour. Changes to export or download code also need a manual check in Safari on macOS: export JSON, and confirm a `.json` (not `.download`) appears in Downloads.

## Semantic search
After `init` and `load`, run these in a Python 3.12 virtual environment with the same `KG_DSN`.
For a small Linux server, use the [Tencent CPU setup](deploy-tencent.md#8-semantic-search-on-the-server).

```bash
python -m pip install -r requirements-embed.txt
python scripts/kg.py embed
python scripts/kg.py search "帮助孩子午睡入睡"
```

The first model load downloads about 1.2 GB from Hugging Face. Inference runs on the local CPU.
Once cached, set `HF_HUB_OFFLINE=1` to skip network checks. With the sample graph, look for
`cs-nap` in the five results (cosine similarity, node ID and name). Only embedded nodes are searched.

- **Model provenance** — `Qwen/Qwen3-Embedding-0.6B`, revision `97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`,
  1024 dimensions, normalized. Keep the same model and revision for every node and query.
  The database cannot detect a different model with the same dimension. If switching, back up the
  database and rebuild all vectors before searching. Never mix models.
- `embed` passes flattened `kg_node.content` unchanged (fallback to the name for SQL NULL).
  Only queries get the Qwen prefix `Instruct: <task>\nQuery: <query>`. Chunking is deferred.
- Run `embed` after each ordinary `load`. Only new or changed nodes need vectors. Each batch of
  four commits separately, so an interrupted run can resume. A complete graph skips model loading.
  `load --replace` deletes the existing graph and its vectors.
- The base CLI and tests need no model packages. CI uses a fake encoder with real pgvector.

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
