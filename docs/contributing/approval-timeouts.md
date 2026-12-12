# Approval deadlines

An approval question and a tool invocation have separate clocks. A tool with
30 seconds left to execute can wait 120 seconds for a person to answer. When
the answer arrives, the tool still has 30 seconds to work.

## Who owns each deadline?

| Owner | Scope |
| --- | --- |
| `Approvals(timeout_seconds=...)` | Default response time for each question in a session |
| `context.approve(..., timeout_seconds=...)` or `session.approvals.request(..., timeout_seconds=...)` | Override for this question, shorter or longer than the default |
| `ReActLoop(tool_timeout_seconds=...)` or `@tool(timeout_seconds=...)` | Execution time for one tool call |
| Application or child supervisor | Outer deadline for the entire operation, including waits |

The session captures the timeout and responder configuration before recording
a question. Replacing the policy affects subsequent requests. Review and
handoff share one response budget. A forwarded request must meet both the
child's and the parent's deadlines.

## What to verify

- A remembered grant answers immediately. A missing responder or an expired
  wait leaves the action unavailable. Keep that outcome distinct from a denial.
- Only the asking task suspends its execution clock. Parallel work keeps
  running. Repeated questions preserve the remaining budget.
- Cancellation and outer deadlines interrupt pending questions. A late answer
  cannot authorize the call.

See [response timeouts](../guides/approvals.md#response-timeouts) for defaults,
validation and examples.
