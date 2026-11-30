"""Generate view references and index introductions from the router."""

from collections.abc import Callable
from functools import cache
from inspect import getsourcelines, isclass, unwrap
from pathlib import Path

from bloomerp.docs_generator.developers.markdown import code, table
from bloomerp.docs_generator.docstring_examples import (
    parse_docstring_examples,
    render_docstring_examples,
)
from bloomerp.router import BloomerpRoute, RouteType, router

type ViewRouteTypes = RouteType | tuple[RouteType, ...]


def _route_types(route_type: ViewRouteTypes) -> tuple[RouteType, ...]:
    """Return the selected route types in declaration order without duplicates."""
    return (
        (route_type,)
        if isinstance(route_type, RouteType)
        else tuple(dict.fromkeys(route_type))
    )


def generate_views_docs_index_text(route_type: ViewRouteTypes) -> str:
    """Describe the selected route types using their documentation or description."""
    sections = []
    for kind in _route_types(route_type):
        definition = kind.definition
        prose, examples = parse_docstring_examples(
            definition.documentation,
            source=f"RouteType.{kind.name}.documentation",
        )
        sections.append(prose or definition.description)
        if examples:
            sections.append(render_docstring_examples(examples, level=3))
    return "\n\n".join(sections)


def _source_view(view: Callable[..., object]) -> Callable[..., object]:
    """Resolve wrappers and generated subclasses to the implementation developers can extend."""
    implementation = unwrap(view)
    implementation = getattr(implementation, "view_class", implementation)
    if isclass(implementation):
        for candidate in implementation.__mro__:
            try:
                getsourcelines(candidate)
            except (OSError, TypeError):
                continue
            return candidate
    return implementation


def _route_order(route: BloomerpRoute) -> tuple[str, str]:
    """Choose a stable representative when several URLs reuse a view."""
    return route.url_name, route.path or ""


def generate_views_docs(route_type: ViewRouteTypes) -> dict[Path, str]:
    """Describe each built-in view once across the selected route types."""
    source_view = cache(_source_view)
    views: dict[str, tuple[Callable[..., object], list[BloomerpRoute]]] = {}
    for kind in _route_types(route_type):
        for route in router.get_routes_by_type(kind):
            if route.owner_app_label != "bloomerp":
                continue
            if route.is_component and kind is not RouteType.COMPONENT:
                continue
            view = source_view(route.view)
            qualified_name = f"{view.__module__}.{view.__qualname__}"
            views.setdefault(qualified_name, (view, []))[1].append(route)

    sections = ["# Built-in views"]
    if not views:
        sections.append(
            "No built-in views are registered for the selected route types."
        )
    for qualified_name, (view, routes) in sorted(views.items()):
        examples_by_type: dict[RouteType, BloomerpRoute] = {}
        for route in sorted(routes, key=_route_order):
            examples_by_type.setdefault(RouteType(route.route_type), route)
        representative = next(iter(examples_by_type.values()))
        sections.extend((f"## {view.__name__}", code(qualified_name)))
        prose, examples = parse_docstring_examples(view.__doc__, source=qualified_name)
        description = (
            representative.localized_description
            if representative.description_message
            else ""
        )
        if description and description != prose:
            sections.append(description)
        if prose:
            sections.append(prose)
        template = getattr(view, "template_name", None)
        if isinstance(template, str) and template:
            sections.append(f"**Template** {code(template)}")

        if len(routes) > len(examples_by_type):
            sections.append(
                f"This view is registered on {len(routes)} routes. The table shows one example per route type."
            )
        sections.append(
            table(
                ("Route type", "URL pattern", "Reverse name", "Model", "Module"),
                (
                    (
                        code(kind.value),
                        code(route.re_path or route.path)
                        if route.re_path or route.path
                        else "—",
                        code(route.url_name),
                        code(route.model._meta.label_lower) if route.model else "—",
                        code(route.module.full_id or route.module.id)
                        if route.module
                        else "—",
                    )
                    for kind, route in examples_by_type.items()
                ),
            )
        )
        if examples:
            sections.append(render_docstring_examples(examples, level=3))
    return {Path("builtins.md"): "\n\n".join(sections) + "\n"}
