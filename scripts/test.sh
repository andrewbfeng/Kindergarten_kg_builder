#!/bin/bash
# Run all automated tests.   DB tests run only when KG_TEST_DSN is set (throw-away database!).
set -e
cd "$(dirname "$0")/.."
python3 -m pytest -q tests
node --test tests/*.test.mjs
