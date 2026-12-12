# `agy-hippocampus`

English · **[简体中文](./README.zh-CN.md)**

A **zero-dependency, local-first, Obsidian-compatible long-term memory plugin (v2.1)** for **Google Antigravity**, modeled after human memory consolidation: *Forward Session Capture -> Progressive 48h Working Memory -> Anti-Bloat Dual Cards (Locked Core + Top-5 Radar) -> Deterministic Core-Card Growth -> Hybrid Clue & Optional Semantic Flashback + 1-Hop Associations -> Nightly Sleep Consolidation*.

---

## Why `agy-hippocampus` v2.1?

- **Zero External Dependencies by Default & Zero Persistent MCP Overhead**: Core features use pure Python 3.10+ standard library (`sqlite3`, `json`, `zipfile`, `pathlib`). No vector DB, no background daemon, no external LLM API keys, and zero permanent MCP tool token bloat.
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
- **Single-Shot Hybrid Flashback & 1-Hop Associations (Optional BYOM ONNX)**:
  - **Stage 1 (0ms, always on)**: High-precision keyword & colloquial `aliases` matching from YAML frontmatter.
  - **Stage 2 (optional, on-demand)**: When no keyword hits and you have configured a local ONNX embedding model, falls back to offline semantic retrieval with strict cosine + top-1/top-2 margin anti-noise gating.
  - **Stage 3 (<2ms, pure SQLite)**: Follows precomputed Obsidian `[[wikilinks]]` and strong semantic/tag edges to surface at most **1 gentle 1-hop related memory** without loading ONNX.
  - **Temporary `until` Expiry**: Add `until: YYYY-MM-DD` to note frontmatter or `[until:YYYY-MM-DD]` to decision bullets so time-boxed items automatically retire from radar and flashbacks after that date (files are never deleted).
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

### 2. Optional: Enable Offline Semantic Recall & 1-Hop Associations (Bring Your Own Model)

The plugin works 100% out of the box with zero third-party packages. No model binaries are bundled in this repository — if you want fuzzy natural-language semantic recall and 1-hop associations, pick any lightweight ONNX sentence-embedding model for your language:

1. **Install the optional local inference packages**:
   ```bash
   pip install numpy onnxruntime tokenizers
   ```
2. **Download your preferred ONNX embedding model** (needs `model.onnx` or `onnx/model_quantized.onnx` + `tokenizer.json`):
   - **Chinese**: `Xenova/bge-small-zh-v1.5` (~24 MB quantized)
   - **English**: `Xenova/bge-small-en-v1.5` (~33 MB quantized)
   - **Multilingual**: `Xenova/multilingual-e5-small` (~118 MB quantized)
3. **Place the model files** in `~/.gemini/config/plugins/agy-hippocampus/models/` **or** point `AGY_EMBED_MODEL_DIR` to your model folder.
   - Optional overrides: `AGY_EMBED_QUERY_PREFIX` (auto-detected for `bge`/`e5` by default) and `AGY_EMBED_POOLING` (`cls` or `mean`, auto-detected).
4. **Build the derived index** (stored inside `98-Inbox/runtime/semantic_index.sqlite`, automatically excluded from Git and backups, and incrementally refreshed by `build-radar`):
   ```bash
   python ~/.gemini/config/plugins/agy-hippocampus/scripts/memory_tool.py index-build
   python ~/.gemini/config/plugins/agy-hippocampus/scripts/memory_tool.py index-status
   ```
   If the model folder is ever removed, `agy-hippocampus` silently falls back to zero-dependency keyword/alias mode.

### 3. Uninstall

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
python scripts/memory_tool.py search "keyword or phrase"    # Hybrid keyword + optional semantic search (--lexical for keyword-only)
python scripts/memory_tool.py recall "fuzzy clue"           # Semantic recall + 1-hop associations
python scripts/memory_tool.py index-build [--force]         # Build/refresh optional local ONNX semantic index
python scripts/memory_tool.py index-status                  # Check optional model & index cache status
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
