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
5. ci.yml sets up Go and Node through this repo's composite actions, not the
   stock ones, and hardcodes no `node-version:`. The Node pin lives in one
   file per repo; a workflow that bypasses it pins a second, silently.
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

9. The shared interface theme matches the canonical copy byte for byte.
   `ui/src/theme/msn-shared.css` had drifted into three versions across the
   four UI repos with nothing able to see it, so all four shipped the same
   1.45:1 light border.

10. CodeQL, Scorecard, the license scan, and the TODO tracker do not run on
    push to main, and Release Please's cron is at most daily. Those four
    already have a weekly schedule. A push trigger ran them again on every
    main commit and filled the Free plan's 20 concurrent jobs. Release Please
    already runs from workflow_run; a sub-daily cron is a second copy.

11. The shared page components match the canonical set byte for byte, once a
    product has copied them (`ui/src/shared/` exists). `scripts/ui_shared.py`
    holds the mapping and the manifest; the theme keeps its own rule above.

Exit 0 clean, 1 on any finding.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import ui_shared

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
    ("scripts/check-file-size.sh", None, "file-size ratchet"),
    ("scripts/check-output-escaping.sh", "output-escaping", "output escaping is a security invariant"),
]

SHARED_CHECKS_RE = re.compile(
    r"uses:\s*MustardSeedNetworks/\.github/\.github/actions/repo-checks@[0-9a-f]{40}[^\n]*\n"
    r"\s*with:\n(?:\s+(?!checks:)\w[\w-]*:[^\n]*\n)*?\s+checks:\s*([^\n]+)"
)


def shared_checks(root: Path) -> set[str]:
    """Check names the repo's workflows run from the shared repo-checks action."""
    names: set[str] = set()
    for wf in sorted((root / ".github/workflows").glob("*.y*ml")):
        for m in SHARED_CHECKS_RE.finditer(wf.read_text()):
            names.update(m.group(1).split())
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


def shared_theme(root: Path, repo_root: Path) -> list[str]:
    """The product's copy of the shared theme, if it has drifted.

    The four UI repos each keep a copy of the colour tokens, and on 2026-09-15
    they were three different files (.github#69): seed and niac-go identical,
    stem with its own success green, trellis with an extra typography block.
    Every repo was green throughout — a per-repo check cannot see a fleet-wide
    divergence, and the divergence is what let all four ship a light-mode
    border at 1.45:1 against WCAG 1.4.11's 3:1.

    Compared by hash rather than by token, deliberately: a semantic comparison
    would let the comments explaining WHY a value is what it is drift apart,
    and those comments are the only record of the measurements behind them.

    Only a repo whose ui/src ships a stylesheet is in scope. A backend-only
    repo has no ui/src, and foundation's ui/src is a TypeScript contracts
    package that renders nothing, so neither has colours that could drift.
    """
    canonical = repo_root / "ui/theme/msn-shared.css"
    if not canonical.exists():
        return []
    ui = root / "ui/src"
    if not ui.is_dir() or not any(ui.rglob("*.css")):
        return []
    copy = root / "ui/src/theme/msn-shared.css"
    if not copy.exists():
        return [
            "ui/src/theme/msn-shared.css is missing — every UI repo carries a "
            "byte-identical copy of the canonical shared theme"
        ]
    want = hashlib.sha256(canonical.read_bytes()).hexdigest()
    got = hashlib.sha256(copy.read_bytes()).hexdigest()
    if got == want:
        return []
    return [
        f"ui/src/theme/msn-shared.css has drifted from the canonical theme\n"
        f"    found:    sha256 {got[:12]}\n"
        f"    expected: sha256 {want[:12]} (MustardSeedNetworks/.github "
        f"ui/theme/msn-shared.css)\n"
        f"    Change the canonical file and re-copy it into all four repos; "
        f"a product-local edit cannot pass."
    ]


def shared_components(root: Path, repo_root: Path) -> list[str]:
    """A product's copies of the shared page components, if they have drifted.

    Same reasoning as the theme: four repos, no master, and a per-repo check
    cannot see a fleet-wide divergence. Only a product that has copied the set
    (its `ui/src/shared/` exists) is in scope, so a component added upstream
    never turns a product red before its adoption PR. Its theme file is left to
    `shared_theme` above.
    """
    if not (repo_root / ui_shared.MANIFEST).exists() or not ui_shared.adopted(root):
        return []
    return ui_shared.verify(repo_root, root, prefix=f"{ui_shared.SHARED_DEST.as_posix()}/")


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


def composite_setup(root: Path) -> list[str]:
    """ci.yml must use this repo's composite setup actions, not the stock ones.

    The Go and Node versions live in `.github/actions/setup-{go,node}`, one
    file per concern per repo. A ci.yml job that calls `actions/setup-node`
    directly has to name a version, which is then a second pin that drifts
    from the first in silence. Other workflows that call setup once
    (release.yml, dead-code.yml) may use the stock action -- the indirection
    is not worth it for a one-off -- so this is scoped to ci.yml.
    """
    ci = root / ".github/workflows/ci.yml"
    if not ci.exists():
        return []
    hits = []
    for i, line in enumerate(ci.read_text(errors="ignore").splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        m = re.search(r"uses:\s*actions/setup-(go|node)@", line)
        if m:
            hits.append(f".github/workflows/ci.yml:{i}: uses stock "
                        f"actions/setup-{m.group(1)}; use ./.github/actions/setup-{m.group(1)}")
        if re.search(r"^\s*node-version:", line):
            hits.append(f".github/workflows/ci.yml:{i}: hardcodes node-version; "
                        f"the pin belongs in .github/actions/setup-node")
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


def main() -> int:
    root = Path.cwd()
    repo = sys.argv[1] if len(sys.argv) > 1 else ""
    findings = 0

    for rel, why in REQUIRED_FILES:
        if not (root / rel).exists():
            fail(f"missing {rel} ({why})")
            findings += 1

    repo_root = Path(__file__).resolve().parent.parent
    for drift in shared_theme(root, repo_root):
        fail(drift)
        findings += 1

    for drift in shared_components(root, repo_root):
        fail(drift)
        findings += 1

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

    for site in unpinned_tools(root):
        fail(f"{site}: `go install ...@latest` — pin it; an unpinned gate can "
             f"change behaviour with no code change")
        findings += 1

    for check in (composite_setup, govulncheck_advisory, ldflags_parity,
                  main_concurrency, locales_home, actions_budget,
                  shared_policy_pin):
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
