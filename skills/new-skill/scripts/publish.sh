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

# Strict-YAML gate. `npx skills add` skips a skill whose frontmatter does not parse strictly
# and reports "No valid skills found" — a public repo gets created and nothing installs.
# Catch it here rather than after the push.
#
# PyYAML is required, not optional: a gate that waves the skill through when the parser is
# missing is worse than no gate, because it prints a reassuring line and publishes anyway.
# System python3 usually lacks PyYAML, so borrow one via uv (--no-project so a pyproject.toml
# in the repo can't hijack the resolve).
if command -v uv >/dev/null 2>&1; then
  PY_RUN=(uv run --no-project --quiet --with pyyaml python3)
else
  PY_RUN=(python3)
fi
"${PY_RUN[@]}" - "$REPO_DIR/skills/$NAME/SKILL.md" "$NAME" <<'PY' || exit 2
import sys
path, name = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read().lstrip()
if not text.startswith("---"):
    sys.exit(f"frontmatter: {path} does not start with '---'")
parts = text.split("---", 2)
if len(parts) < 3:
    sys.exit(f"frontmatter: {path} unterminated")
try:
    import yaml
except ImportError:
    sys.exit("frontmatter: PyYAML unavailable and uv could not supply it — refusing to\n"
             "  publish unchecked. `npx skills add` would silently skip a skill whose\n"
             "  frontmatter does not parse strictly. Install uv, or pip install pyyaml.")
try:
    d = yaml.safe_load(parts[1])
except Exception as e:
    sys.exit(f"frontmatter: {path} is not valid YAML — npx skills add would SKIP it.\n"
             f"  {str(e).splitlines()[0]}\n"
             "  Usual cause: ': ' inside an unquoted value; use ' — ' or quote it.")
if not isinstance(d, dict) or not str(d.get("name") or "").strip() \
        or not str(d.get("description") or "").strip():
    sys.exit(f"frontmatter: {path} needs non-empty name and description")
if d["name"] != name:
    sys.exit(f"frontmatter: {path} name '{d['name']}' != '{name}'")
print("  frontmatter: strict YAML OK")
PY

run() { echo "+ $*"; [ "$DRY" = --dry-run ] && return 0; "$@"; }

cd "$REPO_DIR"
echo "== publish $OWNER/$NAME ($VIS) from $REPO_DIR =="

# 1. local git
# -b main: without it the branch is whatever init.defaultBranch says (often master), which
# then mismatches every later `git push origin main` against this repo.
[ -d .git ] || run git init -q -b main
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
  # grep, not rg: rg is not installed everywhere, and a missing binary made this check
  # report a false warning on every successful publish.
  npx --yes skills list 2>/dev/null | sed -e 's/\x1b\[[0-9;]*m//g' | grep -i -- "$NAME" \
    || echo "  ⚠️  '$NAME' not shown by 'skills list' — check manually"
fi
echo "== done: $OWNER/$NAME live =="
