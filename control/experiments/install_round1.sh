#!/usr/bin/env bash
# Run from /opt/eacld, once the target commit has been fetched locally.
# Never touch PostgreSQL contents or secrets. No force checkout/reset.
set -euo pipefail
cd /opt/eacld
ROLE="${1:?usage: install_round1.sh control|edge|nodes|reference|core COMMIT}"
COMMIT="${2:?exact validated commit required}"
case "$ROLE" in control|edge|nodes|reference|core) ;; *) echo "Invalid VM role" >&2; exit 2;; esac
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]]
git cat-file -e "$COMMIT^{commit}"
STATUS="$(git status --porcelain --untracked-files=no)"
PLACEHOLDER="core/volumes/postgres/.gitkeep"
# The initialized database may legitimately have no tracked empty placeholder.
# Only this precise unstaged deletion may be ignored, only if unchanged in
# the target tree. No physical file, directory, permission or DB is modified.
if [[ "$ROLE" == core && "$STATUS" == " D $PLACEHOLDER" ]]; then
    [[ "$(git rev-parse "HEAD:$PLACEHOLDER")" == "$(git rev-parse "$COMMIT:$PLACEHOLDER")" ]]
    git update-index --skip-worktree -- "$PLACEHOLDER"
    STATUS="$(git status --porcelain --untracked-files=no)"
fi
if [[ -n "$STATUS" ]]; then
    printf 'Unexpected tracked modifications; no checkout performed:\n%s\n' "$STATUS" >&2
    exit 1
fi
git checkout --detach "$COMMIT"
[[ "$(git rev-parse HEAD)" == "$COMMIT" ]]
cd "/opt/eacld/$ROLE"
docker compose up --build -d
docker compose ps
printf 'Installed %s on %s\n' "$COMMIT" "$ROLE"
