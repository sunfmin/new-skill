#!/usr/bin/env python3
"""
trigger_test.py — verify a candidate skill's DISCOVERY behavior.

For each `should_fire` prompt the candidate skill must activate; for each `decoy`
prompt it must NOT. Activation is measured faithfully: we run a real headless
`claude -p` turn with execution tools disabled (so nothing actually runs) and
detect whether Claude invoked the `Skill` tool naming this candidate.

Why this config (validated empirically):
  - default/session model (NOT a forced small model) → matches how Felix runs;
  - --max-turns 1                → stop right after the first assistant message;
  - --disallowedTools <exec>     → Skill can still LOAD, but Bash/Edit/Write/etc.
                                    can never run, so a should-fire skill has zero
                                    side effects during the probe;
  - --output-format stream-json  → we read the tool_use blocks directly.
The "just tell me which skill" probe was rejected: the model often ignores the
format and just answers, giving false readings.

Discovery: the candidate is symlinked into a throwaway project's .claude/skills/
so it is visible AS A PROJECT SKILL, while all of Felix's global skills stay
visible too — a realistic field of competitors for the decoys to land on.

Usage:
  trigger_test.py --name <skill> --skill-dir <dir-with-SKILL.md> --cases cases.json
    [--model <id>] [--jobs 3] [--timeout 180] [--json-out results.json]

cases.json: {"should_fire": ["prompt", ...], "decoys": ["prompt", ...]}
Exit 0 iff every case passed.
"""
import argparse, json, os, re, subprocess, sys, tempfile, shutil
from concurrent.futures import ThreadPoolExecutor

EXEC_TOOLS = ["Bash", "Edit", "Write", "Task", "WebFetch", "WebSearch",
              "NotebookEdit", "EnterWorktree", "ExitWorktree"]


def validate_frontmatter(skill_dir, expected_name):
    """Gate: fail before spending any tokens if the frontmatter is not STRICT YAML.

    `npx skills add` parses frontmatter strictly and SILENTLY SKIPS a skill that does not
    parse — "No valid skills found" — so the skill publishes as nothing. Both this harness and
    the agent runtime read SKILL.md leniently, which means a trigger test can pass every case
    while the skill is unpublishable. That happened for real: a description containing `: `
    (colon-space) inside an unquoted scalar produced
      "Nested mappings are not allowed in compact mappings"
    and the install was a no-op even though discovery tested 7/7.
    """
    path = os.path.join(skill_dir, "SKILL.md")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if not text.lstrip().startswith("---"):
        sys.exit(f"FRONTMATTER: {path} does not start with '---'")
    parts = text.lstrip().split("---", 2)
    if len(parts) < 3:
        sys.exit(f"FRONTMATTER: {path} has unterminated frontmatter")
    fm = parts[1]

    try:
        import yaml
    except ImportError:
        yaml = None

    data = None
    if yaml is not None:
        try:
            data = yaml.safe_load(fm)
        except Exception as e:
            sys.exit(
                f"FRONTMATTER: {path} is not valid YAML — `npx skills add` will SKIP it.\n"
                f"  {str(e).splitlines()[0]}\n"
                "  Most common cause: ': ' (colon-space) inside an unquoted value. Replace it\n"
                "  with ' — ', or wrap the whole value in quotes."
            )
    else:
        # No PyYAML available: still catch the failure mode that actually bites.
        for ln in fm.splitlines():
            m = re.match(r"^([A-Za-z_][\w-]*):[ \t]*(\S.*)$", ln)
            if m and m.group(2)[0] not in "'\"[{|>&*" and ": " in m.group(2):
                sys.exit(
                    f"FRONTMATTER: {path} key '{m.group(1)}' has an unquoted value containing\n"
                    "  ': ' — strict YAML reads that as a nested mapping, so `npx skills add`\n"
                    "  will SKIP the skill. Replace with ' — ' or quote the value."
                )

    if isinstance(data, dict):
        for key in ("name", "description"):
            if not str(data.get(key) or "").strip():
                sys.exit(f"FRONTMATTER: {path} is missing a non-empty '{key}'")
        if data["name"] != expected_name:
            sys.exit(
                f"FRONTMATTER: {path} declares name '{data['name']}' but --name is "
                f"'{expected_name}' — they must match or discovery installs under the wrong id."
            )

    how = "strict YAML" if yaml else "regex fallback (pip install pyyaml for a real check)"
    print(f"  frontmatter gate: OK via {how}")


def invoked_skills(prompt, project_dir, model, timeout):
    """Return the set of skill names Claude invoked via the Skill tool for `prompt`."""
    cmd = ["claude", "-p", prompt, "--max-turns", "1",
           "--disallowedTools", *EXEC_TOOLS,
           "--output-format", "stream-json", "--verbose"]
    if model:
        cmd += ["--model", model]
    try:
        proc = subprocess.run(cmd, cwd=project_dir, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None  # inconclusive
    skills = set()
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") != "assistant":
            continue
        for block in ev.get("message", {}).get("content", []) or []:
            if block.get("type") == "tool_use" and block.get("name") == "Skill":
                name = (block.get("input") or {}).get("skill")
                if name:
                    skills.add(name)
    return skills


def run_case(kind, prompt, name, project_dir, model, timeout):
    fired = invoked_skills(prompt, project_dir, model, timeout)
    if fired is None:
        return {"kind": kind, "prompt": prompt, "fired": None,
                "pass": False, "note": "TIMEOUT / inconclusive"}
    hit = name in fired
    ok = hit if kind == "should_fire" else not hit
    return {"kind": kind, "prompt": prompt, "fired": sorted(fired),
            "candidate_fired": hit, "pass": ok}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--skill-dir", required=True,
                    help="dir containing the candidate SKILL.md")
    ap.add_argument("--cases", required=True, help="JSON with should_fire/decoys")
    ap.add_argument("--model", default=None)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--json-out", default=None)
    a = ap.parse_args()

    skill_dir = os.path.abspath(a.skill_dir)
    if not os.path.isfile(os.path.join(skill_dir, "SKILL.md")):
        sys.exit(f"no SKILL.md in {skill_dir}")
    # Runs first: a broken-frontmatter skill is unpublishable no matter how well it triggers.
    validate_frontmatter(skill_dir, a.name)
    with open(a.cases) as f:
        cases = json.load(f)

    proj = tempfile.mkdtemp(prefix="triggertest-")
    try:
        os.makedirs(os.path.join(proj, ".claude", "skills"))
        os.symlink(skill_dir, os.path.join(proj, ".claude", "skills", a.name))
        work = ([("should_fire", p) for p in cases.get("should_fire", [])] +
                [("decoy", p) for p in cases.get("decoys", [])])
        with ThreadPoolExecutor(max_workers=a.jobs) as ex:
            results = list(ex.map(
                lambda kp: run_case(kp[0], kp[1], a.name, proj, a.model, a.timeout),
                work))
    finally:
        shutil.rmtree(proj, ignore_errors=True)

    sf = [r for r in results if r["kind"] == "should_fire"]
    dc = [r for r in results if r["kind"] == "decoy"]
    sf_pass, dc_pass = sum(r["pass"] for r in sf), sum(r["pass"] for r in dc)
    all_pass = all(r["pass"] for r in results)

    print(f"\nTRIGGER TEST — {a.name}")
    print(f"  should-fire: {sf_pass}/{len(sf)} activated")
    print(f"  decoys     : {dc_pass}/{len(dc)} stayed clean")
    for r in results:
        mark = "✓" if r["pass"] else "✗"
        tag = "fire" if r["kind"] == "should_fire" else "quiet"
        got = ",".join(r["fired"]) if r.get("fired") else (r.get("note") or "none")
        print(f"  {mark} [{tag}] {r['prompt'][:60]!r:64} → {got}")

    if a.json_out:
        with open(a.json_out, "w") as f:
            json.dump({"name": a.name, "all_pass": all_pass, "results": results}, f, indent=2)
    print(f"\n{'PASS' if all_pass else 'FAIL'}")
    sys.exit(0 if all_pass else 1)


if __name__ == "__main__":
    main()
