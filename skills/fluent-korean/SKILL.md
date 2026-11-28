---
name: fluent-korean
description: >-
  Write and revise clear, complete Korean prose for user-facing responses and documents while preserving meaning, particles/endings, and established technical terminology.
  Use when responding in Korean or producing Korean prose whose clarity and completeness matter.
  Do not apply to quotations, code, identifiers, code comments, commit messages, log strings, or raw machine-facing schemas.
metadata:
  source: https://github.com/snflkd/fluent-korean
  upstream-commit: ce8683f0eba8cddb91de4dcd151425ff73e60498
---

# Fluent Korean

Use this skill when responding in Korean or producing Korean prose whose clarity and completeness matter.

Before writing, read [references/upstream-fluent-korean.md](references/upstream-fluent-korean.md) completely and apply its unabridged guidance to all user-visible Korean prose.

Preserve the user's intended meaning, requested tone, document conventions, and established technical terminology. Do not translate text merely because it is not Korean. Do not apply these style rules to quotations, code, identifiers, code comments, commit messages, or log strings. When a deliverable has its own explicit creative, academic, legal, or brand style, that style takes precedence.

Before returning the result, check that:
- sentences retain the semantic components needed to identify actors, actions, objects, conditions, and consequences;
- ordinary prose ends as complete sentences instead of unexplained noun phrases, adverbial phrases, or connective endings;
- particles and endings (`조사와 어미`) have not been removed merely for brevity;
- metaphors, compressed wording, and em dashes (`—`) do not obscure relationships that should be stated directly.

The bundled reference is copied from the upstream project at the commit recorded in frontmatter and remains subject to the included MIT license.

## Human-Facing Documents

When writing or substantially revising a document, report, or PPTX for a human reader, also consult [human-deliverable](../human-deliverable/SKILL.md). Apply sentence-level Korean checks here and document/layout/anti-AI-slop checks there.
