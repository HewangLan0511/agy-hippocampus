# `agy-hippocampus`

English · **[简体中文](./README.zh-CN.md)**

A **zero-dependency, local-first, Obsidian-compatible long-term memory plugin** for **Google Antigravity** modeled after human memory consolidation (*Surface Impressions + Cue-Triggered Flashback + Nightly Sleep Consolidation + Half-Life Decay & Capability Distillation*).

---

## Why `agy-hippocampus`?

- **Zero External Dependencies & Zero Persistent MCP Overhead**: Pure Python 3.10+ standard library (`sqlite3`, `json`, `zipfile`, `pathlib`). No vector DB, no background daemon, no external LLM API keys, and zero permanent MCP tool token bloat.
- **Three-Layer Human Memory Model**:
  1. **Surface Impressions (`00-Impressions.md`, ≤ 2000 chars)**: Auto-loaded on `SessionStart` and automatically re-anchored after `/compact` context compaction.
  2. **Single-Shot Deduplicated Flashback (`PreInvocation`)**: When your message mentions a known project, pitfall decision, or archived note, a compact snippet is surfaced immediately (≤ 2 items, ≤ 900 chars, deduplicated per conversation) — zero extra tool round-trips, and **0 injection / 0 disk writes** on steady-state tool loops (`invocationNum > 0`) to preserve KV cache.
  3. **Incremental Capture & Sleep Consolidation (`Stop` + `memory_tool.py`)**: Every turn's denoised summary is appended to `98-Inbox/` via per-conversation sharded cursors. Pair with Antigravity Automations (e.g., nightly at 23:00) to consolidate into Markdown notes, run half-life decay, distill capabilities, and create Git/zip snapshots.
- **Subagent & Swarm Isolation**: Read-only SQLite protobuf probe detects background subagents / Swarm workers and skips all three hooks automatically so subagents don't waste tokens or pollute `98-Inbox/`.
- **Single-Writer Concurrency & Strict Fail-Open**: Per-conversation sharded runtime files (`98-Inbox/runtime/<convId>.json`) written via same-directory atomic `os.replace`. Every hook wraps execution in top-level `try/except` emitting `{}` on failure so normal chats are never blocked.
- **Portable Persona + Memory Backup**: `memory_tool.py pack-backup` zips your vault alongside `~/.gemini/config/GEMINI.md` (`_persona/GEMINI.md` + `_persona/RESTORE.md`) so moving to a new machine restores both memory and persona cleanly.

---

## Quick Start

### 1. Install

Requires **Python 3.10+** and **Google Antigravity**.

```bash
git clone https://github.com/HewangLan0511/agy-hippocampus.git
cd agy-hippocampus

# Pure-copy install into ~/.gemini/config/plugins/agy-hippocampus
# and seed your Obsidian vault at ~/AgyMemory (non-destructive)
python scripts/install.py
```

Custom vault path (optional):

```bash
# Set AGY_MEMORY_VAULT in your environment, e.g. D:\MyMemory or ~/Documents/AgyMemory
python scripts/install.py --vault ~/Documents/AgyMemory
```

Open your vault folder (`~/AgyMemory`) directly in **Obsidian** to browse, edit, and graph-view all memories as plain Markdown.

### 2. Uninstall

```bash
python scripts/install.py --uninstall
```

> Uninstalling only removes `~/.gemini/config/plugins/agy-hippocampus`. Your Obsidian memory vault is **never deleted**.

---

## Vault Layout

```text
~/AgyMemory/ (or $AGY_MEMORY_VAULT)
├── 00-Impressions.md        # Compact surface card (<= 2000 chars, auto-injected)
├── 01-Profile/
│   └── preferences.md       # Environment, coding habits, preferences (pinned)
├── 02-Projects/             # Active project notes (half-life: 30 days)
├── 03-Decisions/
│   └── README.md            # Cross-project architectural decisions & pitfalls (pinned)
├── 04-Daily/                # Nightly sleep-consolidation logs (YYYY-MM-DD.md)
├── 98-Inbox/                # Denoised incremental Stop-hook captures + runtime shards
│   ├── runtime/<convId>.json
│   └── processed/
└── 99-Archive/              # Cold memories demoted by decay (searchable & auto-revivable)
```

---

## CLI Reference (`scripts/memory_tool.py`)

```bash
python scripts/memory_tool.py init                       # Seed vault templates
python scripts/memory_tool.py search "keyword"           # Weight/recency-ranked search
python scripts/memory_tool.py rank                       # Show effective heat table
python scripts/memory_tool.py touch "99-Archive/foo.md"  # Refresh recency (2x auto-revives)
python scripts/memory_tool.py decay                      # Dry-run half-life decay check
python scripts/memory_tool.py decay --apply              # Demote cold notes to 99-Archive/
python scripts/memory_tool.py inbox-dump                 # View pending 98-Inbox entries
python scripts/memory_tool.py inbox-clear                # Move processed inbox to processed/
python scripts/memory_tool.py commit "memo: sync"        # Commit local Git snapshot
python scripts/memory_tool.py pack-backup                # Create zip backup (+ GEMINI.md)
```

---

## Recommended Antigravity Automations

Create two scheduled tasks in Antigravity's **Automations** panel:

1. **Nightly Sleep Consolidation (Daily 23:00)**
   > Activate the `agy-hippocampus` skill: run `memory_tool.py inbox-dump`, consolidate meaningful updates into `01-Profile/`, `02-Projects/`, `03-Decisions/`, and `00-Impressions.md` (keep `<= 2000` chars), write today's summary in `04-Daily/YYYY-MM-DD.md`, run `inbox-clear`, `commit`, and `pack-backup`.
2. **Weekly Decay & Capability Distillation (Sunday 23:30)**
   > Activate the `agy-hippocampus` skill: run `memory_tool.py decay --apply` to demote stale notes to `99-Archive/`, distill their `capability` tags into `00-Impressions.md`, and run `commit`.

---

## Development & Tests

```bash
python -m unittest discover -s tests -v
```

---

## Credits & License

Hook state-machine patterns (read-only SQLite subagent/checkpoint detection, single-shot flashback deduplication, and sharded fail-open runtime) were inspired by [SparkBubble/agy-soul](https://github.com/SparkBubble/agy-soul).

Released under the [MIT License](./LICENSE).
