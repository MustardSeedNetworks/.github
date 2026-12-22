#!/usr/bin/env python3
"""UI code takes its colours from the theme tokens, never from raw values.

Scans ui/src for the ways a colour escapes the theme:

  raw-palette      a Tailwind palette class (bg-gray-100)
  bare-white-black bg-white, text-black and the like
  color-var        text-[var(--color-x)] where text-x says the same
  raw-hex          a hex literal, in TypeScript or in a stylesheet outside theme/
  rgb-hsl          an rgb()/hsl() literal
  dark-variant     a `dark:` class; the tokens already switch with the mode
  opacity-dim      opacity-N on a layer, which dims its text below contrast
                   (opacity-0 hides an element rather than dimming it)
  undefined-token  a colour utility whose --color-* is defined nowhere, so
                   Tailwind emits nothing and the element has no colour

and checks that index.css imports the shared theme and the product's own.
Comments, tests, stories, mocks and ui/src/theme are not scanned.

A repo's exceptions are data: scripts/token-discipline-exclusions.txt, one
`<rule> <path under ui/src>  # <why>` per line. An exception that no longer
matches anything fails, so the list can only shrink.

`--advise` prints the spacing, type and layout shorthands that have a semantic
class. Those never fail; they are a work list, so a normal run omits them.

Run locally: scripts/shared-check.sh token-discipline
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SRC = Path("ui/src")
EXCLUSIONS = Path("scripts/token-discipline-exclusions.txt")

SKIPPED = re.compile(r"\.(test|spec|stories|mock)\.tsx?$")
COLOR_UTILITIES = (
    "bg|text|border|ring|fill|stroke|from|via|to|shadow|outline|"
    "divide|placeholder|caret|decoration|accent"
)
# A colour is 6 or 8 digits, or a short form with a letter in it: `#889` is an
# issue reference far more often than it is a grey.
HEX = r"#(?:[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?|(?=[0-9]*[a-fA-F])[0-9a-fA-F]{3,4})\b"

RULES = {
    "raw-palette": (
        r"-(?:gray|slate|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|"
        r"cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-[0-9]+",
        "use a brand-*/surface-*/text-*/status-* token",
    ),
    "bare-white-black": (
        rf"\b(?:{COLOR_UTILITIES})-(?:white|black)\b",
        "use bg-knob (white), bg-scrim (black), text-on-* or text-text-inverse",
    ),
    "color-var": (
        rf"\b(?:{COLOR_UTILITIES})-\[var\(--color-[a-z0-9-]+\)\]",
        "drop the indirection: text-[var(--color-status-error)] is text-status-error",
    ),
    "raw-hex": (HEX, "define the colour in ui/src/theme and use its token"),
    "rgb-hsl": (
        r"\b(?:rgba?|hsla?)\([0-9]",
        "use a theme token; for an overlay, color-mix with --color-knob or --color-scrim",
    ),
    "dark-variant": (
        r"(?:^|[\s\"'`{])dark:[a-z]",
        "drop the variant; the token already has a dark value",
    ),
    "opacity-dim": (
        r"(?:^|[^-\w])opacity-(?:5|10|20|25|30|40|50|60)(?![0-9])",
        "dim the colour, not the layer: disabled:control-disabled, text-current/40",
    ),
}
STYLESHEET_RULES = ("raw-hex",)
UNDEFINED_FIX = "use the token's real name, or define its --color-* in ui/src/theme"

ADVICE = (
    (r"(?<![-\w])space-y-(1|2|3|4|6)(?![-\w.])", "stack-xs/sm/[default]/lg/xl"),
    (
        r"(?<![-\w])gap-(1|2|3|4|6)(?![-\w.])",
        "gap-tight/compact/default/comfortable/spacious",
    ),
    (r"(?<![-\w])p-(2|3|4|6|8)(?![-\w.])", "pad-xs/sm/[default]/lg/xl"),
    (
        r"(?<![-\w])mb-(1|3|4|6|8)(?![-\w.])",
        "mb-tight/heading/content/section/section-lg",
    ),
    (r"(?<![-\w])mt-(1|2|3|4|8)(?![-\w.])", "mt-tight/inline/heading/content/section"),
    (r"(?<![-\w])ml-(1|2|4|6)(?![-\w.])", "ml-tight/inline/content/spacious"),
    (r"(?<![-\w])pt-(1|3|4)(?![-\w.])", "pt-tight/heading/section"),
    (r"(?<![-\w])pb-(1|2)(?![-\w.])", "pb-tight/inline"),
    (r"(?<![-\w])px-2(?![-\w.])", "px-cell"),
    (r"(?<![-\w])pr-(8|10)(?![-\w.])", "pr-tight/icon"),
    (r"(?<![-\w])pl-5(?![-\w.])", "pl-indent"),
    (r"(?<![-\w])py-12(?![-\w.])", "py-centered"),
    (
        r"text-(2xl|xl|lg)[^\"`]*font-(semi)?bold|font-(semi)?bold[^\"`]*text-(2xl|xl|lg)",
        "heading-1/2/3",
    ),
    (r"flex items-center justify-between", "flex-between"),
    (r"flex items-center justify-center", "flex-center"),
    (
        r"\b(w|h)-(2|3|4|5|6|7|8|9|10)\b(?=[^\"`]*(?:onClick|role=\"button\"|<button|<input))",
        ".target or min-h-11, for a 44px target",
    ),
    (
        r"\bbg-(brand-primary|brand-accent|status-error|status-success)\b[^\"`]*"
        r"\btext-(white|black)\b",
        "text-on-brand/on-danger/on-success",
    ),
)


def blank_comments(text: str, *, css: bool) -> str:
    """Replace comments with their newlines, so line numbers still hold.

    `//` counts only at the start of a line or after a space: in "https://"
    it is not a comment.
    """
    text = re.sub(
        r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), text, flags=re.S
    )
    return text if css else re.sub(r"(?m)(^|\s)//.*$", r"\1", text)


def read_exclusions() -> tuple[set[tuple[str, str]], list[str]]:
    entries: set[tuple[str, str]] = set()
    problems: list[str] = []
    if not EXCLUSIONS.exists():
        return entries, problems
    known = {*RULES, "undefined-token"}
    for number, raw in enumerate(
        EXCLUSIONS.read_text(encoding="utf-8").splitlines(), 1
    ):
        entry, _, reason = raw.partition("#")
        fields = entry.split()
        if not fields:
            continue
        if len(fields) != 2 or fields[0] not in known or not reason.strip():
            problems.append(
                f"{EXCLUSIONS}:{number}: want `<rule> <path>  # <why>`: {raw.strip()}"
            )
            continue
        entries.add((fields[0], fields[1]))
    return entries, problems


def theme_problems(index: str) -> list[str]:
    problems = []
    if not re.search(
        r"@import\s+[\"']@mustardseednetworks/ui-shared/theme\.css", index
    ):
        problems.append(
            f"{SRC}/index.css does not import @mustardseednetworks/ui-shared/theme.css"
        )
    if not re.search(r"@import\s+[\"']\./theme/product-[a-z]+\.css", index):
        problems.append(f"{SRC}/index.css does not import its ./theme/product-*.css")
    return problems


def main(argv: list[str]) -> int:
    if argv not in ([], ["--advise"]):
        print("usage: check-token-discipline.py [--advise]", file=sys.stderr)
        return 2
    if not (SRC / "index.css").exists():
        print(f"::error::{SRC}/index.css not found; run from the repo root")
        return 1

    sources = {
        path.relative_to(SRC).as_posix(): blank_comments(
            path.read_text(encoding="utf-8"), css=path.suffix == ".css"
        )
        for path in sorted(SRC.rglob("*"))
        if path.suffix in (".ts", ".tsx", ".css") and not SKIPPED.search(path.name)
    }
    # Only the theme and index.css may define a token: a commented-out
    # definition, or one in a component sheet, does not make a utility exist.
    theme = "\n".join(
        text
        for name, text in sources.items()
        if name == "index.css" or (name.startswith("theme/") and name.endswith(".css"))
    )
    defined = set(re.findall(r"--color-([a-z0-9-]+)\s*:", theme))
    # A utility is a token reference when its first segment is a token family,
    # which leaves out text-sm, border-2 and the other built-ins.
    families = {name.split("-")[0] for name in defined}
    utility = re.compile(rf"\b(?:{COLOR_UTILITIES})-([a-z][a-z0-9]*(?:-[a-z0-9]+)*)")

    scanned = {
        n: t.splitlines() for n, t in sources.items() if not n.startswith("theme/")
    }

    if argv:
        for pattern, advice in ADVICE:
            hits = [
                f"{SRC}/{name}:{number}"
                for name, lines in scanned.items()
                if not name.endswith(".css")
                for number, line in enumerate(lines, 1)
                if re.search(pattern, line)
            ]
            if hits:
                print(f"{len(hits)} could use {advice}")
                print("\n".join(f"    {hit}" for hit in hits))
        return 0

    exclusions, problems = read_exclusions()
    problems += theme_problems(sources["index.css"])
    findings: dict[str, list[str]] = {}
    used: set[tuple[str, str]] = set()

    def record(rule: str, name: str, number: int, text: str) -> None:
        if (rule, name) in exclusions:
            used.add((rule, name))
        else:
            findings.setdefault(rule, []).append(f"{SRC}/{name}:{number}: {text}")

    for name, lines in scanned.items():
        stylesheet = name.endswith(".css")
        for number, line in enumerate(lines, 1):
            for rule, (pattern, _) in RULES.items():
                if (not stylesheet or rule in STYLESHEET_RULES) and re.search(
                    pattern, line
                ):
                    record(rule, name, number, line.strip()[:120])
            if stylesheet:
                continue
            for token in utility.findall(line):
                if token.split("-")[0] in families and token not in defined:
                    record("undefined-token", name, number, token)

    problems += [
        f"{EXCLUSIONS}: `{rule} {name}` matches nothing; remove it"
        for rule, name in sorted(exclusions - used)
    ]
    for problem in problems:
        print(f"::error::{problem}")
    for rule, hits in findings.items():
        fix = UNDEFINED_FIX if rule == "undefined-token" else RULES[rule][1]
        print(f"::error::{rule}: {len(hits)} — {fix}")
        print("\n".join(f"  {hit}" for hit in hits))
    if problems or findings:
        return 1
    print("✓ every UI colour comes from a theme token")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
