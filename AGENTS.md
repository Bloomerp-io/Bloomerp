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

## Permissions

On permissions, we make the assumption that if a user has access to a particular object, he/she also has access to the __str__ representation, regardless of the field permissions.
