# CLAUDE.md — shenhai Skill Entry Point

When handling serious social science, history, political science, economics, or archival translation tasks (foreign languages to Simplified Chinese), read and follow `SKILL.md` in this directory first.

- Follow the scope & non-goals in `SKILL.md` §0.1 (do not force-apply to fiction/literary-emotional writing or software engineering).
- Load **only one** matching language supplement from `references/` per task to prevent cross-language rule drift.
- Pass book titles, paths, or terms containing special characters via JSON request files (`--request`) rather than interpolating them directly into shell commands.
- Use `scripts/auto_pipeline.py` and its sub-tools (`prep.py`, `names.py`, `state.py`, `clean.py`, `check.py`, `build_typst.py`) for deterministic preprocessing, incremental glossary-drift planning, hard-gate QA, and Typst publishing.
