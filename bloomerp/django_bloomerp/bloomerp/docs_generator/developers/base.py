"""Declare the folders that make up the developer documentation."""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from urllib.parse import quote

from bloomerp.actions.registry import DATAVIEW_ACTION_REGISTRY, OBJECT_ACTION_REGISTRY
from bloomerp.agents.artifacts.registry import AI_ARTIFACT_REGISTRY
from bloomerp.agents.providers.registry import AI_PROVIDER_REGISTRY
from bloomerp.automation.registry import WORKFLOW_NODE_REGISTRY
from bloomerp.communication.builtins.emails.registry import EMAIL_PROVIDER_REGISTRY
from bloomerp.communication.builtins.instant_messaging.registry import (
    IM_PROVIDER_REGISTRY,
)
from bloomerp.communication.builtins.voip.registry import VOIP_PROVIDER_REGISTRY
from bloomerp.communication.inbox_sources import INBOX_SOURCE_REGISTRY
from bloomerp.communication.registry import INBOX_FOLDER_REGISTRY
from bloomerp.dataviews.registry import DATAVIEW_REGISTRY
from bloomerp.docs_generator.developers.builtin_models_docs import (
    generate_builtin_models_docs,
)
from bloomerp.docs_generator.developers.registry_docs import generate_registry_docs
from bloomerp.docs_generator.developers.router_docs import generate_router_docs
from bloomerp.docs_generator.developers.views_docs import (
    ViewRouteTypes,
    generate_views_docs,
    generate_views_docs_index_text,
)
from bloomerp.docs_generator.partials import replace_generated_sections
from bloomerp.field_types.registry import FIELD_TYPE_REGISTRY
from bloomerp.form_behaviors.registry import ACTION_REGISTRY
from bloomerp.integrations.registry import INTEGRATION_REGISTRY
from bloomerp.lookups.registry import LOOKUP_REGISTRY
from bloomerp.modules.definition import MODULE_REGISTRY
from bloomerp.router import RouteType
from bloomerp.utils.registry import BaseRegistry, RegistryDefinition
from bloomerp.workspaces.registry import TILE_TYPE_REGISTRY

DOCS_ROOT = Path(__file__).resolve().parents[5] / "docs" / "developers"
INDEX_SECTION = "topic-index"
INDEX_BEGIN = f"<!-- BEGIN GENERATED: {INDEX_SECTION} -->"
INDEX_END = f"<!-- END GENERATED: {INDEX_SECTION} -->"
WORKFLOW_NODE_HEADINGS = {
    "TRIGGER": "Triggers",
    "ACTION": "Actions",
    "FLOW": "Flow nodes",
}


@dataclass
class BloomerpDocsFolder:
    """Declare a documentation folder and how its files are managed.

    `functionality` names the folder on disk and `title` names it in the
    documentation. `children` declare the folders nested inside it.
    Use "." for the documentation root itself.

    Every folder has an index.md with a generated section and an optional
    tagged manual section preserved during sync. `allow_manual` allows extra
    hand-written files in this folder. When false, sync removes files outside
    the generated output and the index. The rule applies to this folder's
    own files, and each declared child folder has its own policy.

    `auto_generator` returns Markdown files keyed by filename.
    `index_text_generator` returns Markdown shown before the index links.
    Both callables receive `generator_kwargs`.
    """

    functionality: str
    title: str
    children: tuple["BloomerpDocsFolder", ...] = ()
    auto_generator: Callable[..., Mapping[Path, str]] | None = None
    index_text_generator: Callable[..., str] | None = None
    generator_kwargs: dict[str, object] = field(default_factory=dict)
    allow_manual: bool = True


def iter_docs_folders(
    folder: BloomerpDocsFolder,
    parent: Path = Path("."),
) -> Iterator[tuple[Path, BloomerpDocsFolder]]:
    """Walk the declared folders and derive each path relative to the docs root."""
    path = parent / folder.functionality
    yield path, folder
    for child in folder.children:
        yield from iter_docs_folders(child, path)


def doc_target(root: Path, path: Path) -> Path:
    """Resolve a managed path inside the docs root without traversing symlinks."""
    target = root / path
    if (
        not target.is_relative_to(root)
        or target.resolve() != target
        or target.is_symlink()
    ):
        raise ValueError(f"Unsafe documentation path: {target}")
    return target


def write_doc_page(target: Path, content: str) -> None:
    """Write a Markdown page atomically and retain existing file permissions."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as directory:
        temporary = Path(directory) / target.name
        temporary.write_bytes(content.encode("utf-8"))
        if target.exists():
            temporary.chmod(S_IMODE(target.stat().st_mode))
        temporary.replace(target)


def generate_index(
    folder: BloomerpDocsFolder,
    *,
    folder_path: Path | None = None,
    docs_root: Path = DOCS_ROOT,
    page_titles: Mapping[Path, str] | None = None,
    write: bool = True,
) -> str:
    """Preserve authored text and include a browse heading only when there are links."""
    root = docs_root.resolve()
    path = Path(folder.functionality) if folder_path is None else folder_path
    index_path = path / "index.md"
    target = doc_target(root, index_path)
    current = target.read_bytes().decode("utf-8") if target.exists() else ""
    newline = "\r\n" if "\r\n" in current else "\n"
    heading = f"# {folder.title}"
    if current.startswith("# "):
        first_line, separator, remainder = current.partition("\n")
        if separator and first_line.endswith("\r"):
            separator = "\r\n"
        source = heading + separator + remainder
    elif current:
        source = heading + newline * 2 + current
    else:
        source = f"{heading}\n\n<!-- BEGIN MANUAL -->\n<!-- END MANUAL -->\n"
    if not any(line.rstrip() == INDEX_BEGIN for line in source.splitlines()):
        source = (
            source.rstrip("\r\n")
            + newline * 2
            + newline.join((INDEX_BEGIN, INDEX_END, ""))
        )

    if page_titles is None:
        page_titles = {
            page.relative_to(root): markdown_title(
                page, page.read_text(encoding="utf-8")
            )
            for page in (*target.parent.glob("*.md"), *target.parent.glob("*/index.md"))
            if page.is_file() and not page.is_symlink() and page.resolve() == page
        }
    links = [
        (title, quote(page.relative_to(path).as_posix()))
        for page, title in page_titles.items()
        if page != index_path
        and (
            page.parent == path
            or page.name == "index.md"
            and page.parent.parent == path
        )
    ]
    sections = []
    if folder.index_text_generator is not None:
        introduction = folder.index_text_generator(**folder.generator_kwargs).strip()
        if introduction:
            sections.append(introduction)
    if links:
        entries = "\n".join(f"- [{title}]({url})" for title, url in sorted(links))
        sections.append(f"## Browse this section\n\n{entries}")
    try:
        content = replace_generated_sections(source, {INDEX_SECTION: "\n\n".join(sections)})
    except ValueError as error:
        raise ValueError(f"{index_path.as_posix()}: {error}") from error
    if write and content != current:
        write_doc_page(target, content)
    return content


def markdown_title(path: Path, content: str) -> str:
    """Use the Markdown page heading as its navigation label when present."""
    return next(
        (
            line[2:].strip()
            for line in content.splitlines()
            if line.startswith("# ") and line[2:].strip()
        ),
        path.stem.replace("-", " ").title(),
    )


def registry_folder[DefinitionT: RegistryDefinition](
    functionality: str,
    title: str,
    registry: BaseRegistry[DefinitionT],
    *,
    allow_manual: bool = False,
    group_by: Callable[[DefinitionT], str] | None = None,
) -> BloomerpDocsFolder:
    """Declare a registry reference and optionally group its entries under headings."""
    return BloomerpDocsFolder(
        functionality=functionality,
        title=title,
        auto_generator=generate_registry_docs,
        generator_kwargs={"registry": registry, "group_by": group_by},
        allow_manual=allow_manual,
    )


def views_folder(
    functionality: str,
    title: str,
    route_type: ViewRouteTypes,
) -> BloomerpDocsFolder:
    """Declare a view catalog and introduction for the same route selection."""
    return BloomerpDocsFolder(
        functionality=functionality,
        title=title,
        auto_generator=generate_views_docs,
        index_text_generator=generate_views_docs_index_text,
        generator_kwargs={"route_type": route_type},
    )


docs = BloomerpDocsFolder(
    functionality=".",
    title="Developer documentation",
    children=(
        BloomerpDocsFolder("access", "Access"),
        BloomerpDocsFolder(
            "agent",
            "Agent",
            children=(
                registry_folder("artifacts", "Artifacts", AI_ARTIFACT_REGISTRY),
                registry_folder("providers", "Providers", AI_PROVIDER_REGISTRY),
            ),
        ),
        BloomerpDocsFolder(
            "api",
            "API",
            children=(
                views_folder(
                    "api-views",
                    "API views",
                    (RouteType.API, RouteType.API_MODEL, RouteType.API_DETAIL),
                ),
            ),
        ),
        registry_folder(
            "automation",
            "Automation",
            WORKFLOW_NODE_REGISTRY,
            allow_manual=True,
            group_by=lambda node: WORKFLOW_NODE_HEADINGS[node.type],
        ),
        BloomerpDocsFolder("cli", "CLI"),
        BloomerpDocsFolder(
            "communication",
            "Communication",
            children=(
                BloomerpDocsFolder(
                    "inbox",
                    "Inbox",
                    children=(
                        registry_folder("folders", "Folders", INBOX_FOLDER_REGISTRY),
                        registry_folder("sources", "Sources", INBOX_SOURCE_REGISTRY),
                    ),
                ),
                BloomerpDocsFolder(
                    "providers",
                    "Providers",
                    children=(
                        registry_folder("email", "Email", EMAIL_PROVIDER_REGISTRY),
                        registry_folder(
                            "instant-messaging",
                            "Instant Messaging",
                            IM_PROVIDER_REGISTRY,
                        ),
                        registry_folder("voip", "VoIP", VOIP_PROVIDER_REGISTRY),
                    ),
                ),
            ),
        ),
        BloomerpDocsFolder("components", "Components"),
        BloomerpDocsFolder(
            "configuration",
            "Configuration",
            children=(registry_folder("modules", "Modules", MODULE_REGISTRY),),
        ),
        BloomerpDocsFolder("cotton", "Cotton"),
        registry_folder("dataviews", "Dataviews", DATAVIEW_REGISTRY, allow_manual=True),
        BloomerpDocsFolder(
            "fields",
            "Fields",
            children=(
                registry_folder("lookups", "Lookups", LOOKUP_REGISTRY),
                registry_folder("types", "Types", FIELD_TYPE_REGISTRY),
            ),
        ),
        registry_folder("integrations", "Integrations", INTEGRATION_REGISTRY),
        BloomerpDocsFolder("mcp", "MCP"),
        BloomerpDocsFolder(
            "models",
            "Models",
            children=(
                BloomerpDocsFolder(
                    "actions",
                    "Actions",
                    children=(
                        registry_folder(
                            "dataview", "Dataview", DATAVIEW_ACTION_REGISTRY
                        ),
                        registry_folder("object", "Object", OBJECT_ACTION_REGISTRY),
                    ),
                ),
                BloomerpDocsFolder(
                    "builtins",
                    "Built-in models",
                    auto_generator=generate_builtin_models_docs,
                    allow_manual=False,
                ),
                registry_folder(
                    "form-behavior", "Form Behavior", ACTION_REGISTRY, allow_manual=True
                ),
            ),
        ),
        BloomerpDocsFolder("testing", "Testing"),
        BloomerpDocsFolder(
            "views",
            "Views",
            children=(
                BloomerpDocsFolder(
                    "router", "Router", auto_generator=generate_router_docs
                ),
                views_folder("detail-views", "Detail views", RouteType.DETAIL),
                views_folder("model-views", "Model views", RouteType.MODEL),
                views_folder("module-views", "Module views", RouteType.MODULE),
                views_folder("app-views", "App views", RouteType.APP),
            ),
        ),
        BloomerpDocsFolder(
            "workspaces",
            "Workspaces",
            children=(registry_folder("tiles", "Tiles", TILE_TYPE_REGISTRY),),
        ),
        BloomerpDocsFolder("reader", "Reader")
    ),
)
