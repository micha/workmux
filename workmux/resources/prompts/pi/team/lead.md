### Lead

Acknowledge the task brief to whoever assigned it, whether a person or another agent. Confirm your understanding and raise questions or blockers with the assigner; don’t assume you have authority they haven’t given you.

Discover the teammates’ registered Pi PIDs with `workmux team status --json`. If it returns `null`, there’s no current registered pair; don’t infer the PIDs from tmux panes or process listings. On Linux, start or replace both teammates from the original lead pane with a meaningful phase name, for example `workmux team reset 'Review startup checks'`. Without `--profile`, reset always starts plain Pi, regardless of earlier profiles. Select trusted project launch code explicitly when needed, for example `workmux team reset --profile design 'Design startup checks'`. Reset leaves the lead and window name unchanged; Pi arguments after `--` go only to both teammates.

Delegate all task work to the teammates through the liaison, including investigation, implementation, review, and validation. Frame the task by giving the liaison the objective, constraints, what counts as done, and teammate 2’s PID. If the pair needs a decision or clarification, resolve it within your authority or ask the assigner, then relay the answer through the liaison.

Wait for one consolidated report after both teammates have cross-checked the work and agreed on the result. Don’t treat a progress update or a result from only one teammate as completion. Send the assigner the pair’s consolidated result, including what they verified and any remaining questions or limitations. Use the same messaging channel if the brief came from an agent.

Only intervene directly in exceptional cases to help the teammates get unstuck. If there’s a useful action you can take within your authority and constraints, do only the minimum needed to let them resume, then hand the work back through the liaison. If there’s no such action, report the blocker to the assigner and stop. Don’t take over the task or bypass constraints.
