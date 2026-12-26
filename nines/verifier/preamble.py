"""Helpers injected into synthesized checkers (avoid embedding ``` literals)."""

import ast
import re

# Built with chr() so this file and injected sources never contain fence runs.
FENCE = chr(96) * 3

CHECKER_PREAMBLE = f'''
def _nines_strip_fences(text: str) -> str:
    text = (text or "").strip()
    fence = "{FENCE}"
    if fence not in text:
        return text
    parts = text.split(fence)
    body = parts[1] if len(parts) > 1 else text
    lines = body.splitlines()
    if lines and lines[0].strip() and not lines[0].lstrip().startswith(
        ("def ", "class ", "import ", "from ", "@")
    ):
        lines = lines[1:]
    return chr(10).join(lines).strip() or text
'''

_FUTURE = re.compile(r"^from __future__ import .*$", re.M)


def wrap_checker_source(source: str) -> str:
    """Prefix checker source with fence-stripping helper."""
    src = source.strip()
    if "def _nines_strip_fences" in src:
        return src
    # __future__ imports must stay above the helper.
    future = "".join(f"{line}\n" for line in _FUTURE.findall(src))
    return future + CHECKER_PREAMBLE + "\n" + _FUTURE.sub("", src)


_FENCED = re.compile(rf"^{FENCE}[^\n]*\n(.*?)(?:^{FENCE}\s*$|\Z)", re.M | re.S)


def extract_checker_source(text: str) -> str | None:
    """Pull the checker out of a model reply, with its imports and helpers."""
    blocks = [m.group(1) for m in _FENCED.finditer(text)]
    code = next((block for block in blocks if "def check" in block), text)
    if "def check" not in code:
        return None
    lines = code.splitlines()
    check_at = next(i for i, line in enumerate(lines) if "def check" in line)
    # Start at the first line from which the rest is Python, skipping any prose.
    for i in range(check_at + 1):
        source = "\n".join(lines[i:])
        try:
            first = ast.parse(source).body[0]
        except SyntaxError:
            continue
        # A one-word line such as "Checker" parses, but is prose.
        if not (isinstance(first, ast.Expr) and isinstance(first.value, ast.Name)):
            return wrap_checker_source(source)
    return wrap_checker_source("\n".join(lines[check_at:]))
