# Improve the plugin, review it, rename to You Know It

**Their words:**
It is not good enough, improve it with best of your knowledge. Use agents to verify for issues or quality and upgrade it to better version. Change the name to You Know It

**What I did:**
I have no tool for starting separate agents in this chat, so I did the review myself in two passes and said so to the person. I attacked my own code with an adversarial test file and found real bugs: CLAUDE.md lines like "Don't forget to run X" or "Never skip X" would have blocked X, non-object hook input crashed the dispatcher, and a freshly made tag could still be blocked for up to 20 seconds. I fixed those, added an `allow` escape hatch, moving a misplaced CLAUDE.md line into a scoped rule, retirement of never-used entries, quieter Stop nudges, and a shorter usage text. I renamed the plugin to you-know-it and updated the README. Both test files pass. I still could not run Claude Code itself here.

**Files changed:** solution/scripts/core.py, solution/scripts/hook.py, solution/scripts/nsit.py, solution/hooks/hooks.json, solution/.claude-plugin/plugin.json, solution/skills/project-memory/SKILL.md, solution/commands/memory.md, tests/test_scenarios.py, tests/test_adversarial.py, README.md, .claude-plugin/marketplace.json

**Where it stands:** done in this chat; still to be tried in a real Claude Code session by the person.
