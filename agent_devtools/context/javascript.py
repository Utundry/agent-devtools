"""Lexical JavaScript boundaries for navigation. No JS execution or external parser."""
from __future__ import annotations

import re

_WORD = re.compile(r"[\w$]+")
_REGEX_AFTER = {"", "return", "throw", "case", "yield", "typeof", "void", "delete", "await",
                "=", "(", "[", "{", ":", ",", ";", "!", "?", "&", "|", ">", "~"}
_FUNCTION = re.compile(r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(")
_ARROW = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\(|[\w$]+\s*=>)")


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
    """Return masked lines, block arrows and closing lines for balanced function bodies."""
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

    ends, arrows = {}, {}
    offset = 0
    for number, row in enumerate(code, 1):
        arrow = _ARROW.match(row)
        match = arrow or _FUNCTION.search(row)
        if match:
            start = offset + match.end()
            params = row[match.end() - 1] == "("
            if not params or start - 1 in pairs:
                if params:
                    start = pairs[start - 1][0] + 1
                pattern = r"\s*=>\s*\{" if arrow and params else r"\s*\{"
                body = re.compile(pattern).match(text, start)
                if body and body.end() - 1 in pairs:
                    ends[number] = pairs[body.end() - 1][1]
                    if arrow:
                        arrows[number] = match[1]
        offset += len(row) + 1
    return code, arrows, ends
