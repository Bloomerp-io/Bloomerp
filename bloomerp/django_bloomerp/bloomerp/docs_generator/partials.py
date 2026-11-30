"""Update named sections in hand-written Markdown pages."""

import re
from collections.abc import Mapping


MARKER = re.compile(
    r"^<!-- (BEGIN|END) GENERATED: ([\w:-]+) -->[ \t]*(?:\r?\n|$)",
    re.MULTILINE,
)


def replace_generated_sections(document: str, sections: Mapping[str, str]) -> str:
    """Replace supported sections while preserving the markers and authored text."""
    pieces: list[str] = []
    offset = 0
    opened: re.Match[str] | None = None
    seen: set[str] = set()
    for marker in MARKER.finditer(document):
        action, name = marker.groups()
        if action == "BEGIN":
            if opened is not None or name in seen:
                raise ValueError(f"Unexpected generated section start: {name}")
            opened = marker
            seen.add(name)
            continue
        if opened is None or opened[2] != name:
            raise ValueError(f"Unmatched generated section end: {name}")
        if name in sections:
            newline = "\r\n" if opened[0].endswith("\r\n") else "\n"
            pieces.append(document[offset : opened.end()])
            pieces.append(newline.join(sections[name].splitlines()) + newline)
            offset = marker.start()
        opened = None
    if opened is not None:
        raise ValueError(f"Unclosed generated section: {opened[2]}")
    pieces.append(document[offset:])
    return "".join(pieces)
