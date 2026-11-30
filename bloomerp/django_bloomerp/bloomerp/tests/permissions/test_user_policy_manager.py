from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject

from bloomerp.agents.artifacts.object import (
    ObjectArtifactPayload,
    object_prompt_context,
)
from bloomerp.filters.definition import FilterCondition
from bloomerp.lookups import builtins as lookups
from bloomerp.models.application_field import ApplicationField
from bloomerp.permissions.definition import (
    AccessRule,
    BloomerpPermission,
    RowPolicyRuleCondition,
    RowPolicyRuleContent,
)
from bloomerp.permissions.manager import (
    PolicyManager,
    UserPolicyManager,
    field_access_annotation_name,
)
from bloomerp.tests.base import BaseBloomerpTestCaseWithModels
from bloomerp.tests.utils.names import FIRST_NAMES

"""
Superuser, anonymous user, and user with no policies.
Direct-user and group policies.
Global versus row-level grants.
Two policies granting different fields for different rows.
Multiple permissions with ANY versus ALL.
Wildcard rules.
Invalid fields, operators, and content-type combinations.
Create-candidate versus stored-object evaluation.
Batch field resolution and query counts.
Compatibility between the old and new manager APIs.
"""

class TestUserPermissionManager(BaseBloomerpTestCaseWithModels):
    """
    Test cases for UserPermissionManager
    """
    auto_create_customers = True
    auto_create_users = True
    use_bloomerp_base = True
    create_foreign_models = True

    def test_agent_object_context_rechecks_view_permission(self) -> None:
        """Recheck current field and row grants for a previously attached record."""
        record = self.CustomerModel.objects.create(
            first_name="Visible", last_name="Hidden field", age=49
        )
        policy = PolicyManager.create_policy(
            self.CustomerModel,
            field_permissions={"first_name": "view"},
            row_permissions=[RowPolicyRuleContent(permissions=["view"], conditions=[])],
            global_permissions=["view"],
        )
        policy.assign_user(self.normal_user)
        request = HttpRequest()
        request.user = self.normal_user
        payload = ObjectArtifactPayload(
            model_label=record._meta.label,
            object_id=str(record.pk),
            object_name="Stale label",
        )
        context = object_prompt_context(payload, request)
        self.assertIn('"first_name": "Visible"', context)
        self.assertNotIn('"age"', context)
        self.assertNotIn("Stale label", context)
        policy.users.remove(self.normal_user)
        with self.assertRaises(PermissionDenied):
            object_prompt_context(payload, request)

    def test_minimum_policy_access_checks_required_rows_and_fields(self) -> None:
        """Require the declared row and field access in addition to global permission."""
        matching = self.CustomerModel.objects.create(first_name="Review", last_name="Eligible", age=30)
        other = self.CustomerModel.objects.create(first_name="Archive", last_name="Outside scope", age=30)
        content_type = ContentType.objects.get_for_model(self.CustomerModel)
        required = PolicyManager.build_content(content_type, [AccessRule(
            row_permissions=[RowPolicyRuleContent(permissions=["change"], conditions=[
                FilterCondition(field_path="first_name", lookup_id="equals", value="Review"),
            ])],
            field_permissions={"last_name": ["change"]},
        )], global_permissions=["change"])

        PolicyManager.create_policy(self.CustomerModel, AccessRule(
            row_permissions=[RowPolicyRuleContent(permissions=["change"])],
            field_permissions={"first_name": ["change"]},
        )).assign_user(self.normal_user)
        self.assertFalse(UserPolicyManager(self.normal_user).has_minimum_policy_access(matching, required))

        PolicyManager.create_policy(self.CustomerModel, AccessRule(
            row_permissions=[RowPolicyRuleContent(permissions=["change"])],
            field_permissions={"last_name": ["change"]},
        )).assign_user(self.normal_user)
        manager = UserPolicyManager(self.normal_user)
        self.assertTrue(manager.has_minimum_policy_access(matching, required))
        self.assertFalse(manager.has_minimum_policy_access(other, required))

    def extendedSetup(self):
        """
        Extended setup for UserPermissionManager tests
        """
    
    def _validate_queryset_results(self, input_queryset: models.QuerySet, expected_queryset: models.QuerySet):
        """
        Validates that the input queryset matches the expected queryset.

        Args:
            input_queryset (models.QuerySet): The queryset to validate.
            expected_queryset (models.QuerySet): The expected queryset to compare against.
        """
        self.assertQuerySetEqual(
            input_queryset.order_by('id'),
            expected_queryset.order_by('id'),
            transform=lambda x: x
        )
    
    
    # --------------------------------
    # ROW ACCESS TESTS
    # --------------------------------
    # --------------------------------
    # NO POLICIES TESTS
    # --------------------------------
    def test_admin_user_has_access_to_all_objects(self):
        """
        UC: An admin should always have access to all objects
        Expected Result: admin has access to all objects
        """
        #1. Query objects for admin
        manager = UserPolicyManager(self.admin_user)
        
        #2. Check access to all objects
        for obj in self.CustomerModel.objects.all():
            self.assertTrue(manager.has_access_to_object(obj, BloomerpPermission.VIEW), f"Admin should have access to {obj}")
            
        #3. Check accessible queryset
        accessible_queryset = manager.get_accessible_queryset(self.CustomerModel, BloomerpPermission.VIEW)
        
        self._validate_queryset_results(accessible_queryset, self.CustomerModel.objects.all())

    def test_lazy_user_object_can_be_checked_for_access(self) -> None:
        """Resolve the model behind Django's lazy request user during object checks."""
        def load_user() -> models.Model:
            """Return the test user when Django evaluates the lazy wrapper."""
            return self.admin_user

        wrapped_user = SimpleLazyObject(load_user)
        manager = UserPolicyManager(self.admin_user)

        self.assertTrue(manager.has_access_to_object(wrapped_user, BloomerpPermission.CHANGE))
        self.assertIsInstance(
            manager.get_accessible_fields_for_object(wrapped_user, BloomerpPermission.CHANGE),
            models.QuerySet,
        )
    
    def test_normal_user_with_no_policies_has_no_access(self):
        """
        UC: A normal user with no policies should have no access to any objects
        
        Expected Result: normal user has no access to any objects
        """
        #1. Query objects for normal user
        manager = UserPolicyManager(self.normal_user)
        
        #2. Check access to all objects
        for obj in self.CustomerModel.objects.all():
            self.assertFalse(manager.has_access_to_object(obj, BloomerpPermission.VIEW), f"Normal user should not have access to {obj}")
            
        #3. Check accessible queryset
        accessible_queryset = manager.get_accessible_queryset(self.CustomerModel, BloomerpPermission.VIEW)
        
        #4. Validate that the accessible queryset is empty
        self._validate_queryset_results(accessible_queryset, self.CustomerModel.objects.none())

    def test_supplied_access_rules_can_preview_without_a_stored_policy(self):
        first_name = FIRST_NAMES[0]
        access_rule = AccessRule(
            row_permissions=[
                RowPolicyRuleContent(
                    permissions=["preview"],
                    conditions=[
                        RowPolicyRuleCondition(
                            field="first_name",
                            operator=lookups.EQUALS.id,
                            value=first_name,
                        )
                    ],
                )
            ]
        )

        queryset = UserPolicyManager(self.normal_user).get_queryset_for_access_rules(
            self.CustomerModel,
            [access_rule],
            "preview",
        )

        self._validate_queryset_results(
            queryset,
            self.CustomerModel.objects.filter(first_name=first_name),
        )
        
    def test_normal_user_with_only_global_access_has_no_access_to_objects(self):
        """
        UC: A normal user with only global access should have no access to any objects
        
        Expected Result: normal user has no access to any objects
        """
        PERM = BloomerpPermission.VIEW
        
        #1. Create a global policy for the normal user
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[],
            global_permissions=[PERM],
        )
        PolicyManager.assign(policy, self.normal_user)
        
        #2. Query objects for normal user
        manager = UserPolicyManager(self.normal_user)
        
        #3. Check access to all objects
        self._validate_queryset_results(
            manager.get_accessible_queryset(self.CustomerModel, PERM),
            self.CustomerModel.objects.none()
        )

    def test_accessible_content_types_require_global_permission_with_row_grant(self) -> None:
        """A row grant alone must not make a model available to data-view configuration."""
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[
                RowPolicyRuleContent(
                    connector="AND",
                    permissions=[BloomerpPermission.VIEW],
                    conditions=[
                        RowPolicyRuleCondition(
                            field="first_name",
                            operator=lookups.EQUALS.id,
                            value=FIRST_NAMES[0],
                        )
                    ],
                )
            ],
            global_permissions=[BloomerpPermission.VIEW],
        )
        policy.content["global_permissions"] = []
        policy.save(update_fields=["content"])
        PolicyManager.assign(policy, self.normal_user)

        content_type = ContentType.objects.get_for_model(self.CustomerModel)
        manager = UserPolicyManager(self.normal_user)

        self.assertFalse(
            manager.get_accessible_content_types(BloomerpPermission.VIEW)
            .filter(pk=content_type.pk)
            .exists()
        )

        policy.content["global_permissions"] = ["view_customer"]
        policy.save(update_fields=["content"])
        manager = UserPolicyManager(self.normal_user)

        self.assertTrue(
            manager.get_accessible_content_types(BloomerpPermission.VIEW)
            .filter(pk=content_type.pk)
            .exists()
        )
        
    # --------------------------------
    # ROW ACCESS TESTS
    # --------------------------------
    # --------------------------------
    # HAS POLICIES TESTS
    # --------------------------------
    
    # EQUAL OPERATOR
    def test_normal_user_with_single_row_policy_has_access_to_objects_operator_EQUALS(self):
        """
        UC: A normal user with a single row-level policy should have access to specific objects
        
        Expected Result: normal user has access to specific objects defined by the policy
        """
        first_name_value = FIRST_NAMES[0]
        
        #1. Create the policy
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[
                RowPolicyRuleContent(
                    connector="AND",
                    permissions=[BloomerpPermission.VIEW],
                    conditions=[
                        RowPolicyRuleCondition(
                            field="first_name",
                            operator=lookups.EQUALS.id,
                            value=first_name_value
                        )
                    ]
                )
            ],
            global_permissions=[BloomerpPermission.VIEW],
        )
        PolicyManager.assign(policy, self.normal_user)
        
        # 2. Query objects for normal user
        manager = UserPolicyManager(self.normal_user)
        
        # 3. Check access to specific objects
        self._validate_queryset_results(
            manager.get_accessible_queryset(self.CustomerModel, BloomerpPermission.VIEW),
            self.CustomerModel.objects.filter(first_name=first_name_value)
        )
    
    # DOES NOT EQUAL OPERATOR
    def test_normal_user_with_single_row_policy_has_access_to_objects_operator_DOES_NOT_EQUAL(self):
        """
        UC: A normal user with a single row-level policy should have access to specific objects
        
        Expected Result: normal user has access to specific objects defined by the policy
        """
        first_name_value = FIRST_NAMES[0]
        
        #1. Create the policy
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[
                RowPolicyRuleContent(
                    connector="AND",
                    permissions=[BloomerpPermission.VIEW],
                    conditions=[
                        RowPolicyRuleCondition(
                            field="first_name",
                            operator=lookups.NOT_EQUALS.id,
                            value=first_name_value
                        )
                    ]
                )
            ],
            global_permissions=[BloomerpPermission.VIEW],
        )
        PolicyManager.assign(policy, self.normal_user)
        
        # 2. Query objects for normal user
        manager = UserPolicyManager(self.normal_user)
        
        # 3. Check access to specific objects
        self._validate_queryset_results(
            manager.get_accessible_queryset(self.CustomerModel, BloomerpPermission.VIEW),
            self.CustomerModel.objects.exclude(first_name=first_name_value)
        )

    def test_candidate_matching_uses_in_memory_state_without_persisting_it(self):
        current = self.CustomerModel.objects.exclude(first_name=FIRST_NAMES[0]).first()
        original_name = current.first_name
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[
                RowPolicyRuleContent(
                    connector="AND",
                    permissions=[BloomerpPermission.CHANGE],
                    conditions=[
                        RowPolicyRuleCondition(
                            field="first_name",
                            operator=lookups.EQUALS.id,
                            value=FIRST_NAMES[0],
                        )
                    ],
                )
            ],
        )
        PolicyManager.assign(policy, self.normal_user)
        manager = UserPolicyManager(self.normal_user)
        candidate = self.CustomerModel.objects.get(pk=current.pk)

        self.assertFalse(
            manager.candidate_matches_row_policies(
                candidate,
                BloomerpPermission.CHANGE,
            )
        )
        candidate.first_name = FIRST_NAMES[0]
        self.assertTrue(
            manager.candidate_matches_row_policies(
                candidate,
                BloomerpPermission.CHANGE,
            )
        )
        current.refresh_from_db()
        self.assertEqual(current.first_name, original_name)

    def test_candidate_matching_supports_nested_relations(self):
        country_field = ApplicationField.get_for_model(self.CustomerModel).get(
            field="country"
        )
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[
                RowPolicyRuleContent(
                    connector="AND",
                    permissions=[BloomerpPermission.ADD],
                    conditions=[
                        RowPolicyRuleCondition(
                            application_field_id=str(country_field.pk),
                            operator="__country__planet__name",
                            value="Earth",
                        )
                    ],
                )
            ],
        )
        PolicyManager.assign(policy, self.normal_user)
        manager = UserPolicyManager(self.normal_user)

        self.assertTrue(
            manager.candidate_matches_row_policies(
                self.CustomerModel(
                    country=self.CountryModel.objects.get(name="Belgium")
                ),
                BloomerpPermission.ADD,
            )
        )
        self.assertFalse(
            manager.candidate_matches_row_policies(
                self.CustomerModel(
                    country=self.CountryModel.objects.get(name="Helvetia")
                ),
                BloomerpPermission.ADD,
            )
        )

    def test_related_user_rule_filters_queryset_and_matches_candidate(self):
        country_field = ApplicationField.get_for_model(self.CustomerModel).get(
            field="country"
        )
        allowed_country = self.CountryModel.objects.get(name="Belgium")
        blocked_country = self.CountryModel.objects.get(name="Helvetia")
        allowed_country.created_by = self.normal_user
        allowed_country.save(update_fields=["created_by"])
        blocked_country.created_by = self.admin_user
        blocked_country.save(update_fields=["created_by"])
        allowed_customer = self.CustomerModel.objects.create(
            first_name="Allowed",
            last_name="Employee",
            age=30,
            country=allowed_country,
        )
        blocked_customer = self.CustomerModel.objects.create(
            first_name="Blocked",
            last_name="Employee",
            age=30,
            country=blocked_country,
        )
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[
                RowPolicyRuleContent(
                    connector="AND",
                    permissions=[BloomerpPermission.VIEW],
                    conditions=[
                        RowPolicyRuleCondition(
                            application_field_id=str(country_field.pk),
                            field="country__created_by",
                            operator=lookups.EQUALS_USER.id,
                            value="$user",
                        )
                    ],
                )
            ],
        )
        PolicyManager.assign(policy, self.normal_user)
        manager = UserPolicyManager(self.normal_user)

        accessible = manager.get_accessible_queryset(
            self.CustomerModel,
            BloomerpPermission.VIEW,
        )

        self.assertIn(allowed_customer, accessible)
        self.assertNotIn(blocked_customer, accessible)
        self.assertTrue(
            manager.candidate_matches_row_policies(
                self.CustomerModel(country=allowed_country),
                BloomerpPermission.VIEW,
            )
        )
        self.assertFalse(
            manager.candidate_matches_row_policies(
                self.CustomerModel(country=blocked_country),
                BloomerpPermission.VIEW,
            )
        )

    def test_candidate_matching_supports_user_and_typed_comparisons(self):
        created_by = ApplicationField.get_for_model(self.CustomerModel).get(
            field="created_by"
        )
        age = ApplicationField.get_for_model(self.CustomerModel).get(field="age")
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={},
            row_permissions=[
                RowPolicyRuleContent(
                    connector="AND",
                    permissions=[BloomerpPermission.ADD],
                    conditions=[
                        RowPolicyRuleCondition(
                            application_field_id=str(created_by.pk),
                            operator=lookups.EQUALS_USER.id,
                            value="$user",
                        ),
                        RowPolicyRuleCondition(
                            application_field_id=str(age.pk),
                            operator=lookups.GREATER_THAN_OR_EQUAL.id,
                            value="18",
                        ),
                    ],
                )
            ],
        )
        PolicyManager.assign(policy, self.normal_user)
        manager = UserPolicyManager(self.normal_user)

        self.assertTrue(
            manager.candidate_matches_row_policies(
                self.CustomerModel(age=18, created_by=self.normal_user),
                BloomerpPermission.ADD,
            )
        )
        self.assertFalse(
            manager.candidate_matches_row_policies(
                self.CustomerModel(age=17, created_by=self.normal_user),
                BloomerpPermission.ADD,
            )
        )

    # D
    def test_row_rules_from_different_policies_are_combined_with_or(self):
        """
        UC: A normal user with multiple row-level policies should have access to objects matching any policy
        
        Expected Result: normal user has access to objects matching either row-level policy
        """
        first_value, second_value = FIRST_NAMES[:2]
        
        #1. Create two policies for different first-name values
        for value in (first_value, second_value):
            policy = PolicyManager.create_policy(
                model_or_content_type=self.CustomerModel,
                field_permissions={},
                row_permissions=[
                    RowPolicyRuleContent(
                        connector="AND",
                        permissions=[BloomerpPermission.VIEW],
                        conditions=[
                            RowPolicyRuleCondition(
                                field="first_name",
                                operator=lookups.EQUALS.id,
                                value=value,
                            )
                        ],
                    )
                ],
                global_permissions=[BloomerpPermission.VIEW],
            )
            PolicyManager.assign(policy, self.normal_user)

        #2. Query objects for normal user
        manager = UserPolicyManager(self.normal_user)

        #3. Check access to objects matching either policy
        self._validate_queryset_results(
            manager.get_accessible_queryset(
                self.CustomerModel,
                BloomerpPermission.VIEW,
            ),
            self.CustomerModel.objects.filter(
                first_name__in=[first_value, second_value]
            ),
        )
    
    
    # --------------------------------
    # FIELD ACCESS TESTS
    # --------------------------------
    # --------------------------------
    # NO POLICIES TESTS
    # --------------------------------
    def test_admin_user_has_access_to_all_fields(self):
        """
        UC: An admin should always have access to all fields
        
        Expected Result: admin has access to all fields
        """
        #1. Query fields for admin
        manager = UserPolicyManager(self.admin_user)
        
        #2. Check access to all fields
        fields = manager.get_accessible_fields(self.CustomerModel, BloomerpPermission.VIEW)
        
        #3. Validate that the fields match the model's fields
        self._validate_queryset_results(fields, ApplicationField.get_for_model(self.CustomerModel))
    
    def test_normal_user_with_no_policies_has_no_access_to_fields(self):
        """
        UC: A normal user with no policies should have no access to any fields
        
        Expected Result: normal user has no access to any fields
        """
        #1. Query fields for normal user
        manager = UserPolicyManager(self.normal_user)
        
        #2. Check access to all fields
        fields = manager.get_accessible_fields(self.CustomerModel, BloomerpPermission.VIEW)
        
        #3. Validate that the fields queryset is empty
        self._validate_queryset_results(fields, ApplicationField.objects.none())
    
    # --------------------------------
    # FIELD ACCESS TESTS
    # --------------------------------
    # --------------------------------
    # HAS POLICIES TESTS
    # --------------------------------
    def test_normal_user_with_single_field_policy_has_access_to_fields(self):
        """
        UC: A normal user with a single field-level policy should have access to specific fields
        
        Expected Result: normal user has access to specific fields defined by the policy
        """
        #1. Create the policy
        policy = PolicyManager.create_policy(
            model_or_content_type=self.CustomerModel,
            field_permissions={
                "first_name": [BloomerpPermission.VIEW],
            },
            row_permissions=[],
        )
        PolicyManager.assign(policy, self.normal_user)
        
        # 2. Query fields for normal user
        manager = UserPolicyManager(self.normal_user)
        
        # 3. Check access to specific fields
        self._validate_queryset_results(
            manager.get_accessible_fields(self.CustomerModel, BloomerpPermission.VIEW),
            ApplicationField.get_for_model(self.CustomerModel).filter(field="first_name")
        )

    def test_field_permissions_are_scoped_to_the_matching_rows(self):
        """
        UC: A normal user with different field permissions for different rows should only access the fields granted for each row
        
        Expected Result: each object exposes only the fields granted by the row policy matching that object
        """
        first_value, second_value = FIRST_NAMES[:2]
        grants = (
            (first_value, "first_name"),
            (second_value, "last_name"),
        )
        
        #1. Create policies granting different fields for different rows
        for row_value, field_name in grants:
            policy = PolicyManager.create_policy(
                model_or_content_type=self.CustomerModel,
                field_permissions={
                    field_name: [BloomerpPermission.VIEW],
                },
                row_permissions=[
                    RowPolicyRuleContent(
                        connector="AND",
                        permissions=[BloomerpPermission.VIEW],
                        conditions=[
                            RowPolicyRuleCondition(
                                field="first_name",
                                operator=lookups.EQUALS.id,
                                value=row_value,
                            )
                        ],
                    )
                ],
            )
            PolicyManager.assign(policy, self.normal_user)

        #2. Query objects for normal user
        manager = UserPolicyManager(self.normal_user)
        first_object = self.CustomerModel.objects.filter(
            first_name=first_value
        ).first()
        second_object = self.CustomerModel.objects.filter(
            first_name=second_value
        ).first()

        #3. Check that the first object only exposes the first-name field
        self._validate_queryset_results(
            manager.get_accessible_fields_for_object(
                first_object,
                BloomerpPermission.VIEW,
            ),
            ApplicationField.get_for_model(self.CustomerModel).filter(
                field="first_name"
            ),
        )
        
        #4. Check that the second object only exposes the last-name field
        self._validate_queryset_results(
            manager.get_accessible_fields_for_object(
                second_object,
                BloomerpPermission.VIEW,
            ),
            ApplicationField.get_for_model(self.CustomerModel).filter(
                field="last_name"
            ),
        )

    def test_field_permissions_can_be_resolved_for_a_queryset_in_one_query(self):
        """Per-row field grants are attached to a batch, not queried per object."""
        first_value, second_value = FIRST_NAMES[:2]
        fields = {
            field.field: field
            for field in ApplicationField.get_for_model(self.CustomerModel)
            if field.field in {"first_name", "last_name"}
        }

        for row_value, field_name in (
            (first_value, "first_name"),
            (second_value, "last_name"),
        ):
            PolicyManager.assign(
                PolicyManager.create_policy(
                    model_or_content_type=self.CustomerModel,
                    field_permissions={field_name: [BloomerpPermission.VIEW]},
                    row_permissions=[
                        RowPolicyRuleContent(
                            connector="AND",
                            permissions=[BloomerpPermission.VIEW],
                            conditions=[
                                RowPolicyRuleCondition(
                                    field="first_name",
                                    operator=lookups.EQUALS.id,
                                    value=row_value,
                                )
                            ],
                        )
                    ],
                ),
                self.normal_user,
            )

        manager = UserPolicyManager(self.normal_user)
        queryset = manager.annotate_field_permissions(
            manager.get_queryset(self.CustomerModel, BloomerpPermission.VIEW),
            [fields["first_name"], fields["last_name"]],
            BloomerpPermission.VIEW,
        ).order_by("first_name")

        with self.assertNumQueries(1):
            objects = list(queryset)

        self.assertEqual([obj.first_name for obj in objects], [first_value, second_value])
        self.assertTrue(
            getattr(objects[0], field_access_annotation_name(fields["first_name"]))
        )
        self.assertFalse(
            getattr(objects[0], field_access_annotation_name(fields["last_name"]))
        )
        self.assertFalse(
            getattr(objects[1], field_access_annotation_name(fields["first_name"]))
        )
        self.assertTrue(
            getattr(objects[1], field_access_annotation_name(fields["last_name"]))
        )

    
    # --------------------------------
    # SQL
    # --------------------------------    
    def test_normal_user_gets_accessible_fields_for_table(self):
        """
        UC: Users want to know which fields they are able to access for a specific table

        Expected Result: The fields the user has access to
        """

    def permission_token(self, *, public: bool = False) -> str:
        """Issue a short-lived customer-only grant for row five and its age field."""
        from datetime import timedelta

        from django.utils import timezone

        from bloomerp.tokens import PermissionToken

        return PermissionToken(
            model=self.CustomerModel,
            user=None if public else self.normal_user,
            public=public,
            expiry=timezone.now() + timedelta(minutes=5),
            rule=AccessRule(
                row_permissions=[RowPolicyRuleContent(
                    conditions=[{"field_path": "age", "lookup_id": "equals", "value": 5}],
                    permissions=[BloomerpPermission.VIEW, BloomerpPermission.ADD],
                )],
                field_permissions={"age": [BloomerpPermission.VIEW, BloomerpPermission.ADD]},
            ),
        ).sign()

    def test_permission_token_scopes_rows_fields_models_and_operations(self) -> None:
        """Grant only signed rows, fields, and operations without modifying stored policies."""
        manager = UserPolicyManager(self.normal_user, token=self.permission_token())
        self.assertTrue(manager.has_global_permission(self.CustomerModel, "view"))
        self.assertFalse(manager.has_global_permission(self.CustomerModel, "delete"))
        self.assertFalse(manager.has_global_permission(ApplicationField, "view"))
        self.assertSetEqual(
            set(manager.get_accessible_queryset(self.CustomerModel, "view").values_list("pk", flat=True)),
            set(self.CustomerModel.objects.filter(age=5).values_list("pk", flat=True)),
        )
        self.assertEqual(list(manager.get_accessible_fields(self.CustomerModel, "view").values_list("field", flat=True)), ["age"])
        candidate = self.CustomerModel(age=5)
        self.assertTrue(manager.candidate_matches_row_policies(candidate, "add"))
        candidate.age = 6
        self.assertFalse(manager.candidate_matches_row_policies(candidate, "add"))
        self.assertFalse(UserPolicyManager(self.normal_user).has_global_permission(self.CustomerModel, "view"))

    def test_permission_token_rejects_tampering_recipient_and_expiry(self) -> None:
        """Fail closed for altered, misaddressed, and expired signed capabilities."""
        from datetime import timedelta

        from django.core.exceptions import PermissionDenied
        from django.utils import timezone

        from bloomerp.tokens import PermissionToken

        encoded = self.permission_token()
        with self.assertRaises(PermissionDenied):
            UserPolicyManager(self.normal_user, token=encoded + "x")
        with self.assertRaises(PermissionDenied):
            UserPolicyManager(self.admin_user, token=encoded)
        token = PermissionToken.verify(encoded, user=self.normal_user)
        self.assertIs(token.model, self.CustomerModel)
        self.assertIs(token.user, self.normal_user)
        token.expiry = timezone.now() - timedelta(seconds=1)
        with self.assertRaises(PermissionDenied):
            UserPolicyManager(self.normal_user, token=token.sign())

    def test_public_permission_token_supports_anonymous_manager(self) -> None:
        """An explicitly public capability grants only its signed scope to anonymous callers."""
        manager = UserPolicyManager(None, token=self.permission_token(public=True))
        self.assertTrue(manager.has_global_permission(self.CustomerModel, "view"))
        self.assertEqual(list(manager.get_accessible_fields(self.CustomerModel, "view").values_list("field", flat=True)), ["age"])
        self.assertFalse(manager.get_accessible_queryset(self.CustomerModel, "view").exclude(age=5).exists())

    def test_permission_token_query_parameter_is_ignored(self) -> None:
        """Ignore the previous URL token even if it has a valid signature."""
        from unittest.mock import patch

        from django.test import RequestFactory

        request = RequestFactory().get("/calendar/", {"_permission_token": self.permission_token()})
        request.user = self.normal_user
        with patch("bloomerp.middleware.current_request", return_value=request):
            manager = UserPolicyManager(self.normal_user)
            self.assertFalse(manager.has_global_permission(self.CustomerModel, "view"))
            self.assertIsNone(manager.token)
