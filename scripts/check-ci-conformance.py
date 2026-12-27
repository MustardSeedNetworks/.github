#!/usr/bin/env python3
"""Assert a repo's CI actually enforces what the fleet requires.

Two real gaps found by hand on 2026-08-16 are exactly what this catches:

  * niac-go's `i18n` job — which validates banned vocabulary — was not in
    `ci-complete`'s `needs:`, so it ran, went red, and blocked nothing.
  * trellis had none of the four governance gates at all, because its CI was
    ported from stem's *workflows* while the checks live in `scripts/`.

Both were invisible: every check was green, and the repo looked healthy.

Checks
------
1. Required governance scripts exist.
2. Every job defined in ci.yml is either in `ci-complete`'s `needs:` or is
   listed as deliberately advisory in `.github/ci-advisory-jobs.txt` with a
   reason. A job that is neither is a gate that cannot fail the build.
3. Every branch-protection required context is a real emitted check name.
   A required context nothing emits wedges every merge.
4. The fleet status vocabulary has not drifted (policy/status-vocabulary.txt).
   Two vocabularies were live at once and disagreed on the same screen.
5. Workflows set up Go and Node through the fleet's shared composite actions
   (MustardSeedNetworks/.github/.github/actions/setup-{go,node}), and ci.yml
   neither calls the stock ones nor hardcodes `node-version:`. A repo keeps no
   local setup-go/setup-node copy: five copies had drifted 33-79 lines apart.
6. govulncheck does not carry `continue-on-error`. It is a hard fleet gate;
   the flag turns it into a report nobody reads.
7. A `go build` in CI injects the same ldflags `make build` does. Raw
   `go build` produces a binary whose /__version reports "unknown", which is
   a silent violation of the build contract that no test can see.
8. Main pushes get a per-commit concurrency group. `cancel-in-progress` off
   on main protects a *running* build but not a pending one: GitHub keeps one
   pending run per group and cancels the older when a newer arrives, so a
   merge burst silently drops main runs — and release-please, gated on
   workflow_run success, then skips those commits entirely.

9. CodeQL, Scorecard, the license scan, and the TODO tracker do not run on
   push to main, and Release Please's cron is at most daily. Those four
   already have a weekly schedule. A push trigger ran them again on every
   main commit and filled the Free plan's 20 concurrent jobs. Release Please
   already runs from workflow_run; a sub-daily cron is a second copy.
10. Every third-party action pins the major policy/tool-pins.txt names.
11. A release is published only by the shared publish-tested-release action, in
   a job that needs the release gate to have passed and hands on the files it
   tested. Until then it is a draft, however it was made.
12. A ci.yml that runs the Windows installer check in parts names all of them.
13. A test that only compiles on Windows is run by a Windows job. The jobs name
   their packages and tests one by one, so a new one was easily left out.
14. Every name in a `go test -run` list matches a test of its packages, and
   every package named has one. A renamed test left the list and stayed green.
   Not checked: a program built with `go test -c` and run with `-test.run`.
15. The nightly full suite names its start hour, and its two backup schedules are
   at that hour and six hours later, when a night without a run is reported.

Exit 0 clean, 1 on any finding.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

# Settings that must be identical fleet-wide. Free-tier GitHub cannot ENFORCE
# these centrally (org rulesets need Team), so this check detects drift instead.
# Every entry here exists because it was found missing in exactly one repo by
# hand — trellis had none of them on 2026-08-16.
REQUIRED_REPO_SETTINGS = {
    "secret_scanning": "enabled",
    "secret_scanning_push_protection": "enabled",
}

REQUIRED_FILES = [
    (".github/CODEOWNERS", "a CI/release change can weaken a gate without touching product code"),
]

# A script may live in the repo or run from the shared `repo-checks` action
# (G-21), which a workflow names with `checks: <name> ...`.
REQUIRED_SCRIPTS = [
    ("scripts/check-banned-vocabulary.py", "banned-vocabulary", "banned-vocabulary is a no-exceptions rule"),
    ("scripts/check-file-size.sh", "file-size", "file-size ratchet"),
    ("scripts/check-output-escaping.sh", "output-escaping", "output escaping is a security invariant"),
]

SHARED_CHECKS_RE = re.compile(
    r"uses:\s*MustardSeedNetworks/\.github/\.github/actions/repo-checks@[0-9a-f]{40}[^\n]*\n"
    r"\s*with:\n(?:\s+(?!checks:)\w[\w-]*:[^\n]*\n)*?(\s+)checks:\s*"
    # On the same line, or a folded block indented further than its key.
    r"(?:>-?\n((?:\1[ ]+\S[^\n]*\n)+)|([^\n>]+))"
)


def shared_checks(root: Path) -> set[str]:
    """Check names the repo's workflows run from the shared repo-checks action."""
    names: set[str] = set()
    for wf in sorted((root / ".github/workflows").glob("*.y*ml")):
        for m in SHARED_CHECKS_RE.finditer(wf.read_text()):
            names.update((m.group(2) or m.group(3)).split())
    return names

# ci-complete is the aggregator itself; `changes` is a path-filter fan-out that
# every other job already depends on.
NOT_GATES = {"ci-complete", "changes"}


def fail(msg: str) -> None:
    print(f"::error::{msg}")


def job_names(ci: str) -> list[str]:
    """Job keys under `jobs:` only — `on:` also has two-space keys (push, etc)."""
    m = re.search(r"^jobs:\n(.*)", ci, re.S | re.M)
    if not m:
        return []
    return re.findall(r"^  ([a-z][a-z0-9-]*):\s*$", m.group(1), re.M)


def ci_complete_needs(ci: str) -> list[str] | None:
    m = re.search(r"^  ci-complete:\n(.*?)^    (?:if|steps):", ci, re.S | re.M)
    if not m:
        return None
    block = re.search(r"^    needs:\n((?:      - \S+\n)+)", m.group(1), re.M)
    if not block:
        return None
    return re.findall(r"^      - (\S+)$", block.group(1), re.M)


def advisory_jobs(root: Path) -> dict[str, str]:
    """Deliberately-advisory jobs, each with a stated reason."""
    p = root / ".github/ci-advisory-jobs.txt"
    out: dict[str, str] = {}
    if not p.exists():
        return out
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, reason = line.partition("|")
        out[name.strip()] = reason.strip()
    return out


def emitted_checks(repo: str) -> set[str]:
    """Check names actually reported, unioned across main and a recent PR.

    Branch protection gates pull requests, and PR-only checks (pr-body-lint,
    title-lint) never report on main — so main alone is the wrong ground truth
    and produces false "wedged" alarms.
    """
    shas = []
    try:
        shas.append(subprocess.run(
            ["gh", "api", f"repos/{repo}/commits/main", "--jq", ".sha"],
            capture_output=True, text=True, timeout=60, check=True).stdout.strip())
    except Exception:
        pass
    try:
        raw = subprocess.run(
            ["gh", "pr", "list", "-R", repo, "--state", "all", "--limit", "10",
             "--json", "headRefOid", "--jq", ".[].headRefOid"],
            capture_output=True, text=True, timeout=60, check=True).stdout
        shas.extend(x for x in raw.split() if x)
    except Exception:
        pass

    names: set[str] = set()
    for sha in shas:
        try:
            raw = subprocess.run(
                ["gh", "api", f"repos/{repo}/commits/{sha}/check-runs",
                 "--jq", "[.check_runs[].name]", "--paginate"],
                capture_output=True, text=True, timeout=120, check=True).stdout
            for line in raw.strip().splitlines():
                names.update(json.loads(line))
        except Exception:
            continue
    return names


def required_contexts(repo: str) -> list[str]:
    try:
        raw = subprocess.run(
            ["gh", "api", f"repos/{repo}/branches/main/protection", "--jq",
             ".required_status_checks.contexts"],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout.strip()
        return json.loads(raw) if raw else []
    except Exception:
        return []


class LinterFloorUnavailable(Exception):
    """The floor could not be consulted, so it was not verified.

    Distinct from "the floor is met", for the same reason repo_settings keeps
    None and {} apart: as a blocking gate, a missing or unparseable
    golangci-lint would otherwise report a clean pass while checking nothing.
    A gate that silently stops gating is the failure this script exists to catch.
    """


def linter_floor(root: Path, policy_dir: Path) -> list[str]:
    """Enabled linters missing against this repo's declared tier.

    Trellis ran 5 linters with no gosec — no Go security linting at all on a
    customer-facing product — and nothing caught it. A repo may ADD linters;
    dropping below its tier is a finding.

    Raises LinterFloorUnavailable if golangci-lint cannot be consulted.
    """
    tier_file = root / ".github/golangci-tier.txt"
    tier = tier_file.read_text().strip() if tier_file.exists() else "full"
    want = policy_dir / f"golangci-linters-{tier}.txt"
    if not want.exists():
        return []
    try:
        out = subprocess.run(["golangci-lint", "linters"], cwd=root,
                             capture_output=True, text=True, timeout=180).stdout
    except Exception as exc:
        raise LinterFloorUnavailable(f"could not run golangci-lint: {exc}") from exc
    enabled, seen = set(), False
    for line in out.splitlines():
        if line.startswith("Enabled by your configuration"): seen = True; continue
        if line.startswith("Disabled by"): break
        if seen:
            m = re.match(r"^([a-z0-9]+)", line)
            if m: enabled.add(m.group(1))
    if not enabled:
        raise LinterFloorUnavailable(
            "golangci-lint reported no enabled linters — its output format may "
            "have changed"
        )
    required = {l.strip() for l in want.read_text().split() if l.strip()}
    return sorted(required - enabled)


def status_vocabulary(root: Path, policy_dir: Path) -> list[str]:
    """Definitions of the fleet status vocabulary that have drifted.

    Two vocabularies were live at once and disagreed on the same screen
    (MustardSeedNetworks/.github#21): the rollup said `ok` while the card
    beneath it said `success`, and the three card unions differed from each
    other. `info` had been dead in all three for long enough that nobody knew.

    This checks the DEFINITIONS, not the usage sites. Grepping for status
    literals would false-positive by construction: seed's backend legitimately
    emits "success" on the wire, and PollingTargetsPage legitimately compares
    `=== 'ok'` against a backend string. Only the type aliases are canonical,
    so only they are compared.

    Names not in the policy (AlertStatus, TestStatus, ConnectionStatus, the
    cable-pair union) are deliberately out of scope — they are different
    concepts, not a competing dialect.
    """
    want_file = policy_dir / "status-vocabulary.txt"
    if not want_file.exists():
        return []
    want: dict[str, list[str]] = {}
    for line in want_file.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, _, definition = line.partition("\t")
        want.setdefault(name.strip(), []).append(definition.strip())

    ui = root / "ui/src"
    if not ui.is_dir():
        return []

    pattern = re.compile(r"^export type (%s) =" % "|".join(map(re.escape, want)))
    findings = []
    for path in sorted(ui.rglob("*.ts")) + sorted(ui.rglob("*.tsx")):
        try:
            lines = path.read_text().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for n, line in enumerate(lines, 1):
            m = pattern.match(line)
            if not m:
                continue
            name = m.group(1)
            if line.strip() not in want[name]:
                rel = path.relative_to(root)
                findings.append(
                    f"{rel}:{n}: `{name}` has drifted from the fleet vocabulary\n"
                    f"    found:    {line.strip()}\n"
                    f"    expected: {' OR '.join(want[name])}"
                )
    return findings


def repo_settings(repo: str) -> dict | None:
    """Security settings, or None if the lookup itself failed.

    None and {} must stay distinct. Swallowing a failed API call into an empty
    dict reports "secret_scanning=unset" — a policy violation — when the truth
    is that the check never ran. This bit for real: invoking the script with a
    path instead of a repo slug produced `gh api repos/.`, a 404, and two
    fabricated findings against a repo whose settings were correct. Once this
    is a blocking gate, a token blip would red-line the whole fleet the same way.
    """
    try:
        raw = subprocess.run(
            ["gh", "api", f"repos/{repo}", "--jq", ".security_and_analysis"],
            capture_output=True, text=True, timeout=60, check=True).stdout.strip()
        return json.loads(raw) if raw else {}
    except Exception:
        return None


def unpinned_tools(root: Path) -> list[str]:
    """`go install <mod>@latest` in CI or Makefiles.

    An unpinned gate can change behaviour with no code change — either a
    spurious break or a silent loss of coverage. trellis shipped govulncheck
    (a hard gate) on @latest until 2026-08-16.
    """
    hits = []
    globs = [".github/workflows/*.yml", "Makefile", "mk/*.mk"]
    for pat in globs:
        for f in root.glob(pat):
            for i, line in enumerate(f.read_text(errors="ignore").splitlines(), 1):
                # Comments are prose, not gates. A comment explaining why a
                # `go install ...@latest` was replaced used to trip this check,
                # so documenting the fix re-created the finding it described.
                if line.lstrip().startswith("#"):
                    continue
                if re.search(r"go install\s+\S+@latest", line):
                    hits.append(f"{f.relative_to(root)}:{i}")
    return hits


SHARED_SETUP = "MustardSeedNetworks/.github/.github/actions/setup-{}"


def composite_setup(root: Path) -> list[str]:
    """Go and Node come from the fleet's shared setup composites.

    Each repo used to carry its own `.github/actions/setup-{go,node}`. The five
    copies drifted 33-79 lines apart: three saved the npm cache on every pull
    request (the cache-quota problem seed had fixed), two saved the Go cache
    at job start, before anything compiled, and all installed npm 12.1.0
    against a packageManager of 12.2.3 (support plan G-43/G-44). One copy in
    .github, pinned with every other policy ref, cannot drift.

    ci.yml may not call the stock actions either: a job that does has to name
    a version, a second pin that drifts from .nvmrc and go.mod in silence.
    Other workflows that set up once (release.yml, dead-code.yml) may.
    """
    hits = []
    for kind in ("go", "node"):
        local = root / f".github/actions/setup-{kind}"
        if local.exists():
            hits.append(f".github/actions/setup-{kind}: local copy; delete it and "
                        f"use {SHARED_SETUP.format(kind)}")
    workflows = root / ".github/workflows"
    for path in sorted(workflows.glob("*.y*ml")) if workflows.exists() else []:
        rel = path.relative_to(root)
        for i, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            m = re.search(r"uses:\s*\./\.github/actions/setup-(go|node)\b", line)
            if m:
                hits.append(f"{rel}:{i}: uses the local setup-{m.group(1)}; use "
                            f"{SHARED_SETUP.format(m.group(1))}")
            if path.name != "ci.yml":
                continue
            m = re.search(r"uses:\s*actions/setup-(go|node)@", line)
            if m:
                hits.append(f"{rel}:{i}: uses stock actions/setup-{m.group(1)}; "
                            f"use {SHARED_SETUP.format(m.group(1))}")
            if re.search(r"^\s*node-version:", line):
                hits.append(f"{rel}:{i}: hardcodes node-version; the pin is .nvmrc, "
                            f"read by {SHARED_SETUP.format('node')}")
    return hits


ACTION_PIN = re.compile(
    r"^\s*(?:-\s+)?uses:\s*([\w.-]+/[\w.-]+)(?:/[^@\s]*)?@\S+\s+#\s*v?(\d+)\b")


def tool_pins(root: Path, policy_dir: Path) -> list[str]:
    """Third-party actions pin the fleet's major (policy/tool-pins.txt).

    Majors moved one repo at a time: the labeler sat at v6 in stem and
    trellis and v7 elsewhere, the markdownlint action at v24 in three repos
    and v25 in niac-go (support plan G-51). Renovate never auto-merges a
    major, so the file moves first and the repos follow.
    """
    pins_file = policy_dir / "tool-pins.txt"
    if not pins_file.exists():
        return []
    pins = {}
    for raw in pins_file.read_text().splitlines():
        line = raw.split("#", 1)[0].split()
        if len(line) == 2:
            pins[line[0].lower()] = line[1].lstrip("v")
    files = sorted((root / ".github/workflows").glob("*.y*ml"))
    files += sorted((root / ".github/actions").glob("**/action.y*ml"))
    hits = []
    for path in files:
        rel = path.relative_to(root)
        for i, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            m = ACTION_PIN.match(line)
            if not m:
                continue
            want = pins.get(m.group(1).lower())
            if want is not None and m.group(2) != want:
                hits.append(f"{rel}:{i}: {m.group(1)} is pinned at v{m.group(2)}; "
                            f"the fleet pins v{want} (policy/tool-pins.txt)")
    return hits


def govulncheck_advisory(root: Path) -> list[str]:
    """govulncheck must be able to fail the build.

    It is a hard gate fleet-wide and has caught a reachable CVE for real
    (GO-2026-6354/6355 on niac). `continue-on-error` on the step or its job
    turns that into an annotation, which blocks nothing.
    """
    ci = root / ".github/workflows/ci.yml"
    if not ci.exists():
        return []
    lines = ci.read_text(errors="ignore").splitlines()
    hits = []
    for i, line in enumerate(lines):
        if "govulncheck" not in line or line.lstrip().startswith("#"):
            continue
        # Look for continue-on-error in the enclosing step: from the step's
        # `- name:`/`- uses:` marker down to the next one.
        start = i
        while start > 0 and not re.match(r"\s*-\s+(name|uses|run):", lines[start]):
            start -= 1
        end = i + 1
        while end < len(lines) and not re.match(r"\s*-\s+(name|uses|run):", lines[end]):
            end += 1
        for j in range(start, min(end, len(lines))):
            if re.search(r"continue-on-error:\s*true", lines[j]):
                hits.append(f".github/workflows/ci.yml:{j + 1}: govulncheck runs "
                            f"continue-on-error; it is a hard fleet gate")
                break
    return hits


def ldflags_parity(root: Path) -> list[str]:
    """A `go build` that produces a shipped binary must inject the version
    ldflags `make build` does.

    Every build embeds version/commit/buildTime/uiBuildHash, and /__version is
    what deployment validation reads. A raw `go build -o` in ci.yml produces a
    binary reporting "unknown" -- green checks, broken build contract, and no
    test can see it because the binary under test is built the same wrong way.

    Scoped to builds that write an artifact (`-o`). `go build ./...` with no
    output is a compile check -- seed's "Deterministic build check" and its
    CGO-free variant are exactly that, and they need no ldflags. Continuation
    lines are joined first: every real build in the fleet puts `-ldflags` on
    the line after `go build -trimpath \\`, so a line-at-a-time check reports
    each one as a violation of the rule it satisfies.
    """
    ci = root / ".github/workflows/ci.yml"
    if not ci.exists():
        return []
    hits = []
    lines = ci.read_text(errors="ignore").splitlines()
    i = 0
    while i < len(lines):
        start = i
        joined = lines[i]
        while joined.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            joined = joined.rstrip()[:-1] + " " + lines[i].strip()
        i += 1
        st = joined.lstrip()
        if st.startswith("#") or "go build" not in st:
            continue
        if " -o " not in st or "-o /dev/null" in st:
            # No output, or discarded: a compile/cross-compile check rather
            # than a binary anyone runs. seed's "Deterministic build check"
            # and stem's darwin/arm64 cross-compile are both of this shape.
            continue
        if "-ldflags" in st or "LDFLAGS" in st:
            continue
        hits.append(f".github/workflows/ci.yml:{start + 1}: `go build -o` without "
                    f"-ldflags; /__version would report \"unknown\"")
    return hits


# Satellite workflows. Each already has a weekly schedule (and, where it
# matters, a pull_request trigger). A push trigger repeats that work on the
# commit that just landed and takes slots from the merge queue.
PUSH_BUDGET_WORKFLOWS = (
    "codeql.yml",
    "scorecard.yml",
    "license-check.yml",
    "todo-tracker.yml",
)


def on_block(text: str) -> str:
    """The `on:` mapping only. Job steps further down are not triggers."""
    match = re.search(
        r"^on:\n(.*?)(?=^(?:jobs|permissions|concurrency|env|defaults):)",
        text,
        re.M | re.S,
    )
    return match.group(1) if match else ""


def actions_budget(root: Path) -> list[str]:
    """Keep satellite workflows and Release Please off the push hot path.

    The org is on the GitHub Free plan: 20 concurrent hosted jobs for every
    repository together. CodeQL alone is two language jobs per event. Running
    it, Scorecard, the license scan, and the TODO tracker on every push to
    main stacked those jobs on top of the merge queue.
    """
    findings = []
    workflows = root / ".github" / "workflows"
    for name in PUSH_BUDGET_WORKFLOWS:
        path = workflows / name
        if not path.exists():
            continue
        if re.search(r"^  push:\s*$", on_block(path.read_text(errors="ignore")), re.M):
            findings.append(
                f".github/workflows/{name}: push trigger runs this on every "
                "main commit. Keep the weekly schedule, and the pull_request "
                "trigger where the workflow has one. The org has 20 "
                "concurrent jobs."
            )
    release_please = workflows / "release-please.yml"
    if release_please.exists():
        # Only the schedule under `on:`. A cron mentioned in a comment or in
        # a job step is not a trigger.
        for cron in re.findall(
            r"cron:\s*['\"]([^'\"]+)['\"]",
            on_block(release_please.read_text(errors="ignore")),
        ):
            fields = cron.split()
            hour = fields[1] if len(fields) > 1 else ""
            if "*" in hour or "/" in hour:
                findings.append(
                    ".github/workflows/release-please.yml: schedule "
                    f"{cron!r} is more often than daily. workflow_run is the "
                    "trigger; the cron is a once-a-day backstop."
                )
    return findings


def main_concurrency(root: Path) -> list[str]:
    """Main pushes need a per-commit concurrency group.

    `cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}` reads as
    protecting main and does not: GitHub keeps at most one PENDING run per
    group and cancels the older one when a newer arrives, so a merge-queue
    burst kills intermediate main runs while they are still queued -- zero
    jobs, no red check, nothing to retry. release-please is gated on
    `workflow_run.conclusion == 'success'` and is therefore skipped for every
    one of those commits. That is how stem's v0.24.47 went missing while its
    three siblings released from the same batch.

    Keying main by SHA gives every commit its own group.
    """
    ci = root / ".github/workflows/ci.yml"
    if not ci.exists():
        return []
    text = ci.read_text(errors="ignore")
    m = re.search(r"^concurrency:\n((?:[ \t]+.*\n|\n)*)", text, re.M)
    if not m:
        return [".github/workflows/ci.yml: no top-level concurrency block"]
    block = m.group(1)
    group = [l for l in block.splitlines()
             if l.lstrip().startswith("group:") and not l.lstrip().startswith("#")]
    if not group:
        return [".github/workflows/ci.yml: concurrency block has no group"]
    if "github.sha" not in group[0]:
        return [".github/workflows/ci.yml: concurrency group is not keyed by "
                "github.sha on main; a merge burst cancels pending main runs "
                "and release-please skips those commits"]
    return []


def locales_home(root: Path) -> list[str]:
    """The `@locales` alias must resolve to internal/i18n/locales.

    Every product bundles its translations the same way -- a `@locales` Vite
    alias over static JSON imports -- but stem pointed that alias at
    `ui/locales` while seed, niac-go and trellis pointed it at
    `internal/i18n/locales`. One path, four repos, no reason for the odd one
    out, and real cost: the shared i18n gate defaults LOCALES_DIR to
    internal/i18n/locales, so the outlier needed an override in its shim AND
    a `locales-dir:` input in ci.yml, and anyone grepping the documented path
    found nothing (stem#1348).

    Backend-adjacent is canonical because the locales are a product asset, not
    a frontend one: seed's API localizes its own error text and embeds this
    exact directory from Go. A product only adds that loader when its backend
    emits user-facing text -- but the files live here from the start, so the
    day it does there is nothing to move.

    Checking the directory exists is not enough; the alias is what the bundle
    actually reads, so this pins the alias target itself.

    The four repos spell the alias three ways -- a quoted key, a string `find:`
    and a regular-expression `find:` whose replacement sits on the next line --
    so the match is on the bare name and the target is looked for in a short
    window after it. Matching only `'@locales'` would skip seed's vite config
    entirely and pass it for having no alias at all.
    """
    canonical = "internal/i18n/locales"
    findings = []
    for rel in ("ui/vite.config.ts", "ui/vitest.config.ts", "ui/.storybook/main.ts"):
        path = root / rel
        if not path.exists():
            continue
        lines = path.read_text(errors="ignore").splitlines()
        for i, line in enumerate(lines):
            if "@locales" not in line:
                continue
            if line.lstrip().startswith(("//", "*")):
                continue
            if canonical in "\n".join(lines[i:i + 3]):
                continue
            findings.append(
                f"{rel}: the @locales alias does not resolve to "
                f"{canonical}/ -- translations live beside the Go package "
                f"that embeds them, and the shared i18n gate defaults "
                f"LOCALES_DIR there")
    tsconfig = root / "ui/tsconfig.app.json"
    if tsconfig.exists():
        for line in tsconfig.read_text(errors="ignore").splitlines():
            if '"@locales/*"' in line and canonical not in line:
                findings.append(
                    f"ui/tsconfig.app.json: the @locales/* path mapping does "
                    f"not resolve to {canonical}/")
    if findings and not (root / canonical).is_dir():
        findings.append(f"{canonical}/ does not exist")
    return findings


SHARED_REF = re.compile(
    r"^\s*(?:-\s+)?uses:\s*MustardSeedNetworks/\.github/(\S+?)@(\S+)(.*)$",
    re.M | re.I,
)
RELEASE_COMMENT = re.compile(r"^\s*#\s*(v\d+\.\d+\.\d+)\s*$")


def shared_policy_pin(root: Path) -> list[str]:
    """Every MustardSeedNetworks/.github ref in a repo is one release commit.

    The callers used to pin each reusable workflow and composite action to
    whatever commit was current when that line was last touched, commented
    `# .github#N, untagged`. Renovate cannot bump a digest it has no version
    for, so the pins only moved by hand, one line at a time: seed ran eight
    different policy commits at once and stem nine (support plan G-39). A
    repo on one SHA with a `# vX.Y.Z` comment is one the shared-workflows
    Renovate group moves in a single PR.
    """
    findings = []
    pins: dict[str, list[str]] = {}
    files = sorted((root / ".github/workflows").glob("*.y*ml"))
    files += sorted((root / ".github/actions").glob("**/action.y*ml"))
    for path in files:
        rel = path.relative_to(root)
        for n, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            m = SHARED_REF.match(line)
            if not m:
                continue
            target, ref, rest = m.groups()
            where = f"{rel}:{n}"
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                findings.append(
                    f"{where}: MustardSeedNetworks/.github/{target}@{ref} is "
                    "not a 40-hex commit SHA; pin the release commit")
                continue
            comment = RELEASE_COMMENT.match(rest)
            if not comment:
                findings.append(
                    f"{where}: MustardSeedNetworks/.github/{target}@{ref[:7]} "
                    "has no `# vX.Y.Z` comment, so Renovate cannot bump it; "
                    "pin a .github release")
            pins.setdefault(ref, []).append(where)
    if len(pins) > 1:
        listing = "; ".join(f"{ref[:7]} at {', '.join(sites)}"
                            for ref, sites in sorted(pins.items()))
        findings.append(
            f"MustardSeedNetworks/.github is pinned at {len(pins)} different "
            f"commits ({listing}); pin every ref to one .github release")
    return findings


def workflow_jobs(workflow: str) -> dict[str, str]:
    """Each job's key and text, comment lines left out."""
    _, _, jobs = workflow.partition("\njobs:\n")
    jobs = "".join(line for line in jobs.splitlines(keepends=True) if not line.lstrip().startswith("#"))
    parts = re.split(r"^  ([\w-]+):[ \t]*$", jobs, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def job_needs(job: str) -> list[str]:
    """What a job needs: `needs: a`, `needs: [a, b]` or a block list."""
    m = re.search(r"^    needs:[ \t]*(.*(?:\n      - .*)*)$", job, re.M)
    return re.findall(r"[\w-]+", re.sub(r"^\s+- |#.*$", " ", m.group(1), flags=re.M)) if m else []


GATE = "MustardSeedNetworks/.github/.github/workflows/release-gate.yml@"
PUBLISH = "MustardSeedNetworks/.github/.github/actions/publish-tested-release@"


def release_gate(root: Path) -> list[str]:
    """A product's release goes through the release gate, and only then out.

    The gate installs, updates and removes a release's own files while it is
    still a draft. It protects nobody if a workflow can publish around it, or
    if the files that go out are not the ones that were tested.
    """
    rel = ".github/workflows/release.yml"
    if not (root / rel).exists():
        return []
    findings = []
    for path in sorted((root / ".github").glob("**/*.y*ml")):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if "--draft=false" in line and not line.lstrip().startswith("#"):
                findings.append(f"{path.relative_to(root)}:{n}: publishes a release by itself; "
                                "only the publish-tested-release action may")
    for name, draft in ((".goreleaser.yml", r"^  draft:\s*true\s*$"),
                        (".github/release-please-config.json", r'"draft":\s*true')):
        config = root / name
        if config.exists() and not re.search(draft, config.read_text(), re.M):
            findings.append(f"{name}: a release has to start as a draft, or it is public before it is tested")

    jobs = workflow_jobs((root / rel).read_text())
    gates = [name for name, job in jobs.items() if f"uses: {GATE}" in job]
    publishers = [name for name, job in jobs.items() if f"uses: {PUBLISH}" in job]
    if len(gates) != 1 or len(publishers) != 1:
        findings.append(f"{rel}: {len(gates)} jobs run the shared release gate and {len(publishers)} publish with "
                        "publish-tested-release; a release needs one of each")
        return findings
    gate, publisher = gates[0], publishers[0]
    job = jobs[publisher]
    if gate not in job_needs(job):
        findings.append(f"{rel}: job '{publisher}' publishes without needing '{gate}', the release gate")
    # A condition with a status function runs the job after a failed gate too.
    condition = re.search(r"^    if:.*(?:\n      .*)*", job, re.M)
    text = condition.group(0) if condition else ""
    passed = f"needs.{gate}.result == 'success'"
    if re.search(r"\b(?:always|cancelled|failure)\(\)", text) and (passed not in text or "||" in text):
        findings.append(f"{rel}: job '{publisher}' can publish after a failed release gate; its condition has to "
                        f"require {passed}, without an 'or'")
    if not re.search(rf"^\s+assets:\s*\$\{{\{{\s*needs\.{re.escape(gate)}\.outputs\.assets\s*\}}\}}\s*$", job, re.M):
        findings.append(f"{rel}: job '{publisher}' does not publish the files that '{gate}' tested; pass "
                        f"assets: ${{{{ needs.{gate}.outputs.assets }}}}")
    return findings


MSI_SMOKE = "MustardSeedNetworks/.github/.github/actions/windows-msi-smoke@"
MSI_PARTS = ("install", "unfinished", "never")


def msi_parts(root: Path) -> list[str]:
    """A part that no job names is a check that quietly stopped running."""
    rel = ".github/workflows/ci.yml"
    if not (root / rel).exists():
        return []
    named: set[str] = set()
    for job in workflow_jobs((root / rel).read_text()).values():
        steps = [s for s in re.split(r"^      - ", job, flags=re.M) if MSI_SMOKE in s]
        if any(not re.search(r"^\s+part:", s, re.M) for s in steps):
            return []  # runs everything
        if steps:
            for line in re.findall(r"^\s+(?:- )?part:(.*(?:\n\s+- [\w-]+[ \t]*$)*)", job, re.M):
                named.update(re.findall(r"[\w-]+", line.partition(" #")[0]))
    missing = [part for part in MSI_PARTS if part not in named]
    if not named or not missing:
        return []
    return [f"{rel}: the Windows installer check never runs its part '{part}'" for part in missing]


def nightly_hour(root: Path) -> list[str]:
    """The backup schedules follow the start hour; before it they would find last night's run."""
    rel = ".github/workflows/nightly-start.yml"
    text = (root / rel).read_text() if (root / rel).exists() else ""
    if "MustardSeedNetworks/.github/.github/workflows/nightly-start.yml@" not in text:
        return []
    hour = re.search(r"^\s+start-hour:\s*['\"]?(\d+)['\"]?\s*(?:#.*)?$", text, re.M)
    if not hour or int(hour.group(1)) > 23:
        return [f"{rel}: no start-hour from 0 to 23, so no night starts"]
    start = int(hour.group(1))
    want = sorted([start, (start + 6) % 24])
    crons = [c.split() for c in re.findall(r"^\s+- cron:\s*['\"]([^'\"]+)['\"]", on_block(text), re.M)]
    if sorted(int(c[1]) for c in crons if len(c) == 5 and c[1].isdigit()) == want and len(crons) == 2:
        return []
    return [f"{rel}: start-hour {start} needs two schedules, at {start}:13 and {(start + 6) % 24}:13 UTC"]


# One command: `&&` or `;` outside quotes starts the next one.
GO_TEST = re.compile(r"""\bgo test\b(?:'[^'\n]*'|"[^"\n]*"|&(?!&)|[^\n'"&;])*""")
RUN_FLAG = re.compile(r"""\s-run[= ](?:'([^']*)'|"([^"]*)"|(\S+))""")


def go_tests(root: Path) -> list[tuple[bool, list[str], str]]:
    """Every `go test`: whether it runs on Windows, its packages, its -run pattern."""
    commands = []
    workflows = root / ".github" / "workflows"
    for path in sorted(workflows.glob("*.y*ml")) if workflows.is_dir() else []:
        for job in workflow_jobs(path.read_text()).values():
            text = re.sub(r"[\\`]\n\s*", " ", re.sub(r"^\s*#.*$", "", job + "\n", flags=re.M))
            given = re.search(r"^( +)windows-test-command:.*\n(?:\1 .*\n|\s*\n)*", text, re.M)
            parts = [(False, text)]
            if re.search(r"^    runs-on:.*windows", job, re.M):
                parts = [(True, text)]
            elif given:
                parts = [(True, given.group(0)), (False, text.replace(given.group(0), ""))]
            for windows, part in parts:
                for command in GO_TEST.findall(part):
                    run = RUN_FLAG.search(command)
                    pattern = next((g for g in run.groups() if g is not None), "") if run else ""
                    packages = re.findall(r"(?:^|\s)(\./[^\s'\"]*)", RUN_FLAG.sub(" ", command))
                    commands.append((windows, packages, pattern.split("/")[0]))
    return commands


def go_test_files(root: Path) -> list[tuple[str, str, str]]:
    """The package, name and text of every Go test file."""
    files = []
    for folder, below, names in os.walk(root):
        below[:] = sorted(d for d in below if d not in {".git", "node_modules", "vendor", "testdata"})
        package = "./" + Path(folder).relative_to(root).as_posix()
        files += [(package, n, (Path(folder) / n).read_text(errors="replace"))
                  for n in sorted(names) if n.endswith("_test.go")]
    return files


def in_package(package: str, given: str) -> bool:
    return given.rstrip("/") == package or given.endswith("/...") and f"{package}/".startswith(given[:-3])


def test_names(text: str) -> list[str]:
    return [t for t in re.findall(r"^func ((?:Test|Fuzz|Example)\w*)\(", text, re.M) if t != "TestMain"]


def windows_only_tests(root: Path) -> list[str]:
    commands = [(packages, run) for windows, packages, run in go_tests(root) if windows]
    findings = []
    for package, name, text in go_test_files(root):
        if not name.endswith("_windows_test.go") and not re.search(r"^//go:build windows\b(?!.*\|\|)", text, re.M):
            continue
        patterns = [run for packages, run in commands if any(in_package(package, p) for p in packages)]
        left = [t for t in test_names(text) if not any(re.search(run, t) for run in patterns)]
        if left or not patterns:
            findings.append(f"{package[2:]}/{name}: no Windows job runs {', '.join(left) or 'the tests of this package'}")
    return findings


def alternatives(pattern: str) -> list[str]:
    """`^(TestA|TestB.*)$` as `^TestA$` and `^TestB.*$`."""
    group = re.search(r"\(([^()]*)\)", pattern)
    if not group:
        return pattern.split("|")
    return [a for part in group.group(1).split("|")
            for a in alternatives(pattern[:group.start()] + part + pattern[group.end():])]


def not_on_windows(name: str, text: str) -> bool:
    build = re.search(r"^//go:build (.*)$", text, re.M)
    return bool(re.search(r"_(linux|darwin|unix)_test\.go$", name)
                or build and re.search(r"!windows|^(linux|darwin|unix)\b(?!.*windows)", build.group(1)))


def dead_test_names(root: Path) -> list[str]:
    findings = []
    files = go_test_files(root)
    for windows, packages, run in go_tests(root):
        # `^$` compiles without running; a shell variable cannot be read here.
        if run in ("", "^$") or re.search(r"\$[\w{(]", run):
            continue
        tests: dict[str, list[str]] = {p: [] for p in packages}
        for package, name, text in files:
            if windows and not_on_windows(name, text):
                continue
            for given in packages:
                if in_package(package, given):
                    tests[given] += test_names(text)
        where = " ".join(packages) + (" on Windows" if windows else "")
        findings += [f"go test {where}: no test matches '{a}'" for a in alternatives(run)
                     if not any(re.search(a, t) for names in tests.values() for t in names)]
        findings += [f"go test {given}{' on Windows' if windows else ''}: runs no test, none matches '{run}'"
                     for given, names in tests.items() if not any(re.search(run, t) for t in names)]
    return findings


def main() -> int:
    root = Path.cwd()
    repo = sys.argv[1] if len(sys.argv) > 1 else ""
    findings = 0

    for rel, why in REQUIRED_FILES:
        if not (root / rel).exists():
            fail(f"missing {rel} ({why})")
            findings += 1

    repo_root = Path(__file__).resolve().parent.parent
    policy = repo_root / "policy"
    if policy.exists():
        try:
            for missing in linter_floor(root, policy):
                fail(f"linter '{missing}' is in this repo's declared tier but not enabled")
                findings += 1
        except LinterFloorUnavailable as exc:
            fail(f"linter floor not verified: {exc}")
            findings += 1

        for drift in status_vocabulary(root, policy):
            fail(drift)
            findings += 1

        for drift in tool_pins(root, policy):
            fail(drift)
            findings += 1

    for site in unpinned_tools(root):
        fail(f"{site}: `go install ...@latest` — pin it; an unpinned gate can "
             f"change behaviour with no code change")
        findings += 1

    for check in (composite_setup, govulncheck_advisory, ldflags_parity,
                  main_concurrency, locales_home, actions_budget,
                  shared_policy_pin, release_gate, msi_parts, windows_only_tests, dead_test_names,
                  nightly_hour):
        for msg in check(root):
            fail(msg)
            findings += 1

    if repo:
        sa = repo_settings(repo)
        if sa is None:
            fail(f"could not read security settings for '{repo}' — is it an "
                 f"owner/name slug? This script takes a slug, not a path.")
            findings += 1
        else:
            for key, want in REQUIRED_REPO_SETTINGS.items():
                got = (sa.get(key) or {}).get("status")
                if got != want:
                    fail(f"repo setting {key}={got or 'unset'}, fleet requires {want}")
                    findings += 1

    shared = shared_checks(root)
    for rel, shared_name, why in REQUIRED_SCRIPTS:
        if not (root / rel).exists() and shared_name not in shared:
            fail(f"missing required governance script {rel} ({why})")
            findings += 1

    ci_path = root / ".github/workflows/ci.yml"
    if not ci_path.exists():
        fail("no .github/workflows/ci.yml")
        return 1
    ci = ci_path.read_text()

    needs = ci_complete_needs(ci)
    if needs is None:
        # A repo may gate on individual checks instead of an aggregator. That is
        # a valid design — but then branch protection must list them, so verify
        # that instead of demanding an aggregator that was never intended.
        contexts = required_contexts(repo) if repo else []
        if not contexts:
            fail(
                "no ci-complete aggregator AND no branch-protection required "
                "contexts — nothing gates a merge"
            )
            return 1
        print(
            f"  no ci-complete aggregator; gating on {len(contexts)} explicit "
            "required contexts instead"
        )
        needs = []
        for ctx in contexts:
            needs.append(ctx.split(" / ")[0].strip())
        # Match protection's display names back to job keys.
        names = dict(re.findall(r"^  ([a-z][a-z0-9-]*):\n(?:    .*\n)*?    name: (.+)$", ci, re.M))
        resolved = {k for k, v in names.items() if v.strip().strip("'\"") in contexts}
        needs.extend(resolved)

    advisory = advisory_jobs(root)
    for job in job_names(ci):
        if job in NOT_GATES or job in needs:
            continue
        if job in advisory:
            print(f"  advisory (documented): {job} — {advisory[job]}")
            continue
        fail(
            f"job '{job}' is not in ci-complete's needs and is not listed in "
            f".github/ci-advisory-jobs.txt — it runs but cannot block a merge"
        )
        findings += 1

    if repo:
        # Protection lists DISPLAY names, so compare against each job's `name:`
        # (falling back to the key), plus names from every other workflow file.
        # Ground truth: what main's latest commit actually reported. Parsing
        # workflow files misses GitHub-generated checks (the CodeQL aggregate)
        # and reusable-workflow names, producing false wedge warnings.
        emitted = emitted_checks(repo)
        for ctx in required_contexts(repo):
            caller = ctx.split(" / ")[0].strip()
            if caller in emitted:
                continue
            if not emitted:
                print(f"  note: could not read emitted checks; skipped verifying '{ctx}'")
                continue
            # Sampling is best-effort: a context may simply not have run in the
            # sampled commits. Only fail when nothing in any workflow could emit
            # it either — otherwise report it for a human to confirm.
            in_files = any(
                ctx.split(" / ")[0].strip() in wf.read_text()
                for wf in (root / ".github/workflows").glob("*.yml")
            )
            if in_files:
                print(
                    f"  note: required context '{ctx}' not seen in the sampled runs, "
                    "but a workflow references it — confirm it still reports."
                )
                continue
            fail(
                f"required context '{ctx}' was not reported by any sampled run and "
                "no workflow references it — every merge would be wedged"
            )
            findings += 1

    if findings:
        print(f"\nci-conformance: {findings} finding(s)")
        return 1
    print("ci-conformance: passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
