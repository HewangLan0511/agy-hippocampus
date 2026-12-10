---
name: agy-hippocampus
description: Manage a local-first, Obsidian-compatible cross-project memory vault (default ~/AgyMemory or $AGY_MEMORY_VAULT). Activate when searching past project details, recording preferences or decisions, consolidating 98-Inbox, running half-life decay/archival, or creating vault backups.
---

# AGY Hippocampus (`agy-hippocampus`)

## Vault Structure (`~/AgyMemory` or `$AGY_MEMORY_VAULT`)
- `00-Impressions.md`: Compact surface impression card (≤ 2000 chars), auto-loaded on `SessionStart` and re-anchored after `/compact`. Keep each item to one line + `[[wikilink]]`.
- `01-Profile/preferences.md`: User environment, coding habits, and aesthetic preferences.
- `02-Projects/<project>.md`: Active project notes (paths, architecture, pitfalls, status).
- `03-Decisions/README.md`: Cross-project architectural decisions and pitfall logs.
- `04-Daily/YYYY-MM-DD.md`: Nightly consolidation logs.
- `98-Inbox/`: Denoised incremental conversation snippets captured by the `Stop` hook (archived to `98-Inbox/processed/` after consolidation).
- `99-Archive/`: Cold memories demoted by half-life decay (never hard-deleted; still searchable and auto-revivable).

## CLI Commands (`scripts/memory_tool.py`)
```bash
# Initialize vault templates (non-destructive)
python scripts/memory_tool.py init

# Search ranked by weight & recency
python scripts/memory_tool.py search "<keyword>"

# View effective heat ranking across all notes
python scripts/memory_tool.py rank

# Refresh last_touched (touching an archived note twice auto-revives it)
python scripts/memory_tool.py touch "02-Projects/<project>.md"

# Preview or apply half-life decay (demotes cold notes to 99-Archive/)
python scripts/memory_tool.py decay
python scripts/memory_tool.py decay --apply

# Inspect and archive pending 98-Inbox items
python scripts/memory_tool.py inbox-dump
python scripts/memory_tool.py inbox-clear

# Local Git snapshot & portable zip backup (includes _persona/GEMINI.md by default)
python scripts/memory_tool.py commit "memo: nightly consolidation"
python scripts/memory_tool.py pack-backup
```

## Half-Life Decay & Capability Distillation
- **Frontmatter**: `category` (`preference` / `decision` / `project` / `task`), `weight` (1–5), `last_touched` (`YYYY-MM-DD`), `pinned` (`true`/`false`), `capability` (one-line distilled skill tag).
- **Half-lives**: `task` = 7 days, `project` = 30 days, `preference`/`decision` = `pinned: true` by default. Formula: `score = weight * 0.5^(delta_days / half_life)`.
- **Distill before demoting**: Before archiving a finished project into `99-Archive/`, distill its core capability keywords into `00-Impressions.md` so future sessions retain awareness of your skill set without context bloat.
- **Safety invariant**: Never hard-delete notes; always demote to `99-Archive/` and commit a Git snapshot.
