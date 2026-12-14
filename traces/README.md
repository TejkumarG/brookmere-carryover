# Traces

Local Claude Code session records for this task: the main session and all sub-agent sessions, with every tool call and result in Claude Code's native JSONL format.

## Regenerate
    python3 traces/redact/build_traces.py

Options: `--projects-root DIR` (default `~/.claude/projects`), `--match STR ...` (default: `brookmere` and the main session id). A session file is included if its file name or content matches; its sub-agent directory is then included in full. The script is safe to re-run: it deletes and rebuilds `traces/claude-code/`, `MANIFEST.csv` and `redact/REDACTIONS.csv`. Re-run it after the last session activity, since sessions are still growing until then.

## Contents
- `claude-code/` : copies of the session files, same layout as `~/.claude/projects/` (`<session>.jsonl`, `<session>/subagents/agent-*.jsonl` and `agent-*.meta.json`).
- `MANIFEST.csv` : path, tool and version, session ID, start and end time (earliest and latest `timestamp` in the file), SHA-256 of the file as stored here. Sub-agent session IDs are shown as `<parent session>/<agent id>`. The version is the one recorded in the session lines, which can differ from the currently installed CLI.
- `redact/build_traces.py`, `redact/patterns.json` : the build and redaction script. Patterns are stored as SHA-256 hashes, so the redacted value is not in the repository.
- `redact/REDACTIONS.csv` : every redaction (file, line number, label, count). Only the user's email address is redacted, replaced with `[REDACTED]`. Nothing else is edited.
- `OFFLINE.md` : declaration of unrecorded work and other tools (needs the author's input).

## Retention warning
Claude Code deletes old local sessions according to `cleanupPeriodDays` in `~/.claude/settings.json` (default 30 days). Raise it before the sessions age out, and keep a copy of `~/.claude/projects/` until submission. This tooling does not change that setting.
