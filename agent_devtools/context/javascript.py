"""Lexical JavaScript boundaries for navigation. No JS execution or external parser."""
from __future__ import annotations

import re
from dataclasses import dataclass

_WORD = re.compile(r"[\w$]+")
_REGEX_AFTER = {"", "return", "throw", "case", "yield", "typeof", "void", "delete", "await",
                "=", "(", "[", "{", ":", ",", ";", "!", "?", "&", "|", ">", "~"}
_DECLARATION = re.compile(
    r"(?<![\w$])(?:export\s+(?:default\s+)?)?"
    r"(?:(?:async\s+)?function(?![\w$])\s*\*?\s*(?P<function>[A-Za-z_$][\w$]*)\s*\("
    r"|(?:const|let|var)\s+(?P<arrow>[A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\(|[\w$]+\s*=>))"
)


@dataclass(frozen=True)
class FunctionSpan:
    name: str
    start_column: int
    end_line: int
    end_column: int


def _code(lines):
    """Mask literal/comment contents, preserving columns and template expression nesting."""
    mode = ""
    previous = ""
    interpolations = []
    for line in lines:
        masked = [" "] * len(line)
        i = 0
        while i < len(line):
            ch = line[i]
            if mode == "comment":
                end = line.find("*/", i)
                if end < 0:
                    break
                mode = ""
                i = end + 2
                continue
            if mode:
                if ch == "\\":
                    i += 2
                    continue
                if mode == "`" and line.startswith("${", i):
                    interpolations.append(0)
                    mode, previous = "", "{"
                    i += 2
                    continue
                if mode == "/" and ch == "[":
                    mode = "]"
                elif mode == "]" and ch == "]":
                    mode = "/"
                elif ch == mode:
                    mode, previous = "", "literal"
                i += 1
                continue
            if line.startswith("//", i):
                break
            if line.startswith("/*", i):
                mode = "comment"
                i += 2
                continue
            if ch in "'\"`" or (ch == "/" and previous in _REGEX_AFTER):
                mode = ch
                i += 1
                continue
            if interpolations:
                if ch == "}" and not interpolations[-1]:
                    interpolations.pop()
                    mode = "`"
                    i += 1
                    continue
                interpolations[-1] += (ch == "{") - (ch == "}")
            word = _WORD.match(line, i)
            end = word.end() if word else i + 1
            if not ch.isspace():
                previous = line[i:end]
                if not interpolations:
                    masked[i:end] = previous
            i = end
        if mode in ("/", "]"):
            mode = ""
        yield "".join(masked)


def boundaries(lines):
    """Find balanced blocks in masked code. Columns are zero-based, end exclusive."""
    code = list(_code(lines))
    text = "\n".join(code)
    pairs = {}
    stack = []
    line = 1
    for pos, char in enumerate(text):
        if char == "\n":
            line += 1
        elif char in "({":
            stack.append((char, pos))
        elif char in ")}" and stack:
            opener, start = stack.pop()
            if (opener, char) in (("(", ")"), ("{", "}")):
                pairs[start] = (pos, line)
            else:
                stack.clear()

    spans = {}
    offsets = []
    offset = 0
    for row in code:
        offsets.append(offset)
        offset += len(row) + 1
    for number, row in enumerate(code, 1):
        indent = len(lines[number - 1]) - len(lines[number - 1].lstrip())
        for match in _DECLARATION.finditer(row):
            start = offsets[number - 1] + match.end()
            params = row[match.end() - 1] == "("
            if params:
                if start - 1 not in pairs:
                    continue
                start = pairs[start - 1][0] + 1
            pattern = r"\s*=>\s*\{" if match["arrow"] and params else r"\s*\{"
            body = re.compile(pattern).match(text, start)
            if not body or body.end() - 1 not in pairs:
                continue
            close, last = pairs[body.end() - 1]
            end = close - offsets[last - 1] + 1
            if lines[last - 1][end:end + 1] == ";":
                end += 1
            col = match.start()
            if col == indent:
                col = 0
            spans.setdefault(number, []).append(FunctionSpan(
                match["function"] or match["arrow"], col, last, end))
    return code, spans
