#!/usr/bin/env bash
# publish.sh — publish a NEW dedicated-repo skill (idea → live).
# Run ONLY after the checkpoint approval. Idempotent-ish and loud: prints each
# step and stops on the first failure without half-registering.
#
# Usage: publish.sh <skill-name> <public|private> [--dry-run]
#   Assumes the skill lives at ~/Developments/<skill-name>/skills/<skill-name>/SKILL.md
set -euo pipefail

NAME="${1:?skill name required}"
VIS="${2:?public|private required}"
DRY="${3:-}"
REPO_DIR="$HOME/Developments/$NAME"
OWNER="sunfmin"

[ "$VIS" = public ] || [ "$VIS" = private ] || { echo "visibility must be public|private" >&2; exit 2; }
[ -f "$REPO_DIR/skills/$NAME/SKILL.md" ] || { echo "no skills/$NAME/SKILL.md under $REPO_DIR" >&2; exit 2; }

run() { echo "+ $*"; [ "$DRY" = --dry-run ] && return 0; "$@"; }

cd "$REPO_DIR"
echo "== publish $OWNER/$NAME ($VIS) from $REPO_DIR =="

# 1. local git
[ -d .git ] || run git init -q
run git add -A
if git diff --cached --quiet 2>/dev/null; then
  echo "  (nothing to commit)"
else
  run git commit -q -m "Initial commit: $NAME skill"
fi

# 2. remote: create + push (or push if it already exists)
if gh repo view "$OWNER/$NAME" >/dev/null 2>&1; then
  echo "  repo exists — pushing"
  git remote get-url origin >/dev/null 2>&1 || run git remote add origin "https://github.com/$OWNER/$NAME.git"
  run git push -u origin HEAD
else
  run gh repo create "$OWNER/$NAME" "--$VIS" --source=. --remote=origin --push
fi

# 3. register + install globally
run npx --yes skills add "$OWNER/$NAME" -g -y

# 4. verify
echo "== verify =="
if [ "$DRY" != --dry-run ]; then
  npx --yes skills list 2>/dev/null | rg -i "$NAME" || echo "  ⚠️  '$NAME' not shown by 'skills list' — check manually"
fi
echo "== done: $OWNER/$NAME live =="
