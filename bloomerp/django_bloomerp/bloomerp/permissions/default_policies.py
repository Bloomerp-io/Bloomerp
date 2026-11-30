"""Synchronize declarative model policies with stored access control policies."""

import hashlib
import json
from collections.abc import Iterable

from django.apps import apps
from django.db import models, transaction

from bloomerp.models.access_control.policy import Policy
from bloomerp.models.definition import BloomerpModelConfig, DefaultPolicy
from bloomerp.permissions.manager import PolicyManager, ensure_model_permissions


def _policy_hash(declaration: DefaultPolicy) -> str:
    """Return a stable digest of the declared grants requiring a rebuild."""
    grants = declaration.access_rule.model_dump(mode="json")
    if declaration.global_permissions is not None:
        grants["global_permissions"] = declaration.model_dump(
            mode="json", include={"global_permissions"},
        )["global_permissions"]
    payload = json.dumps(
        grants, sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def sync_default_policies(
    model_classes: Iterable[type[models.Model]] | None = None,
) -> dict[str, Policy]:
    """Create or update declared policies, retaining IDs and user assignments."""
    synchronized: dict[str, Policy] = {}
    models_to_scan = model_classes if model_classes is not None else apps.get_models()

    with transaction.atomic():
        for model in models_to_scan:
            config = getattr(model, "bloomerp_config", None)
            if not isinstance(config, BloomerpModelConfig):
                continue
            declarations = config.permission_settings.default_policies
            if not declarations:
                continue

            ensure_model_permissions(model)
            for declaration in declarations:
                key = f"{model._meta.label_lower}:{declaration.id}"
                if len(key) > 512:
                    raise ValueError(f"Default policy key is too long: {key}")
                digest = _policy_hash(declaration)
                existing = Policy.objects.select_for_update().filter(
                    default_policy_key=key,
                ).first()

                if existing is None:
                    policy = PolicyManager.create_policy(
                        model, declaration.access_rule,
                        global_permissions=declaration.global_permissions,
                    )
                    policy.default_policy_key = key
                    policy.default_policy_hash = digest
                    policy.system_created = True
                elif existing.default_policy_hash != digest:
                    policy = existing
                    policy.content = PolicyManager.build_content(
                        existing.content_type,
                        [declaration.access_rule],
                        declaration.global_permissions,
                    ).model_dump(mode="json")
                    policy.default_policy_hash = digest
                else:
                    policy = existing

                policy.name = declaration.name
                policy.description = declaration.description
                policy.save()
                synchronized[key] = policy

    return synchronized
