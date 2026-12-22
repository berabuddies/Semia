#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 RiemaLabs
#
# Pre-commit hook: rebuild plugin zipapps when bundled src has changed.
#
# Runs `make bundle-plugins` and checks whether any .pyz file under
# packages/semia-plugins/*/bin/ actually changed bytes on disk. During
# `git commit`, pre-commit stashes unstaged files first, so forgetting to
# stage updated `.pyz` files causes `make bundle-plugins` to rewrite them
# and fail with re-stage instructions; during `pre-commit run --all-files`
# locally or in CI, an up-to-date working tree passes cleanly.
#
# Triggered (per .pre-commit-config.yaml) only when files under
#   packages/semia-cli/src/
#   packages/semia-core/src/
# are staged, so a docs-only or CI-only commit pays no rebuild cost.

set -euo pipefail

# Resolve to repo root regardless of where pre-commit invokes us from.
REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

snapshot_hashes() {
    python3 - <<'PY'
import hashlib, pathlib
for p in sorted(pathlib.Path("packages/semia-plugins").glob("*/bin/*.pyz")):
    print(f"{p.as_posix()}:{hashlib.sha256(p.read_bytes()).hexdigest()}")
PY
}

BEFORE="$(snapshot_hashes)"
make bundle-plugins >/dev/null
AFTER="$(snapshot_hashes)"

if [ "$BEFORE" != "$AFTER" ]; then
    cat >&2 <<'EOF'

──────────────────────────────────────────────────────────────────────
  Plugin zipapps regenerated.

  Your edits under packages/semia-{cli,core}/src/ changed bytes the
  bundles include, so make bundle-plugins produced new .pyz files.

  Re-stage them and retry the commit:

      git add packages/semia-plugins/*/bin/*.pyz
      git commit ...

  (CI runs the same drift check; this hook just catches it locally.)
──────────────────────────────────────────────────────────────────────

EOF
    exit 1
fi
