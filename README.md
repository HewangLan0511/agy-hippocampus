# `agy-hippocampus`

English · **[简体中文](./README.zh-CN.md)**

A **zero-dependency, local-first, Obsidian-compatible long-term memory plugin (v2.0)** for **Google Antigravity**, modeled after human memory consolidation: *Forward Session Capture -> Progressive 48h Working Memory -> Anti-Bloat Dual Cards (Locked Core + Top-5 Radar) -> Deterministic Core-Card Growth -> Clue-Triggered Flashback -> Nightly Sleep Consolidation*.

---

## Why `agy-hippocampus` v2.0?

- **Zero External Dependencies & Zero Persistent MCP Overhead**: Pure Python 3.10+ standard library (`sqlite3`, `json`, `zipfile`, `pathlib`). No vector DB, no background daemon, no external LLM API keys, and zero permanent MCP tool token bloat.
- **Anti-Bloat Dual-Card Surface Memory (`00-Core.md` + `00-Radar.md`)**:
  - **`00-Core.md` (Locked, Hard Cap <= 800 chars)**: Stable identity, environment, hard preferences, and distilled capabilities. Nightly/weekly automations are strictly forbidden from rewriting it, eliminating prompt drift and bloat.
  - **`00-Radar.md` (Deterministic Top-5 Active Projects)**: Rebuilt by `memory_tool.py build-radar --top 5`. Projects beyond Top 5 stay safely shelved in `02-Projects/` without bloating the system prompt and surface automatically when mentioned.
  - *100% backward compatible*: existing v1 vaults using `00-Impressions.md` keep working automatically until migrated.
- **Deterministic Core-Card Growth System ("AI Listens, Script Accounts")**:
  - Observed habits/preferences are logged to `01-Profile/core-candidates.json` (with auto-rendered `core-candidates.md`) via `memory_tool.py candidate-record` across 4 categories (`expression`, `debugging`, `engineering`, `collaboration`), distinguishing `global` vs `project` scope and `add` vs `revise` actions.
  - **Anti-spam promotion gate**: Requires **>= 2 distinct days AND >= 2 distinct sessions** to promote from `observing` to `ready`, with automatic 21-day single-hit expiry, 60-day dismissal cooldown, 7-day quiet snooze if ignored, 15-item active cap, and 800-char `core-check` enforcement.
- **Forward Data Flow & 48h Live Cross-Session Working Memory**:
  - **Sharded Inbox (`98-Inbox/YYYY-MM-DD/<convId8>.jsonl`)**: `Stop` hook captures denoised turns per conversation shard, eliminating concurrent multi-window write races.
  - **Progressive Temporal Resolution**: `SessionStart` loads the last 48h of other windows' activity (seamless across nightly `98-Inbox/processed/` rotation) — `< 2h` detailed (user-centric), `2–24h` compact one-liner, `24–48h` brief fallback within a 700-char budget.
  - **Parallel-Window Live Delta Sync**: `PreInvocation` uses a lightweight stat-only mtime check to incrementally sync new turns from other open windows with **0 injection / 0 disk writes** when nothing changed or during steady-state tool loops (`invocationNum > 0`).
  - **`/compact` Self-Healing + Self-Turn Recovery**: Automatically detects context compaction checkpoints, re-anchors `00-Core.md` + `00-Radar.md`, and recovers the current session's last 2 user turns.
- **Single-Shot Keyword & Colloquial Alias Flashbacks**: Frontmatter `aliases` and `keywords` let shelved projects, decisions, and archives surface immediately on natural-language cues (<= 2 items, <= 900 chars, deduplicated per conversation).
- **Subagent & Swarm Isolation + Strict Fail-Open**: Read-only SQLite protobuf probe skips background subagents / Swarm workers across all three hooks; atomic `os.replace` writes and top-level fail-open guards ensure normal chats are never blocked.
- **No Unconfirmed Cold Archival**: `decay` defaults to dry-run and explicitly guards against moving active projects to `99-Archive/` without user approval.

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
├── 00-Core.md                         # Locked core card (<= 800 chars, user-approved only)
├── 00-Radar.md                        # Auto-generated Top-5 active project radar
├── 01-Profile/
│   ├── preferences.md                 # Detailed environment & coding habits (pinned)
│   ├── core-candidates.json           # Source of truth for core-card growth accounting
│   └── core-candidates.md             # Auto-rendered human-readable observation pool
├── 02-Projects/                       # Active project notes (with summary & colloquial aliases)
├── 03-Decisions/
│   └── README.md                      # Cross-project architectural decisions & pitfalls (pinned)
├── 04-Daily/                          # Nightly sleep-consolidation logs (YYYY-MM-DD.md)
├── 98-Inbox/                          # Sharded Stop-hook captures + per-conv runtime shards
│   ├── YYYY-MM-DD/<convId8>.jsonl
│   ├── runtime/<convId>.json
│   └── processed/
└── 99-Archive/                        # Confirmed cold memories (searchable & auto-revivable)
```

---

## CLI Reference (`scripts/memory_tool.py`)

```bash
python scripts/memory_tool.py init                          # Seed dual-card vault templates
python scripts/memory_tool.py build-radar --top 5           # Rebuild 00-Radar.md deterministically
python scripts/memory_tool.py core-check                    # Verify 00-Core.md <= 800 chars
python scripts/memory_tool.py candidate-list                # List active growth candidates
python scripts/memory_tool.py candidate-record \
  --category engineering --scope global --action add \
  --rule "Prefer uv for new Python projects" \
  --evidence "always use uv" --session a1b2c3d4             # Record/merge an observed habit
python scripts/memory_tool.py candidate-decide \
  --id engr-123456 --decision promote                       # promote / dismiss / snooze
python scripts/memory_tool.py candidate-gc                  # Expire stale observations & cooldowns
python scripts/memory_tool.py search "keyword"              # Weight/recency-ranked search
python scripts/memory_tool.py rank                          # Show effective heat table
python scripts/memory_tool.py touch "99-Archive/foo.md"     # Refresh recency (2x auto-revives)
python scripts/memory_tool.py decay                         # Dry-run half-life decay check
python scripts/memory_tool.py inbox-dump                    # View pending flat/sharded 98-Inbox
python scripts/memory_tool.py inbox-clear                   # Move processed inbox to processed/
python scripts/memory_tool.py commit "memo: sync"           # Commit local Git snapshot
python scripts/memory_tool.py pack-backup                   # Create zip backup (+ GEMINI.md)
```

---

## Recommended Antigravity Automations

Create two scheduled tasks in Antigravity's **Automations** panel:

1. **Nightly Sleep Consolidation (Daily 23:00)**
   > Activate the `agy-hippocampus` skill: run `memory_tool.py inbox-dump`, consolidate updates by semantic topic into `01-Profile/`, `02-Projects/` (with `summary` & `aliases`), and `03-Decisions/` without modifying `00-Core.md`. Log any recurring user habits via `candidate-record`, run `candidate-gc` and `build-radar --top 5`, write `04-Daily/YYYY-MM-DD.md`, then run `inbox-clear`, `commit`, and `pack-backup`.
2. **Weekly Review & Decay Dry-Run (Sunday 23:30)**
   > Activate the `agy-hippocampus` skill: run `memory_tool.py decay` (dry-run only — never auto-archive unconfirmed active projects), run `candidate-gc`, `build-radar --top 5`, `core-check`, and `commit`.

---

## Development & Tests

```bash
python -m unittest discover -s tests -v
```

---

## Credits & License

Hook state-machine patterns (read-only SQLite subagent/checkpoint detection, single-shot flashback deduplication, and sharded fail-open runtime) were inspired by [SparkBubble/agy-soul](https://github.com/SparkBubble/agy-soul).

Released under the [MIT License](./LICENSE).
