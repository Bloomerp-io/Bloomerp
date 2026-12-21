# Tiles

<!-- BEGIN MANUAL -->
A **tile** is a configured instance of a [tile type](builtins.md).
In the [Todos & Initiatives workspace](../index.md), **Open Todos** is an
analytics tile that counts open todos, and **Todo Shortcuts** is a links
tile that groups related actions.

Each tile type defines how BloomERP validates its configuration and renders
its content. To [create a custom tile type](create-a-custom-tile-type.md),
register a `TileTypeDefinition` with a configuration model and a renderer.
BloomERP generates a settings form from simple configuration fields.
[Form hooks](create-a-custom-tile-type.md#customize-the-form) let you change
the controls or supply a Django form. A configuration can also provide
[a custom template](create-a-custom-tile-type.md#use-a-custom-editor-template),
[intermediate wizard steps](create-a-custom-tile-type.md#add-a-wizard-step)
and [actions](create-a-custom-tile-type.md#add-a-custom-editor-action)
for controls such as buttons that move a link or change a chart type.

<!-- END MANUAL -->

<!-- BEGIN GENERATED: topic-index -->
## Browse this section

- [Built-ins](builtins.md)
- [Create a custom tile type](create-a-custom-tile-type.md)
<!-- END GENERATED: topic-index -->
