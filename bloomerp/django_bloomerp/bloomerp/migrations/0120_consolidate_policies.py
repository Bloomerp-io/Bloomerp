"""Move the grants of each assigned policy into its own rule document."""

from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps


def consolidate_policies(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Copy grants while preserving policy identity and assignment tables."""
    policy_model = apps.get_model("bloomerp", "Policy")
    database = schema_editor.connection.alias
    policies = policy_model.objects.using(database)
    pending = []
    for policy in policies.select_related("row_policy", "field_policy").prefetch_related(
        "global_permissions", "row_policy__rules__permissions",
    ).iterator(chunk_size=200):
        content_type_id = policy.row_policy.content_type_id
        if policy.field_policy.content_type_id != content_type_id:
            raise ValueError(f"Policy {policy.pk} has row and field grants for different models.")

        permissions = list(policy.global_permissions.all())
        if any(permission.content_type_id != content_type_id for permission in permissions):
            raise ValueError(f"Policy {policy.pk} has global grants for a different model.")
        row_permissions = []
        for rule in policy.row_policy.rules.all():
            grants = list(rule.permissions.all())
            if any(permission.content_type_id != content_type_id for permission in grants):
                raise ValueError(f"Policy {policy.pk}, row rule {rule.pk} grants access to a different model.")
            if grants:
                row_permissions.append({
                    **rule.rule, "permissions": sorted(permission.codename for permission in grants),
                })

        policy.content_type_id = content_type_id
        policy.content = {
            "global_permissions": sorted(permission.codename for permission in permissions),
            "access_rules": [{
                "row_permissions": row_permissions,
                "field_permissions": policy.field_policy.rule,
            }],
        }
        pending.append(policy)
        if len(pending) == 200:
            policies.bulk_update(pending, ["content_type", "content"])
            pending.clear()
    if pending:
        policies.bulk_update(pending, ["content_type", "content"])
    if schema_editor.connection.vendor == "postgresql":
        # Flush deferred foreign-key checks before altering the same table.
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    """Replace policy child tables with validated JSON backed by a model scope."""

    dependencies = [("bloomerp", "0119_tutorial_required_access")]

    operations = [
        migrations.AddField(
            model_name="policy",
            name="content_type",
            field=models.ForeignKey(
                to="contenttypes.contenttype",
                on_delete=models.CASCADE,
                null=True,
                verbose_name="Content type",
                help_text="The model whose access this policy grants.",
            ),
        ),
        migrations.AddField(
            model_name="policy",
            name="content",
            field=models.JSONField(
                default=dict,
                verbose_name="Policy content",
                help_text="Model permissions and the row and field grants for this policy.",
            ),
        ),
        migrations.RunPython(consolidate_policies),
        migrations.AlterField(
            model_name="policy",
            name="content_type",
            field=models.ForeignKey(
                to="contenttypes.contenttype",
                on_delete=models.CASCADE,
                verbose_name="Content type",
                help_text="The model whose access this policy grants.",
            ),
        ),
        migrations.RemoveField(model_name="policy", name="row_policy"),
        migrations.RemoveField(model_name="policy", name="field_policy"),
        migrations.RemoveField(model_name="policy", name="global_permissions"),
        migrations.RemoveField(model_name="rowpolicyrule", name="permissions"),
        migrations.DeleteModel(name="RowPolicyRulePermission"),
        migrations.DeleteModel(name="RowPolicyRule"),
        migrations.DeleteModel(name="RowPolicy"),
        migrations.DeleteModel(name="FieldPolicy"),
    ]
