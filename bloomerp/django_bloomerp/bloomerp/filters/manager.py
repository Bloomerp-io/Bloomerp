"""Orchestrate user filtering on a caller-supplied queryset.

Typed filters are executable; raw query-parameter parsing remains a draft.
"""
from __future__ import annotations
from collections.abc import Callable, Mapping
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Model, QuerySet
from django.http import QueryDict

from bloomerp.filters.compiler import compile_filters
from bloomerp.filters.definition import Filters
from bloomerp.filters.parser import NON_FILTER_PARAMETERS, parse_filters, parse_shorthand_filters
from bloomerp.filters.resolver import FilterFieldResolver
from bloomerp.lookups.definition import CompiledLookup


class ModelFilterManager:
    """Narrow an existing queryset without requiring a user.

    The caller supplies an authorized queryset when row permissions apply.
    Permission validation of filter dependencies belongs to the caller too.
    No permissions are inferred or checked by this manager.
    """

    def __init__(self, model: type[Model]):
        self.model = model

    def filter(
        self,
        args: Mapping[str, Any] | QueryDict,
        queryset: QuerySet,
    ) -> QuerySet:
        """Parse raw parameters, compile groups with AND, and narrow queryset.

        Example:
            ModelFilterManager(Order).filter(
                request.GET,
                queryset=authorized_orders,
            )

        No model.objects.all() fallback: preserve the caller's row restrictions.
        Parsing and compilation errors propagate to the request/policy adapter.
        """
        filters = parse_filters(args, model=self.model)
        return self.apply(filters, queryset=queryset)

    def screen_optional_shorthand(
        self,
        query: QueryDict,
        queryset: QuerySet,
        authorize: Callable[[Filters], None],
    ) -> tuple[QueryDict, tuple[str, ...]]:
        """Keep valid URL shorthand; leave structured filters and reserved controls untouched.

        Only use this for optional display filters on an already authorized queryset.
        Execution requests and required scopes must use the strict parser.
        """
        accepted = query.copy()
        rejected: list[str] = []
        resolver = FilterFieldResolver.for_model(self.model)
        for key, values in query.lists():
            if key == "filter" or key in NON_FILTER_PARAMETERS:
                continue
            kept: list[str] = []
            for value in values:
                try:
                    candidate = parse_shorthand_filters({key: value}, resolver=resolver)
                    authorize(candidate)
                    self.apply(candidate, queryset)
                except (ValidationError, PermissionDenied):
                    continue
                kept.append(value)
            if kept:
                accepted.setlist(key, kept)
            else:
                accepted.pop(key, None)
                rejected.append(key)
        return accepted, tuple(rejected)

    def apply(self, filters: Filters, queryset: QuerySet) -> QuerySet:
        """Compile already parsed filters with implicit AND between groups.

        Callers can parse parameters and validate filter permissions before
        passing the same filters here. An empty list leaves queryset unchanged.
        """
        if queryset.model is not self.model:
            raise ValueError("Queryset model does not match the filter manager")

        if not filters:
            return queryset

        compiled = compile_filters(
            filters,
            model=self.model,
            connector="AND",
        )
        return self._apply(queryset, compiled)

    @staticmethod
    def _apply(queryset: QuerySet, compiled: CompiledLookup) -> QuerySet:
        """Attach annotations, apply the positional Q predicate, then distinct.

        Must operate on the supplied queryset throughout and avoid colliding
        with its existing annotations. No query is evaluated by this method.
        """
        queryset = queryset.annotate(**compiled.annotations) if compiled.annotations else queryset
        queryset = queryset.filter(compiled.predicate)
        return queryset.distinct() if compiled.distinct else queryset
