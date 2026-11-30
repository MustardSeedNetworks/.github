#!/usr/bin/env python3
"""Report opaque error handling: failures the user or the log never learns about.

A failed action must say what happened and what to do (the UI's ActionError),
and a server-side 5xx must leave a log line the request id can find. This is a
heuristic scan for the shapes that break that, reported as GitHub warning
annotations. It is report-only (exit 0) until a fleet decision turns on
--strict, and it has no suppression comment on purpose: fix the handler.

    check-actionable-errors.py [--strict] [--ui-dir ui/src] [--go-dir internal] ROOT

Rules (TypeScript and TSX under --ui-dir; tests, stories and test helpers are
skipped):

  empty-catch      `catch {}`, `catch (e) {}` or `.catch(() => {})`. A comment
                   inside does not make it handled.
  opaque-catch     a catch body that never uses the caught error and only sets
                   state to a literal (`setFailed(true)`, `setError('Failed')`)
                   or returns.
  string-err       `String(err)` or a template `${err}` of a caught error: it
                   prints `[object Object]` or a stack, never a message. A line
                   that narrows with `instanceof Error` is the fallback for a
                   non-Error throw and is not reported.
  toast-only       a catch body, `.catch(...)` callback or `onError` handler
                   (inline, or a named arrow function it points at) that does
                   nothing but raise a toast: it goes away before it is read
                   and is not next to the action.

Rules (Go under --go-dir; _test.go and vendor are skipped):

  go-5xx-unlogged  a call passing StatusInternalServerError, StatusBadGateway,
                   StatusServiceUnavailable or StatusGatewayTimeout (or a
                   literal 500/502/503/504 to a write/JSON/error/respond
                   helper) with no slog/log/logger call, `.Error(msg)` or
                   `.Warn(msg)` call, or apierr.Write/apierr.Resolve earlier in
                   the same function.

It reads source through a small lexer (comments, strings, template text and
regex literals are blanked, braces matched on what is left), not a parser, so
it can be wrong both ways. Known gaps: a log made by a helper it does not
recognise reads as unlogged; a handler that reports the error through a helper
with an unusual name reads as opaque.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

RULES = (
    "empty-catch",
    "opaque-catch",
    "string-err",
    "toast-only",
    "go-5xx-unlogged",
)

ADVICE = {
    "empty-catch": "the error is swallowed; show it with ActionError (or log it) instead of ignoring it",
    "opaque-catch": "the caught error is never used; normalise it (toApiError) and show its message and hint with ActionError",
    "string-err": "String(err) prints [object Object] or a stack; normalise the error and show its message",
    "toast-only": "a toast vanishes before it is read; show the failure inline next to the action with ActionError",
    "go-5xx-unlogged": "log the cause before writing a 5xx, or write it with apierr.Write so it is logged under the request id",
}

TS_SUFFIXES = {".ts", ".tsx"}
TS_SKIP = re.compile(r"\.(test|spec|stories)\.tsx?$|\.d\.ts$|(^|/)(test|tests|__stories__|node_modules|dist)/")
GO_SKIP = re.compile(r"_test\.go$|(^|/)(vendor|testdata|node_modules)/")

CAUGHT_NAMES = ("err", "e", "error", "ex")
TOAST_CALL = re.compile(r"(?:toast(?:\.\w+)?|showToast|addToast|notify)\s*\(")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str


def mask_ts(src: str) -> tuple[str, list[tuple[int, str]]]:
    """Blank comments, string and template text and regex literals.

    Returns the masked text, same length as `src` with newlines kept, and the
    template interpolations as (offset, expression text).
    """
    out = list(src)
    interpolations: list[tuple[int, str]] = []
    n = len(src)

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    def code(i: int, stop_on_brace: bool) -> int:
        """Scan code from i; return the index after the closing `}` when
        `stop_on_brace` (a template interpolation), or the end of input."""
        depth = 0
        last = ""  # last significant code character, to tell `/` from a regex
        while i < n:
            c = src[i]
            nxt = src[i + 1] if i + 1 < n else ""
            if c == "/" and nxt == "/":
                j = src.find("\n", i)
                j = n if j < 0 else j
                blank(i, j)
                i = j
            elif c == "/" and nxt == "*":
                j = src.find("*/", i + 2)
                j = n if j < 0 else j + 2
                blank(i, j)
                i = j
            elif c in "'\"":
                j = i + 1
                while j < n and src[j] != c and src[j] != "\n":
                    j += 2 if src[j] == "\\" else 1
                blank(i + 1, min(j, n))
                i = min(j + 1, n)
                last = c
            elif c == "`":
                i = template(i)
                last = "`"
            elif c == "/" and (last == "" or last in "(,=:[!&|?{};+-*%<>~^" or re_after_keyword(src, i)):
                j = i + 1
                in_class = False
                while j < n and src[j] != "\n":
                    if src[j] == "\\":
                        j += 2
                        continue
                    if src[j] == "[":
                        in_class = True
                    elif src[j] == "]":
                        in_class = False
                    elif src[j] == "/" and not in_class:
                        break
                    j += 1
                blank(i + 1, min(j, n))
                i = min(j + 1, n)
                last = "/"
            else:
                if c == "{":
                    depth += 1
                elif c == "}":
                    if stop_on_brace and depth == 0:
                        return i + 1
                    depth -= 1
                if not c.isspace():
                    last = c
                i += 1
        return i

    def template(i: int) -> int:
        j = i + 1
        text_start = j
        while j < n:
            c = src[j]
            if c == "\\":
                j += 2
            elif c == "`":
                blank(text_start, j)
                return j + 1
            elif c == "$" and j + 1 < n and src[j + 1] == "{":
                blank(text_start, j)
                end = code(j + 2, True)
                interpolations.append((j + 2, src[j + 2 : end - 1]))
                j = end
                text_start = j
            else:
                j += 1
        blank(text_start, n)
        return n

    code(0, False)
    return "".join(out), interpolations


def re_after_keyword(src: str, i: int) -> bool:
    return re.search(r"\b(return|typeof|case|in|of|yield|await)\s*$", src[max(0, i - 8) : i]) is not None


def line_of(starts: list[int], offset: int) -> int:
    lo, hi = 0, len(starts)
    while lo < hi:
        mid = (lo + hi) // 2
        if starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid
    return lo


def line_starts(text: str) -> list[int]:
    starts = [0]
    for m in re.finditer("\n", text):
        starts.append(m.end())
    return starts


def match_close(masked: str, open_index: int) -> int:
    """Index of the bracket closing the one at open_index, or -1."""
    pairs = {"{": "}", "(": ")", "[": "]"}
    opener = masked[open_index]
    closer = pairs[opener]
    depth = 0
    for k in range(open_index, len(masked)):
        ch = masked[k]
        if ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return k
    return -1


LITERAL_ARG = r"(?:true|false|null|undefined|(['\"`])[^'\"`$]*\1)"
BENIGN = [
    re.compile(r"set[A-Z]\w*\(\s*" + LITERAL_ARG + r"\s*\)\s*;?"),
    re.compile(r"return\s*(?:null|undefined|false|true|\[\s*\]|\{\s*\})?\s*;?"),
]

CATCH_BLOCK = re.compile(
    r"\bcatch\b\s*(?:\(\s*(?P<param>[^)]*?)\s*\))?\s*\{"
    r"|\.catch\(\s*(?:async\s*)?(?:\(\s*(?P<arrow_params>[^)]*?)\s*\)|(?P<arrow_param>[\w$]+))\s*=>\s*\{"
)


def catch_bodies(masked: str) -> list[tuple[int, str | None, str]]:
    """(offset of the keyword, caught-error name, body) for each catch block."""
    found = []
    for m in CATCH_BLOCK.finditer(masked):
        raw = m.group("param") or m.group("arrow_params") or m.group("arrow_param") or ""
        ident = re.match(r"[A-Za-z_$][\w$]*", raw.strip())
        open_index = m.end() - 1
        close = match_close(masked, open_index)
        if close < 0:
            continue
        found.append((m.start(), ident.group(0) if ident else None, masked[open_index + 1 : close]))
    return found


def strip_benign(body: str) -> tuple[str, int]:
    """Remove statements that only set a literal or return; count what went."""
    removed = 0
    for pattern in BENIGN:
        body, count = pattern.subn(" ", body)
        removed += count
    return body, removed


def only_toasts(body: str) -> bool:
    rest = body.strip()
    seen = False
    while rest:
        rest = re.sub(r"^(return\s*;?)", "", rest).strip()
        if not rest:
            break
        m = TOAST_CALL.match(rest)
        if not m:
            return False
        close = match_close(rest, m.end() - 1)
        if close < 0:
            return False
        seen = True
        rest = rest[close + 1 :].lstrip()
        if rest.startswith(";"):
            rest = rest[1:].lstrip()
    return seen


ARROW = re.compile(r"(?:async\s*)?(?:\((?P<params>[^()]*)\)|(?P<param>[A-Za-z_$][\w$]*))\s*=>\s*")


def arrow_only_toasts(masked: str, start: int) -> bool:
    """Whether the arrow function at `start` does nothing but raise a toast,
    with a block body or an expression body."""
    m = ARROW.match(masked, start)
    if not m:
        return False
    body_at = m.end()
    if body_at < len(masked) and masked[body_at] == "{":
        close = match_close(masked, body_at)
        # A literal state reset beside the toast (closing a confirm dialog)
        # does not put the failure anywhere the operator can read it.
        return close >= 0 and only_toasts(strip_benign(masked[body_at + 1 : close])[0])
    call = TOAST_CALL.match(masked, body_at)
    if not call:
        return False
    close = match_close(masked, call.end() - 1)
    return close >= 0 and re.match(r"\s*(?:[,;)}]|$)", masked[close + 1 :]) is not None


ERROR_CALLBACK = re.compile(r"\bonError\s*:\s*|\.catch\(\s*")
NAMED_HANDLER = re.compile(r"\bonError\s*:\s*(?P<name>[A-Za-z_$][\w$]*)\s*[,}\n]")


def toast_only_callbacks(masked: str) -> list[int]:
    """Offsets of `onError` handlers and expression-bodied `.catch` callbacks
    that only raise a toast. A named handler is reported once, where it is
    defined. Block-bodied `.catch` callbacks are covered by catch_bodies."""
    offsets: set[int] = set()
    for m in ERROR_CALLBACK.finditer(masked):
        at = m.end()
        if m.group(0).startswith(".catch"):
            arrow = ARROW.match(masked, at)
            if not arrow or masked[arrow.end() : arrow.end() + 1] == "{":
                continue
        if arrow_only_toasts(masked, at):
            offsets.add(m.start())
    for m in NAMED_HANDLER.finditer(masked):
        name = re.escape(m.group("name"))
        definition = re.search(rf"\b(?:const|let)\s+{name}\s*=\s*", masked)
        if definition and arrow_only_toasts(masked, definition.end()):
            offsets.add(definition.start())
    return sorted(offsets)


def scan_ts(path: str, src: str) -> list[Finding]:
    masked, interpolations = mask_ts(src)
    starts = line_starts(src)
    findings: list[Finding] = []

    for offset, name, body in catch_bodies(masked):
        line = line_of(starts, offset)
        if body.strip() == "":
            findings.append(Finding(path, line, "empty-catch"))
        elif only_toasts(body):
            findings.append(Finding(path, line, "toast-only"))
        elif not (name and re.search(rf"(?<![\w$.]){re.escape(name)}(?![\w$])", body)):
            rest, removed = strip_benign(body)
            if removed and rest.strip() == "":
                findings.append(Finding(path, line, "opaque-catch"))

    for offset in toast_only_callbacks(masked):
        findings.append(Finding(path, line_of(starts, offset), "toast-only"))

    for m in re.finditer(r"\.catch\(\s*(?:async\s*)?\(\s*[\w$]*\s*\)\s*=>\s*(?:undefined|null|void 0)\s*\)", masked):
        findings.append(Finding(path, line_of(starts, m.start()), "empty-catch"))

    names = "|".join(CAUGHT_NAMES)
    lines = masked.split("\n")

    def narrowed(line: int) -> bool:
        """`err instanceof Error ? err.message : String(err)`: the message is
        used and String is only the fallback for a non-Error throw."""
        return "instanceof Error" in lines[line - 1]

    for m in re.finditer(rf"(?<![\w$.])String\(\s*(?:{names})\s*\)", masked):
        line = line_of(starts, m.start())
        if not narrowed(line):
            findings.append(Finding(path, line, "string-err"))
    for offset, expr in interpolations:
        line = line_of(starts, offset)
        if expr.strip() in CAUGHT_NAMES and not narrowed(line):
            findings.append(Finding(path, line, "string-err"))
    return findings


def mask_go(src: str) -> str:
    out = list(src)
    n = len(src)
    i = 0

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c == "`":
            j = src.find("`", i + 1)
            j = n - 1 if j < 0 else j
            blank(i + 1, j)
            i = j + 1
        elif c in "\"'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            blank(i + 1, min(j, n))
            i = min(j + 1, n)
        else:
            i += 1
    return "".join(out)


def go_functions(masked: str) -> list[tuple[int, int]]:
    """(body start, body end) of every function declaration and literal.

    gofmt style is assumed: a literal is `func(`, a method is `func (`. A
    signature with no body on its line (a func type, an interface method) is
    skipped.
    """
    spans = []
    for m in re.finditer(r"\bfunc\b", masked):
        i = m.end()
        groups_needed = 2 if re.match(r"\s+\(", masked[i:]) else 1
        groups = 0
        depth = 0
        k = i
        body = -1
        while k < len(masked):
            ch = masked[k]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    groups += 1
            elif depth == 0 and groups >= groups_needed:
                if ch == "{":
                    if re.search(r"(struct|interface)\s*$", masked[i:k]):
                        k = match_close(masked, k)
                        if k < 0:
                            break
                    else:
                        body = k
                        break
                elif ch in "\n;)}=,":
                    break
            k += 1
        if body >= 0:
            close = match_close(masked, body)
            if close >= 0:
                spans.append((body, close))
    return spans


STATUS_CALL = re.compile(
    r"[\w.]+\((?:[^()]|\([^()]*\))*?\b(?:http\.)?Status(?:InternalServerError|BadGateway|ServiceUnavailable|GatewayTimeout)\b"
    r"|\b(?:\w*[Ww]rite\w*|\w*JSON\w*|\w*Error\w*|\w*[Rr]espond\w*)\((?:[^()]|\([^()]*\))*?\b(?:500|502|503|504)\b"
)
LOGGED = re.compile(
    r"\bslog\.|\blog\.|\blogger\.|\bapierr\.(?:Write|Resolve)\b"
    r"|(?<!http)\.(?:Error|Warn)(?:Context)?\(\s*[^\s)]"
)


def scan_go(path: str, src: str) -> list[Finding]:
    masked = mask_go(src)
    starts = line_starts(src)
    spans = go_functions(masked)
    findings = []
    seen_lines: set[int] = set()
    for m in STATUS_CALL.finditer(masked):
        containing = [s for s in spans if s[0] < m.start() < s[1]]
        if not containing:
            continue
        body_start, _ = max(containing, key=lambda s: s[0])
        line = line_of(starts, m.start())
        if line in seen_lines:
            continue
        line_end = masked.find("\n", m.start())
        line_end = len(masked) if line_end < 0 else line_end
        if not LOGGED.search(masked[body_start:line_end]):
            seen_lines.add(line)
            findings.append(Finding(path, line, "go-5xx-unlogged"))
    return findings


def walk(base: Path, root: Path, suffixes: set[str], skip: re.Pattern[str]):
    if not base.is_dir():
        print(f"actionable-errors: {base} is not a directory, skipping", file=sys.stderr)
        return
    for file in sorted(base.rglob("*")):
        rel = file.relative_to(root).as_posix()
        if file.is_file() and file.suffix in suffixes and not skip.search(rel):
            yield rel, file


def annotation_escape(text: str) -> str:
    return (
        text.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def run(root: Path, ui_dir: str, go_dir: str) -> list[Finding]:
    findings: list[Finding] = []
    for rel, file in walk(root / ui_dir, root, TS_SUFFIXES, TS_SKIP):
        findings += scan_ts(rel, file.read_text(encoding="utf-8", errors="replace"))
    for rel, file in walk(root / go_dir, root, {".go"}, GO_SKIP):
        findings += scan_go(rel, file.read_text(encoding="utf-8", errors="replace"))
    return sorted(findings, key=lambda f: (f.path, f.line, f.rule))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Report opaque error handling.")
    parser.add_argument("root", type=Path, help="repository root")
    parser.add_argument("--ui-dir", default="ui/src", help="TypeScript source, relative to ROOT")
    parser.add_argument("--go-dir", default="internal", help="Go source, relative to ROOT")
    parser.add_argument("--strict", action="store_true", help="exit 1 when anything is found")
    args = parser.parse_args(argv)

    findings = run(args.root, args.ui_dir, args.go_dir)
    for f in findings:
        print(f"::warning file={annotation_escape(f.path)},line={f.line}::{f.rule}: {ADVICE[f.rule]}")
    counts = ", ".join(f"{rule}={sum(f.rule == rule for f in findings)}" for rule in RULES)
    print(f"actionable-errors: {len(findings)} findings ({counts})")
    return 1 if findings and args.strict else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
