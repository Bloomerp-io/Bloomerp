"""Generate the router reference from the route types and registration signature."""

from inspect import Parameter, signature
from pathlib import Path

from bloomerp.docs_generator.developers.markdown import (
    code,
    default_label,
    table,
    type_label,
)
from bloomerp.docs_generator.docstring_examples import (
    parse_docstring_examples,
    render_docstring_examples,
)
from bloomerp.router import BloomerpRouteRegistry, RouteType


def render_route_type_documentation(
    route_type: RouteType, *, example_level: int = 3
) -> str:
    """Render a route type's guidance and tagged examples, with a short-description fallback."""
    definition = route_type.definition
    prose, examples = parse_docstring_examples(
        definition.documentation,
        source=f"RouteType.{route_type.name}.documentation",
    )
    sections = [prose or definition.description]
    if examples:
        sections.append(render_docstring_examples(examples, level=example_level))
    return "\n\n".join(sections)


def generate_router_docs() -> dict[Path, str]:
    """Return the reference for route types and the router's registration options."""
    routes = (
        (
            code(definition.id),
            definition.transport,
            code(definition.path_example) if definition.path_example else "—",
            code(definition.url_name_prefix) if definition.url_name_prefix else "—",
            "Yes" if definition.requires_model else "No",
            "Yes" if definition.requires_module else "No",
            "Yes" if definition.in_global_search else "No",
            "Yes" if definition.translatable else "No",
            definition.description,
        )
        for definition in (route_type.definition for route_type in RouteType)
    )
    parameters = signature(BloomerpRouteRegistry.register).parameters
    options = (
        (
            code(parameter.name),
            code(type_label(parameter.annotation)),
            "Required"
            if parameter.default is Parameter.empty
            else code(default_label(parameter.default)),
        )
        for parameter in parameters.values()
        if parameter.name != "self"
    )
    content = "\n\n".join(
        [
            "# Route types and registration options",
            "## Route types",
            "Use `searchable` and `translatable` on a registration to override its route type's defaults.",
            table(
                (
                    "Type",
                    "Transport",
                    "Example path",
                    "URL name prefix",
                    "Model required",
                    "Module required",
                    "Searchable by default",
                    "Translated by default",
                    "Description",
                ),
                routes,
            ),
            "## Route type details",
            *(
                f"### {code(route_type.value)}\n\n"
                + render_route_type_documentation(route_type, example_level=4)
                for route_type in RouteType
            ),
            "## Registration options",
            table(("Option", "Type", "Default"), options),
        ]
    )
    return {Path("route-types.md"): content + "\n"}
