# CLAUDE.md

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.

---

# Project: Kindergarten KG Builder

## Source of truth
- `ontology/ontology.json` defines node labels, subtypes, properties and relationships. Change the model there, never only in code.
- After editing `ontology/ontology.json` or `data/sample_graph.json`, run `python scripts/sync_builder.py`: the builder embeds both.
- `builder/index.html` must stay one self-contained file that works offline when double-clicked (no CDN, no build step).

## Tests: required for every change
- Run all tests before every commit: `./scripts/test.sh`
  - Python (`tests/test_*.py`, pytest): ontology validation, Cypher export, builder/ontology sync.
  - DB (`tests/test_db.py`): only runs with `KG_TEST_DSN` set to a **throw-away** database; it deletes all graph data there.
  - Browser (`tests/builder.test.mjs`, node:test + Playwright Chromium): builder smoke test and export.
- A bug fix starts with a test that reproduces the bug; a new feature comes with tests. Don't skip, delete or weaken a test to get green.
- Chromium can't reproduce Safari-only behaviour. Changes to export or download code also need a manual check in Safari on macOS (export JSON, confirm a `.json` appears in Downloads, not `.download`).

## Known constraints
- Safari + a page opened from disk (`file://`): downloads must use `data:` URLs (see the comment above `saveBlob` in `builder/index.html`). Don't switch back to `blob:` URLs there.
- Exported files get the macOS quarantine mark; that is expected (see README, "Opening exported files on macOS").
