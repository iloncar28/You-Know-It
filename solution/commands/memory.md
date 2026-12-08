---
description: Show what the project memory has kept (active, stale, recently ended) and audit CLAUDE.md
allowed-tools: Bash(python3:*)
---
Current memory:

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/nsit.py" list --ended`

CLAUDE.md audit:

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/nsit.py" audit`

Summarise this for the person in a few lines. Point out anything stale, anything about to end, and offer to fix what is wrong.
