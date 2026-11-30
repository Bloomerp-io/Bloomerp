"""Generate the router reference from the route types and registration signature."""

from inspect import Parameter, signature
from pathlib import Path

from bloomerp.docs_generator.developers.markdown import (
    code,
    default_label,
    table,
    type_label,
)
from bloomerp.router import BloomerpRouteRegistry, RouteType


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
            "## Registration options",
            table(("Option", "Type", "Default"), options),
        ]
    )
    return {Path("route-types.md"): content + "\n"}
