---
name: agy-hippocampus
description: Manage a local-first, Obsidian-compatible cross-project memory vault (default ~/AgyMemory or $AGY_MEMORY_VAULT). Activate when searching past project details, recording preference candidates or decisions, consolidating sharded 98-Inbox, refreshing 00-Radar.md, running half-life decay/archival, or creating portable vault backups.
---

# AGY Hippocampus (`agy-hippocampus` · v2.1)

## Vault Structure (`~/AgyMemory` or `$AGY_MEMORY_VAULT`)
- `00-Core.md`: Locked core card (hard cap <= 800 chars). Auto-loaded on `SessionStart` and `/compact`. Nightly/weekly consolidations must NEVER overwrite it; changes require explicit user approval via the observation pool.
- `00-Radar.md`: Deterministically generated Top-5 active project radar (`memory_tool.py build-radar --top 5`). Do NOT hand-edit; projects beyond Top 5 stay safely shelved in `02-Projects/` and surface via keyword/alias flashbacks.
- `01-Profile/preferences.md`: Detailed environment, coding habits, and aesthetic preferences (`pinned: true`).
- `01-Profile/core-candidates.json` (+ auto-rendered `core-candidates.md`): Deterministic observation pool for core-card growth (`observing` -> `ready` after >= 2 distinct days AND >= 2 distinct sessions).
- `02-Projects/<project>.md`: Active project notes with YAML frontmatter (`summary`, `aliases`, `keywords`, `last_touched`, `capability`, `status`, optional `until: YYYY-MM-DD`).
- `03-Decisions/README.md`: Cross-project architectural decisions and pitfall logs (`pinned: true`, supports inline `[until:YYYY-MM-DD]`).
- `04-Daily/YYYY-MM-DD.md`: Nightly consolidation logs.
- `98-Inbox/YYYY-MM-DD/<convId8>.jsonl`: Per-conversation sharded denoised conversation snippets captured by the `Stop` hook (archived to `98-Inbox/processed/` after consolidation; 100% compatible with legacy flat `*.jsonl`).
- `99-Archive/`: Cold memories demoted only after user confirmation (never hard-deleted; still searchable and auto-revivable).

## CLI Commands (`scripts/memory_tool.py`)
```bash
# Initialize dual-card vault templates (non-destructive)
python scripts/memory_tool.py init

# Hybrid keyword + optional semantic search / fuzzy recall / heat table
python scripts/memory_tool.py search "<keyword or phrase>"
python scripts/memory_tool.py recall "<natural-language clue>"
python scripts/memory_tool.py rank

# Optional bring-your-own-ONNX semantic index (auto-updated by build-radar when configured)
python scripts/memory_tool.py index-status
python scripts/memory_tool.py index-build [--force]

# Deterministically rebuild Top-5 radar & verify 00-Core.md 800-char budget
python scripts/memory_tool.py build-radar --top 5
python scripts/memory_tool.py core-check

# Core-card growth observation pool (AI listens, script accounts)
python scripts/memory_tool.py candidate-list --status active
python scripts/memory_tool.py candidate-record --category engineering --scope global --action add \
  --rule "Prefer uv for new Python projects" --evidence "use uv by default" --session a1b2c3d4
python scripts/memory_tool.py candidate-decide --id engr-123456 --decision promote   # or dismiss / snooze
python scripts/memory_tool.py candidate-gc

# Refresh last_touched (touching an archived note twice auto-revives it)
python scripts/memory_tool.py touch "02-Projects/<project>.md"

# Preview half-life decay (NEVER pass --apply without explicit user confirmation)
python scripts/memory_tool.py decay
python scripts/memory_tool.py decay --apply

# Inspect and archive pending 98-Inbox items (flat & sharded)
python scripts/memory_tool.py inbox-dump
python scripts/memory_tool.py inbox-clear

# Local Git snapshot & portable zip backup (includes _persona/GEMINI.md by default)
python scripts/memory_tool.py commit "memo: nightly consolidation"
python scripts/memory_tool.py pack-backup
```

## Guardrails & Invariants
- **No silent edits to `00-Core.md`**: Always record observed habits into `core-candidates.json` first; only engrave into `00-Core.md` after user confirmation, and keep `core-check` <= 800 chars.
- **Zero-nagging confirmation**: Surface at most 2 `ready` candidates on matching topics or non-urgent chat; if the user ignores them, immediately run `candidate-decide --decision snooze` (7-day quiet period).
- **No unconfirmed cold archival**: Weekly review runs `memory_tool.py decay` (dry-run) to report stale candidates; never auto-move active projects to `99-Archive/` without user approval.
- **Never hard-delete**: All demotions go to `99-Archive/` with a Git snapshot.
