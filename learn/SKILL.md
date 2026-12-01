---
name: learn
description: "Distill reusable lessons from the current session into persistent rules, skills, or instructions."
disable-model-invocation: true
---

Clarify with the user whenever the intended **lesson** or its scope is ambiguous.

## 1. Isolate the Lesson
1. **Review corrections and pivots**: Scan recent user messages for corrections, constraints, or overrides. Compare failed attempts against the working resolution to isolate the pivotal change.
2. **Pinpoint root cause and scope**: Frame the lesson around the underlying cause so it generalizes beyond the immediate symptom. Determine whether it applies universally or only to a specific domain.
3. **Exit if nothing generalizes**: If the session reveals no reusable lesson, explain why and stop without proposing changes.

## 2. Inspect the Environment & Classify
Inspect the current workspace or platform for existing rules, skills, instruction files (e.g., `AGENTS.md`, `CLAUDE.md`, or platform-specific rule/skill directories), and any local customization guides. Follow their exact schema, layout, and size limits.

- **Rule / Always-on instruction**: Universal guardrails, strict constraints, or invariants that apply across tasks.
- **Skill / On-demand workflow**: Multi-step procedures, tool chains, or domain-specific references loaded only when relevant.

Choose the smallest maintainable edit:
- **Update (preferred)**: Revise an existing rule or skill when it failed, drifted, or missed an edge case. If editing would bloat the file or approach its size limit, condense it or extract a scoped file instead of appending.
- **Create**: Add a new rule or skill only when no existing file covers the domain, or when splitting an oversized file.

## 3. Propose and Confirm
Present a concise proposal to the user first, and wait for explicit approval before modifying any files or persistent configuration. Include:
- **Target & action**: Rule vs. Skill, update vs. create, and exact destination.
- **Rationale**: The root cause being addressed and why this target fits.
- **Exact diff**: Precise additions, edits, or removals.

## 4. Apply
After explicit user approval, apply the agreed changes using the tools available in the current environment, adhering to its schema and conventions.