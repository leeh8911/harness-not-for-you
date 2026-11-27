---
name: human-deliverable
description: >-
  Create or revise human-facing Korean reports, design proposals, consulting/research memos, interview assignments, and PPTX decks with natural prose, preserved technical detail, and zero AI-slop.
  Use when producing documents, substantial chat reports, or presentations intended for human readers or stakeholders.
  Do not use for internal machine-facing specs, code comments, commit messages, or raw JSON/YAML schemas.
---

# Human-Facing Deliverable & PPTX Standard

Produce documents that a human reader can understand and act on immediately—without reading the chat history.

## 1. Korean Prose & Clarity Rules

- Follow [fluent-korean](../fluent-korean/SKILL.md) for sentence-level Korean quality (complete sentences, preserved particles/endings, no unnecessary metaphors or em dashes) while keeping established technical terms in English (`worktree`, `pipeline`, `AMCL`, `MCP`, etc.).
- Put the **conclusion and core evidence first**, followed by the technical detail needed for decisions.
- Never replace requested detail with a high-level summary. Simplify jargon when asked, but **preserve technical precision, units, timestamps, coordinates, and conditions**.
- Explicitly separate **confirmed facts**, **inferences**, and **unknowns**.

## 2. Anti-AI-Slop Checklist

Before finalizing, remove:
- Internal compressed IDs or opaque codes (`T001`, `R023`, `REQ-04`) unless the reader explicitly uses that ID system.
- Decorative templates, filler intros/outros, generic praise, and unnecessary wrapper structures when a clean table suffices.
- Comparison tables organized by implementation convenience instead of the reader's decision criteria.
- Unexplained diagrams—keep Mermaid/diagrams readable at a glance with plain labels.

## 3. PPTX Safe Editing Rules

When modifying an existing `.pptx` file:
1. **Preserve theme inheritance**: Do not overwrite slide master/theme fonts or color schemes with hardcoded fallback styles unless requested.
2. **Preserve object grouping**: Keep grouped shapes intact; never ungroup or strip grouping silently just to make programmatic edits easier.
3. **Verify visually**: Render edited slides to images (or inspect layout bounds) before delivery to catch text overflow, overlap, or broken alignment.
4. Keep speaker notes and evidence citations only where requested—do not inject generic AI filler slides or scripts.
