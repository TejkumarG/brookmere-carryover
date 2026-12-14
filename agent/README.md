# Agent setup for brookmere-carryover

A lean Claude Code setup so another engineer can reproduce how this work was done.

## Included
- `CLAUDE.md`: project instructions (safety policy, determinism rules, verification workflow).
- `commands/carry-run.md`: `/carry-run <pack>` runs the tool and summarises summary.json and the queue.
- `commands/carry-eval.md`: `/carry-eval` runs tests and the evaluation and flags regressions against the committed results.
- `commands/rehearse-v3.md`: `/rehearse-v3` builds a synthetic v3 pack and runs the chain.
- `settings.json`: a PostToolUse hook (Edit|Write) and a small permissions allowlist.
- `hooks/run_tests_on_edit.sh`: runs the unit tests only when a file under carryover/ or tests/ is edited. Failures go to stderr with exit code 2 so the agent sees them.
- `install.sh`: copies the above into the repo.

## Install
From the repo root:

```sh
./agent/install.sh
```

This copies settings, commands and hooks into `.claude/`, and copies `CLAUDE.md` to the repo root only if none exists. It is safe to run again. Note that settings.json in `.claude/` is overwritten on each run.

## Requirements
Claude Code and Python 3.10 or later. The hook script uses POSIX sh and python3 only (no jq).

## Not needed
No MCP server, no network access and no paid service.
