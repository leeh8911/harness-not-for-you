---
name: gitlab-mr-flow
description: >-
  Inspect GitLab merge requests, existing review discussions, branch diffs, and failing CI pipeline job traces efficiently without missing human review comments.
  Use when creating, updating, reviewing, or troubleshooting a GitLab MR or GitLab CI pipeline.
  Do not use for local-only git operations that do not involve GitLab MRs or CI.
---

# GitLab MR & CI Triage Workflow

## 1. Always Check Existing Context First

Before editing code or updating an MR on a GitLab branch:
1. Check open MRs for the current branch and read **all existing review comments / unresolved discussions**.
2. Check target branch status (`main` / `develop`) for merge conflicts or drift.
3. Check the latest head pipeline status before claiming a branch is clean.

## 2. Token-Efficient CI Failure Triage

Prefer `glab` CLI (or targeted GitLab MCP calls) in this exact order:
1. List pipeline jobs and isolate **failed jobs only**.
2. Fetch job trace and extract only the **failing command, error block, and surrounding ~40 lines**—never dump entire multi-thousand-line traces into chat or reasoning context.
3. Classify the failure: `code/test regression` vs `environment/runner flake` vs `config/dependency`.
4. Confirm locally (or with minimal reproduction) before pushing a fix.

## 3. MR Comment vs Code Comment Distinction

- When asked to leave review feedback on an MR, post it as a **GitLab MR discussion/comment**, not as an inline code comment in source files.
- When updating an MR after fixes, reply to resolved review threads with the exact commit SHA and verification result.
- Never paste secrets, tokens, or internal credentials into MR descriptions, comments, or commit messages.

## 4. Quantitative Reporting for Performance & CI MRs

When an MR optimizes runtime performance, build time, or GitLab CI duration:
1. Include a top summary block with **measured before/after values** under identical conditions, **causal explanation** (why it got faster), **estimated 30-day pipeline time savings** (from `glab` history, omitting dollar estimates unless billing rates are verified), **independent risk level (`high`/`medium`/`low`)**, and **`newlyStoppedCases`** (any edge/input behavior changed).
2. To verify suspected flaky CI jobs or tests, re-run only the targeted suspect tests (not the entire slow integration suite) and distinguish product race conditions from runner flakes before trimming anything.
