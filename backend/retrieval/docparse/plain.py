"""TXT and MD. ``Parsed.text()`` gives the file back."""
from __future__ import annotations

import re

from . import MAX_BLOCKS, MAX_CHARS, Block, Parsed

_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.*?)[ \t#]*$")
_FENCE = re.compile(r" {0,3}(```|~~~)")


def parse(data: bytes, ext: str) -> Parsed:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    text = re.sub(r"\r\n?", "\n", text).strip()
    warnings = ["text_cut"] if len(text) > MAX_CHARS else []
    blocks: list[Block] = []
    heading, fence, blank = None, "", ""
    for part in text[:MAX_CHARS].split("\n\n", MAX_BLOCKS - 1) if text else []:
        if not part:            # more than one blank line: they stay, in front of the next block
            blank += "\n\n"
            continue
        kind, above, lines = "text", heading, part.strip("\n").split("\n")
        for i, line in enumerate(lines if ext == ".md" else ()):
            mark = _FENCE.match(line)
            if mark:
                fence = "" if fence == mark[1] else fence or mark[1]
            elif not fence and (title := _HEADING.match(line)) and title[1]:
                heading = title[1]
                if i == 0:      # the block starts with it, so it stands under it
                    above = heading
                    kind = "heading" if len(lines) == 1 else "text"
        blocks.append(Block(blank + part, kind, heading=above))
        blank = ""
    return Parsed("ok", blocks, {}, warnings)
