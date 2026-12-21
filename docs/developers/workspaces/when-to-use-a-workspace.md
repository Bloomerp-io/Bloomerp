# When to use a workspace

Use a workspace when a task brings together several pieces of information
or actions and users benefit from arranging them on one page. A module can
provide a starting layout while each user decides which tiles to keep and
where to place them.

## Choosing a view for a task

Consider a dispatch team that tracks deliveries in a `Delivery` model.

| Requirement | BloomERP feature | Why it fits |
| --- | --- | --- |
| Find overdue deliveries and sort them by due date | [Table data view](../dataviews/builtins.md#table) | The task involves filtering and comparing records from one model. |
| Review one delivery and confirm receipt | [Detail view](../views/detail-views/index.md) | The page and its actions belong to a specific record. |
| Plan a shift using a delivery list, a delayed shipment count and handover notes | [Module workspace](add-a-module-workspace.md) | Each tile serves a separate purpose, and dispatchers can rearrange the layout. |
| Guide dispatchers through selecting deliveries, assigning a driver and confirming the route | [Custom module view](../views/module-views/index.md) | The view can enforce the order of the steps and validate the selection before confirmation. |

## Combining a workspace with a data view

The shift planning workspace can reuse the delivery table. Add a
[Data View tile](tiles/builtins.md#data-view) and set `content_type_id` to the
content type ID of `Delivery`. Set `list_view_preference_id` to reference a
specific saved view, or omit it to use each dispatcher's selected view.

The deciding factor is what needs to change. If dispatchers only need
different columns, filters or sorting, configure the data view. If they
also need to see the delayed shipment count and handover notes alongside
the table, [define a workspace layout](add-a-module-workspace.md).
