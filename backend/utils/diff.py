"""Read added lines, with their real line numbers, out of a unified diff."""
import re
from typing import Iterator, Tuple

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def added_lines(patch: str) -> Iterator[Tuple[int, str]]:
    """Yield ``(line number in the new file, text)`` for every added line.

    Splits on "\\n" only: ``str.splitlines`` also breaks on form feeds and other
    characters, which would let part of an added line lose its "+" and go unscanned.
    """
    line_no = 1
    for raw in (patch or "").split("\n"):
        hunk = _HUNK_RE.match(raw)
        if hunk:
            line_no = int(hunk.group(1))
        elif raw.startswith("+"):
            yield line_no, raw[1:]
            line_no += 1
        elif not raw.startswith(("-", "\\")):
            line_no += 1
