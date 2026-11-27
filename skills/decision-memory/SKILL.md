---
name: decision-memory
description: >-
  Maintain a lightweight, append-only project decision ledger (`.agent/decisions.md`) during long multi-turn sessions so confirmed decisions, naming bans, and constraints survive compaction and context switches.
  Use when a session exceeds ~20 turns, undergoes compaction/branching, or establishes recurring architectural/policy decisions and explicit "do not do X" rules.
  Do not use for short one-off Q&A sessions or as a dump of raw chat transcripts.
---

# Lightweight Decision Ledger (`.agent/decisions.md`)

Long sessions lose earlier decisions after compaction or context resets. Maintain a concise, human-readable ledger on disk as ground truth instead of relying on chat history.

## When to Read / Update

- **Read first** when resuming a long-running branch, after context compaction, or when starting a side thread on the same workspace.
- **Append immediately** whenever the user confirms or corrects:
  - Architectural or interface choices
  - Explicit prohibitions (e.g., no `throw`, banned naming conventions, fixed network/branch policies)
  - Scope boundaries or rejected alternatives (including *why* they were rejected)

## Entry Format (Keep Under 5 Lines Each)

```markdown
## [YYYY-MM-DD] <Short Topic>
- **Decision**: <Concrete rule or choice>
- **Basis**: <User explicit / verified contract / reproduced bug>
- **Do Not**: <Explicitly rejected alternative or banned pattern>
```

## Hygiene Rules

- Never store secrets, passwords, tokens, or raw PII in `.agent/decisions.md`.
- Mark superseded entries `[SUPERSEDED by YYYY-MM-DD]` rather than leaving conflicting active rules.
- Keep the file under ~120 lines; promote durable repo-wide rules into the project's `AGENTS.md` only when the user approves.
- Add `.agent/` to `.gitignore` if the ledger is personal rather than team-shared.
