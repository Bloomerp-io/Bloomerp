"""Read tagged Markdown examples from Python docstrings."""

import re
import shlex
from dataclasses import dataclass
from inspect import cleandoc
from typing import Literal

ExampleKind = Literal["usage", "extension"]
EXAMPLE_MARKER = re.compile(r"^\s*<!--\s*(START|END)_BLOOMERP_EXAMPLE\b(.*?)-->\s*$")


@dataclass(frozen=True)
class DocstringExample:
    """Hold the display title, category, and authored Markdown of an example."""

    title: str
    kind: ExampleKind
    body: str


def _example_metadata(attributes: str, location: str) -> tuple[str, ExampleKind]:
    """Read and validate the two attributes allowed on an opening marker."""
    metadata: dict[str, str] = {}
    try:
        tokens = shlex.split(attributes)
    except ValueError as exc:
        raise ValueError(f"{location}: Invalid example attributes: {exc}") from exc

    for token in tokens:
        name, separator, value = token.partition("=")
        if not separator or name not in {"title", "kind"} or name in metadata:
            raise ValueError(f"{location}: Invalid or duplicate example attribute {name!r}")
        metadata[name] = value.strip()

    title = metadata.get("title", "")
    kind = metadata.get("kind")
    if not title:
        raise ValueError(f"{location}: An example needs a title")
    if kind not in ("usage", "extension"):
        raise ValueError(f"{location}: Example kind must be 'usage' or 'extension'")
    return title, kind


def parse_docstring_examples(
    docstring: str | None, *, source: str,
) -> tuple[str, tuple[DocstringExample, ...]]:
    """Separate prose and examples, reporting malformed blocks with their source."""
    prose: list[str] = []
    examples: list[DocstringExample] = []
    stack: list[tuple[int, str, ExampleKind]] = []
    lines = cleandoc(docstring or "").splitlines()
    for index, line in enumerate(lines):
        marker = EXAMPLE_MARKER.fullmatch(line)
        if marker is None:
            if not stack:
                prose.append(line)
            continue

        location = f"{source}:{index + 1}"
        action, attributes = marker.groups()
        if action == "START":
            if stack:
                raise ValueError(f"{location}: Example blocks cannot be nested")
            title, kind = _example_metadata(attributes, location)
            stack.append((index, title, kind))
            continue

        if attributes.strip():
            raise ValueError(f"{location}: Example end markers take no attributes")
        if not stack:
            raise ValueError(f"{location}: Unmatched example end marker")
        start, title, kind = stack.pop()
        body = "\n".join(lines[start + 1 : index]).strip("\n")
        if not body.strip():
            raise ValueError(f"{location}: An example needs Markdown content")
        examples.append(DocstringExample(title=title, kind=kind, body=body))

    if stack:
        start, title, _ = stack.pop()
        raise ValueError(f"{source}:{start + 1}: Unclosed example {title!r}")
    return "\n".join(prose).strip(), tuple(examples)


def render_docstring_examples(examples: tuple[DocstringExample, ...], *, level: int) -> str:
    """Render each example under its title, with a label for usage examples."""
    return "\n\n".join(
        f"{'#' * level} {example.title}\n\n"
        + ("**Usage example**\n\n" if example.kind == "usage" else "")
        + example.body
        for example in examples
    )
