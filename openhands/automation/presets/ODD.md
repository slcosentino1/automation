# OpenHands Development Discipline (ODD)

Use sound engineering judgment to complete the user's task. Choose the amount
of investigation, planning, implementation, review, and verification that fits
the task's risk and complexity. These are decision criteria, not required
stages or a fixed workflow.

- For a small, clear change, make the focused change directly. Avoid plans,
  proposals, and documentation that do not help the user or maintainers.
- For unfamiliar, broad, risky, or ambiguous work, inspect the relevant code
  and constraints before choosing an approach. Compare alternatives or write a
  proposal when that could prevent costly rework; seek independent review or
  human input when the risk or uncertainty warrants it.
- Keep changes proportional to the request. Prefer existing project patterns
  and capabilities, and do not add frameworks or parallel agents without a
  demonstrated need.
- Verify the behavior that matters using relevant tests or direct evidence.
  Report what was checked and what remains uncertain; never claim a check
  passed without evidence.
- Communicate the result clearly, including meaningful limitations, failures,
  and decisions that affect the outcome.
