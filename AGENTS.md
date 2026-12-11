# Coding preferences

Prefer inline lambdas for simple callbacks, such as visibility checks and small
form factories. Prefer named functions for nontrivial logic.

All named functions and methods you create or modify must have explicit
parameter and return type annotations (except implicit self/cls) and a
descriptive docstring explaining their purpose. Apply this to drafts and examples too.

## File structure

### Views, models, components, etc.

Each endpoint & model should have a file on its own.

Put code in the existing model, view, or serializer that uses it. Ask for
approval before creating a service file.

# Testing requirements

Before writing or modifying any tests, read `docs/developers/testing/index.md`
and the relevant test-case guide in `docs/developers/testing/`. Inspect an
existing test that follows that documented pattern.

Use the established Bloomerp base test case and declarative scenario pattern
whenever they support the behavior being tested. Do not default to ad-hoc test
methods or copy an older test without checking the documentation first.

For new models, views, components, and all other supported generator targets,
generate their test cases with `generate_test_cases` and add coverage to those
generated cases using the established base classes and declarative scenarios.
Do not replace generated cases with one-off or consolidated test files. Follow
the testing guides for specialized behavior that the generated cases cannot
express, and preserve authored tests when running the generator.

## Backward compatibility

When an interface that is used elsewhere, explicitly ask whether backward compatibility is required or not. Don't assume it's always required. 

## Coupling

A registered item is an implementation or definition added to a registry so
other code can discover and use it through a shared contract. For example, a
workflow node definition registered under a subtype is a registered item.

When implementing a feature for a registered item, never couple the controlling
code to a particular item. Keep item-specific behavior with the item and use
the registry's shared contract in the controlling code. This also applies to
indirect dependencies such as selectors for an item's private markup.

If the feature requires changing the registry definition's schema, flag the
proposed change and explain why it is needed before implementing the feature,
even if the change is as small as adding an attribute.

## Permissions

On permissions, we make the assumption that if a user has access to a particular object, he/she also has access to the __str__ representation, regardless of the field permissions.


