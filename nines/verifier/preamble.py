"""Helpers injected into synthesized checkers (avoid embedding ``` literals)."""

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


def wrap_checker_source(source: str) -> str:
    """Prefix checker source with fence-stripping helper."""
    src = source.strip()
    if "def _nines_strip_fences" in src:
        return src
    return CHECKER_PREAMBLE + "\n" + src


_FENCED = re.compile(rf"^{FENCE}[^\n]*\n(.*?)(?:^{FENCE}\s*$|\Z)", re.M | re.S)
_CODE_START = re.compile(
    r"^(?:import [\w., ]+$|from \S+ import |def |class |@|[A-Za-z_]\w* = )", re.M
)


def extract_checker_source(text: str) -> str | None:
    """Pull the checker out of a model reply, with its imports and helpers."""
    blocks = [m.group(1) for m in _FENCED.finditer(text)]
    code = next((block for block in blocks if "def check" in block), text)
    if "def check" not in code:
        return None
    start = _CODE_START.search(code)
    return wrap_checker_source(code[start.start() if start else 0 :])
