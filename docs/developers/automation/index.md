# Automation

<!-- BEGIN MANUAL -->
BloomERP's built-in workflow engine lets you automate business processes.
Each workflow defines what starts the process, which steps
to perform, and how the result of one step determines what happens next.
You can build workflows without relying on third-party tools such as n8n,
which often require you to set up an authentication bridge.

Like the rest of BloomERP, the workflow engine is domain-agnostic. The same
engine can handle processes ranging from expense approvals to payroll.

For example, when an employee submits an expense claim, a workflow can
check the amount against an approval limit. Claims within the limit can
go straight to accounting. For larger claims, the workflow can wait for
a manager's approval before forwarding them.

The same workflow handles every claim. Each submission starts a new
**run** with its own data and may follow a different path through the steps.

[![Weekly Payroll workflow displayed in BloomERP’s workflow builder](../../img/automation/weekly_payroll.png)](../../img/automation/weekly_payroll.png)

You can also extend the workflow engine with custom nodes. For example,
if you're building an accounting app, you can create a node that posts
a document. BloomERP's Model Context Protocol (MCP) server automatically
includes registered nodes in its workflow reference, so agents can use
your custom nodes when building workflows for you.

## Workflow structure

BloomERP represents a `Workflow` as a directed graph. Each `WorkflowNode`
stores the configuration for one step. Each `WorkflowEdge` connects an
output port on a source node to a destination node. A `WorkflowRun`
represents one execution of that graph.

## Node types and the registry

`WorkflowNode.type` describes the node's role in the graph.

- **Triggers** (`TRIGGER`) start a run and supply its initial input.
  Examples include **On Object Create**, **On Schedule**, and **Human Trigger**.
- **Actions** (`ACTION`) transform data or perform side effects.
  **Extract Field** returns part of the input, while **Create Object**
  writes a database record.
- **Flow nodes** (`FLOW`) control branching, iteration, and how results
  are combined. Examples include **If Condition**, **For Each**, and **Merge Branches**.

`WorkflowNode.sub_type` identifies the implementation. For example, an
`ACTION` node can have the subtype `EXTRACT_FIELD`. BloomERP looks up that
ID in `WORKFLOW_NODE_REGISTRY` to find the corresponding `WorkflowNodeDefinition`.
`WorkflowNode.get_executor()` instantiates the definition's `executor_cls`
with the node's stored `parameters`.

The executor defines the configuration form, input requirements, output
schema, and available output ports. Built-in and custom nodes share this
`BaseExecutor` contract. See [Built-ins](builtins.md) for the node definitions
that ship with BloomERP.

## Execution and output ports

The runtime calls `prepare()` before passing the prepared input to
`execute()`. By default, `prepare()` passes the input through unchanged.
A node such as **Merge Branches** can return `DeferResult` from `prepare()`
until all required inputs arrive.

The return value of `execute()` determines which edges the runtime follows.

- An ordinary Python value becomes the input to every node connected to
  the `default` port. Executors that declare no ports get this port implicitly.
- `RouteResult` selects the edges whose `output_port` matches its `port_id`.
  **If Condition** routes the original input through either `true` or `false`.
- `FanOutResult` runs each branch on the selected port once per item.
  **For Each** passes a dictionary containing the `item` and its zero-based
  `index` to each connected node.
- `StopBranchResult` ends the current branch.
- `PauseResult` suspends the entire run until the paused step resumes.

<!-- END MANUAL -->

<!-- BEGIN GENERATED: topic-index -->
## Browse this section

- [Built-ins](builtins.md)
- [Create a custom workflow node](create-a-custom-workflow-node.md)
<!-- END GENERATED: topic-index -->
