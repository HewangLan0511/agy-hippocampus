#!/usr/bin/env python3
"""Shared utilities for agy-hippocampus v2.0 hooks:
- Cross-platform vault resolution ($AGY_MEMORY_VAULT or ~/AgyMemory)
- Dual-card anti-bloat surface memory (00-Core.md locked + 00-Radar.md auto Top-N, legacy fallback)
- L1 sliding 48h cross-session working memory with progressive temporal resolution
- Sharded 98-Inbox/YYYY-MM-DD/<convId>.jsonl reader (backward compatible with flat files)
- Per-conversation sharded runtime state with atomic writes (single-writer safe)
- Read-only SQLite / transcript probes for subagent detection & /compact checkpoints
- Strict Fail-Open stdin/stdout JSON helpers
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any


def get_vault_dir() -> Path:
    env_val = os.environ.get("AGY_MEMORY_VAULT", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return Path.home() / "AgyMemory"


VAULT_DIR = get_vault_dir()
CORE_FILE = VAULT_DIR / "00-Core.md"
RADAR_FILE = VAULT_DIR / "00-Radar.md"
IMPRESSIONS_FILE = VAULT_DIR / "00-Impressions.md"
CANDIDATES_JSON_FILE = VAULT_DIR / "01-Profile" / "core-candidates.json"
INBOX_DIR = VAULT_DIR / "98-Inbox"
PROCESSED_INBOX_DIR = INBOX_DIR / "processed"
LEGACY_CURSOR_FILE = INBOX_DIR / ".cursor.json"
RUNTIME_DIR = INBOX_DIR / "runtime"

MAX_CORE_CHARS = 800
MAX_IMPRESSIONS_CHARS = 2500
MAX_WORKING_MEMORY_CHARS = 700
MAX_DELTA_WM_CHARS = 500
WORKING_MEMORY_WINDOW_SEC = 48 * 3600
MAX_RUNTIME_FILES = 200
CHECKPOINT_STEP_TYPE = 23
SQLITE_TIMEOUT_SEC = 0.05
TRANSCRIPT_FULL_SCAN_MAX_BYTES = 1024 * 1024
TRANSCRIPT_TAIL_BYTES = 512 * 1024

SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
WHITESPACE_RE = re.compile(r"\s+")


def read_stdin_event() -> dict[str, Any]:
    """Read and parse hook JSON payload from stdin. Returns {} on empty/error."""
    try:
        if sys.stdin.isatty():
            return {}
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def emit_json(payload: dict[str, Any] | None = None) -> None:
    """Emit strict ASCII-safe JSON to stdout."""
    print(json.dumps(payload or {}, ensure_ascii=True))


def safe_conv_filename(conv_id: str) -> str:
    cleaned = SAFE_ID_RE.sub("_", (conv_id or "").strip())[:96]
    return cleaned or "unknown"


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write JSON via a same-directory temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        except Exception:
            pass


def runtime_path(conv_id: str) -> Path:
    return RUNTIME_DIR / f"{safe_conv_filename(conv_id)}.json"


def read_runtime(conv_id: str) -> dict[str, Any]:
    """Read per-conversation sharded runtime JSON. Fail-open returns {}."""
    if not conv_id:
        return {}
    p = runtime_path(conv_id)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_runtime(conv_id: str, state: dict[str, Any]) -> None:
    """Atomically write per-conversation runtime state and lazily prune old shards."""
    if not conv_id:
        return
    state = dict(state)
    state["conversation_id"] = conv_id
    state["updated_at"] = int(time.time())
    atomic_write_json(runtime_path(conv_id), state)
    _prune_runtime_shards()


def _prune_runtime_shards() -> None:
    try:
        if not RUNTIME_DIR.is_dir():
            return
        files = list(RUNTIME_DIR.glob("*.json"))
        if len(files) <= MAX_RUNTIME_FILES:
            return
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        for old in files[MAX_RUNTIME_FILES:]:
            try:
                old.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


def load_legacy_cursor(conv_id: str) -> int:
    """Fallback reader for legacy 98-Inbox/.cursor.json."""
    if not conv_id or not LEGACY_CURSOR_FILE.is_file():
        return -1
    try:
        data = json.loads(LEGACY_CURSOR_FILE.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict) and conv_id in data:
            return int(data[conv_id])
    except Exception:
        pass
    return -1


# ---------------------------------------------------------------------------
# Minimal zero-dependency protobuf wire-format reader (for subagent metadata)
# ---------------------------------------------------------------------------

def _read_varint(buf: bytes, offset: int) -> tuple[int, int]:
    val = 0
    shift = 0
    i = offset
    n = len(buf)
    while i < n and (i - offset) < 10:
        b = buf[i]
        i += 1
        if (i - offset) == 10 and b > 1:
            raise ValueError("Invalid 64-bit varint")
        val |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return val, i
        shift += 7
    raise ValueError("Truncated varint")


def _parse_protobuf_fields(buf: bytes) -> dict[int, list[int | bytes]]:
    fields: dict[int, list[int | bytes]] = {}
    i = 0
    n = len(buf)
    while i < n:
        try:
            tag, i = _read_varint(buf, i)
            fn = tag >> 3
            wt = tag & 7
            if fn <= 0:
                break
            bucket = fields.setdefault(fn, [])
            if wt == 0:
                val, i = _read_varint(buf, i)
                bucket.append(val)
            elif wt == 1:
                if i + 8 > n:
                    break
                bucket.append(buf[i : i + 8])
                i += 8
            elif wt == 2:
                length, i = _read_varint(buf, i)
                if length < 0 or i + length > n:
                    break
                bucket.append(buf[i : i + length])
                i += length
            elif wt == 5:
                if i + 4 > n:
                    break
                bucket.append(buf[i : i + 4])
                i += 4
            else:
                break
        except Exception:
            break
    return fields


def _has_non_empty_pb_field(fields: dict[int, list[int | bytes]], field_num: int) -> bool:
    for v in fields.get(field_num, ()):
        if isinstance(v, (bytes, bytearray)) and len(v) > 0:
            return True
        if isinstance(v, int) and v != 0:
            return True
    return False


def resolve_conversation_db_path(conv_id: str, event: dict[str, Any]) -> Path | None:
    """Resolve <appDataDir>/conversations/<convId>.db from hook payload or defaults."""
    if not conv_id:
        return None
    candidates: list[Path] = []

    for key in ("artifactDirectoryPath", "transcriptPath"):
        raw = event.get(key)
        if isinstance(raw, str) and raw.strip():
            p = Path(raw.strip())
            for parent in [p, *p.parents]:
                if parent.name.lower() == "brain":
                    candidates.append(parent.parent / "conversations" / f"{conv_id}.db")
                    break

    home = Path.home()
    candidates.append(home / ".gemini" / "antigravity" / "conversations" / f"{conv_id}.db")
    candidates.append(home / ".gemini" / "antigravity-ide" / "conversations" / f"{conv_id}.db")
    candidates.append(home / ".gemini" / "antigravity-cli" / "conversations" / f"{conv_id}.db")

    for c in candidates:
        try:
            if c.is_file():
                return c
        except Exception:
            continue
    return None


def scan_transcript_for_checkpoint(transcript_path: str) -> str:
    """Fallback scan of transcript.jsonl (tail 512KB max) for CHECKPOINT steps."""
    if not transcript_path:
        return ""
    p = Path(transcript_path)
    try:
        if not p.is_file():
            return ""
        size = p.stat().st_size
        if size <= 0:
            return ""
        is_partial = False
        with p.open("rb") as f:
            if size <= TRANSCRIPT_FULL_SCAN_MAX_BYTES:
                buf = f.read()
            else:
                read_len = min(size, TRANSCRIPT_TAIL_BYTES)
                f.seek(size - read_len)
                buf = f.read(read_len)
                is_partial = True
        if b"CHECKPOINT" not in buf:
            return ""
        lines = buf.decode("utf-8", errors="replace").splitlines()
        start = 1 if is_partial else 0
        highest = -1
        for i in range(start, len(lines)):
            line = lines[i]
            if "CHECKPOINT" not in line:
                continue
            try:
                parsed = json.loads(line)
            except Exception:
                continue
            if not isinstance(parsed, dict) or parsed.get("type") != "CHECKPOINT":
                continue
            src = parsed.get("source")
            if src is not None and src != "SYSTEM":
                continue
            idx = parsed.get("step_index")
            if idx is None:
                idx = parsed.get("stepIndex")
            try:
                idx_num = int(idx) if idx is not None else i
            except (TypeError, ValueError):
                idx_num = i
            if idx_num > highest:
                highest = idx_num
        return f"checkpoint:{highest}" if highest >= 0 else ""
    except Exception:
        return ""


def read_conversation_signals(
    event: dict[str, Any],
    *,
    check_subagent: bool = True,
    check_compact: bool = True,
) -> dict[str, Any]:
    """Read-only probe for subagent status and latest /compact checkpoint marker."""
    signals: dict[str, Any] = {
        "is_subagent": False,
        "compact_marker": "",
    }

    if check_subagent and isinstance(event.get("isSubagent"), bool):
        signals["is_subagent"] = bool(event["isSubagent"])
        check_subagent = False

    conv_id = str(event.get("conversationId") or "").strip()
    transcript_path = str(event.get("transcriptPath") or "").strip()
    sqlite_compact_checked = False

    if (check_subagent or check_compact) and conv_id:
        db_path = resolve_conversation_db_path(conv_id, event)
        if db_path is not None:
            conn = None
            try:
                uri = f"file:{db_path.as_posix()}?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=SQLITE_TIMEOUT_SEC)
                cur = conn.cursor()

                if check_subagent:
                    try:
                        cur.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trajectory_metadata_blob'"
                        )
                        if cur.fetchone():
                            cur.execute("SELECT data FROM trajectory_metadata_blob WHERE id = 'main'")
                            row = cur.fetchone()
                            if row and row[0]:
                                fields = _parse_protobuf_fields(bytes(row[0]))
                                # CortexTrajectoryMetadata: field 5 = parent_conversation_id, field 8 = subagent_spec
                                signals["is_subagent"] = (
                                    _has_non_empty_pb_field(fields, 5)
                                    or _has_non_empty_pb_field(fields, 8)
                                )
                    except Exception:
                        pass

                if check_compact:
                    try:
                        cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'")
                        if cur.fetchone():
                            cur.execute(
                                "SELECT idx FROM steps WHERE step_type = ? ORDER BY idx DESC LIMIT 1",
                                (CHECKPOINT_STEP_TYPE,),
                            )
                            row = cur.fetchone()
                            sqlite_compact_checked = True
                            if row and row[0] is not None:
                                signals["compact_marker"] = f"checkpoint:{int(row[0])}"
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

    if check_compact and not sqlite_compact_checked and transcript_path:
        signals["compact_marker"] = scan_transcript_for_checkpoint(transcript_path)

    return signals


def _clean_snippet(raw: str, max_len: int) -> str:
    text = MD_IMG_RE.sub("", raw or "")
    text = MD_LINK_RE.sub(r"\1", text)
    text = text.replace("**", "").replace("### ", "").replace("## ", "").replace("# ", "")
    text = WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > max_len:
        text = text[: max(1, max_len - 1)].rstrip() + "..."
    return text


def _load_ready_candidates_hint(max_items: int = 2) -> str:
    """Return a concise internal hint if any core-growth candidates are ready and not snoozed."""
    try:
        if not CANDIDATES_JSON_FILE.is_file():
            return ""
        data = json.loads(CANDIDATES_JSON_FILE.read_text(encoding="utf-8", errors="replace"))
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return ""
        today_str = datetime.date.today().isoformat()
        ready_items = []
        for it in items:
            if not isinstance(it, dict) or it.get("status") != "ready":
                continue
            snooze_until = str(it.get("snooze_until") or "").strip()
            if snooze_until and snooze_until > today_str:
                continue
            ready_items.append(it)
        if not ready_items:
            return ""
        ready_items.sort(key=lambda x: str(x.get("last_seen") or ""), reverse=True)
        lines = [
            "[Core-Card Growth Pending Confirmation (mention lightly only on a matching topic or non-urgent chat; if ignored, snooze 7 days without nagging)]"
        ]
        for it in ready_items[:max_items]:
            cid = str(it.get("id") or "")
            scope = str(it.get("scope") or "global")
            action = str(it.get("action") or "add")
            rule = _clean_snippet(str(it.get("rule") or ""), 55)
            lines.append(f"- [{cid}] ({scope}/{action}) {rule}")
        return "\n".join(lines)
    except Exception:
        return ""


def load_impressions_text(reason: str = "start") -> tuple[str, str]:
    """Load v2.0 dual cards (00-Core.md + 00-Radar.md), falling back to legacy 00-Impressions.md.

    Returns (formatted_message, sha256_hash).
    """
    sections: list[str] = []
    used_dual = False

    if CORE_FILE.is_file():
        core_txt = CORE_FILE.read_text(encoding="utf-8", errors="replace").strip()
        if core_txt:
            sections.append(core_txt)
            used_dual = True
    if RADAR_FILE.is_file():
        radar_txt = RADAR_FILE.read_text(encoding="utf-8", errors="replace").strip()
        if radar_txt:
            sections.append(radar_txt)
            used_dual = True

    if not used_dual and IMPRESSIONS_FILE.is_file():
        legacy_txt = IMPRESSIONS_FILE.read_text(encoding="utf-8", errors="replace").strip()
        if legacy_txt:
            sections.append(legacy_txt)

    if not sections:
        return "", ""

    content = "\n\n".join(sections).strip()
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    if len(content) > MAX_IMPRESSIONS_CHARS:
        content = (
            content[:MAX_IMPRESSIONS_CHARS].rstrip()
            + f"\n\n...(truncated; full files in {VAULT_DIR})"
        )

    if reason == "compact":
        header = (
            "[AGY Hippocampus · Core & Radar Re-anchored After /compact]\n"
            f"Context compaction detected. Re-anchored locked core card & dynamic radar from {VAULT_DIR}.\n\n"
        )
        return header + content, digest

    header = (
        "[AGY Hippocampus · Core & Radar Loaded]\n"
        f"Below are the locked core card and Top-N active project radar (local vault: {VAULT_DIR}). "
        "Do not recite them unprompted; read deeper notes on demand via flashback clues or memory_tool.py search.\n\n"
    )
    out = header + content
    ready_hint = _load_ready_candidates_hint(max_items=2)
    if ready_hint:
        out = out + "\n\n" + ready_hint
    return out, digest


# ---------------------------------------------------------------------------
# L1 Working Memory (v2.0): Recent cross-session sliding window (48h)
# - Reads 98-Inbox/ (flat & sharded YYYY-MM-DD/*.jsonl) + 98-Inbox/processed/
# - User-centric: prioritizes user's actual words over verbose AI replies
# - Progressive temporal resolution: <2h detailed, 2-24h compact, 24-48h fallback
# ---------------------------------------------------------------------------

def _parse_iso_ts(ts_str: str, fallback: float) -> float:
    if not ts_str:
        return fallback
    try:
        s = ts_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.datetime.fromisoformat(s).timestamp()
    except Exception:
        return fallback


TRIVIAL_CONFIRM_RE = re.compile(
    r"^(?:ok|okay|yes|y|go|sure|continue|next|1|2|行|好|好的|可以|嗯|继续|开始|没问题|收到)[!！。.~～]*$",
    re.IGNORECASE,
)


def _pick_meaningful_users(users: list[tuple[float, str]], count: int) -> list[str]:
    """Pick up to `count` most recent meaningful user turns (skipping trivial confirmations)."""
    picked: list[str] = []
    for _, txt in reversed(users):
        cleaned = WHITESPACE_RE.sub(" ", txt).strip()
        if not cleaned:
            continue
        if len(cleaned) <= 8 and TRIVIAL_CONFIRM_RE.match(cleaned):
            continue
        picked.append(cleaned)
        if len(picked) >= count:
            break
    if not picked and users:
        picked.append(WHITESPACE_RE.sub(" ", users[-1][1]).strip())
    picked.reverse()
    return picked


def _format_rel_time(ts: float, now: float) -> str:
    delta = max(0, int(now - ts))
    if delta < 90:
        return "just now"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 24 * 3600:
        return f"{delta // 3600}h ago"
    return f"{delta // (24 * 3600)}d ago"


def _iter_inbox_jsonl_in_folder(folder: Path) -> list[Path]:
    """Iterate both legacy flat *.jsonl and v2.0 sharded YYYY-MM-DD/*.jsonl inside folder."""
    found: list[Path] = []
    if not folder.is_dir():
        return found
    try:
        for child in folder.iterdir():
            try:
                if child.is_file() and child.suffix == ".jsonl":
                    found.append(child)
                elif child.is_dir() and child.name not in ("runtime", "processed"):
                    for sub in child.glob("*.jsonl"):
                        if sub.is_file():
                            found.append(sub)
            except Exception:
                continue
    except Exception:
        pass
    return found


def _iter_recent_inbox_files(now: float, window_sec: float = WORKING_MEMORY_WINDOW_SEC) -> list[Path]:
    cutoff = now - window_sec - 3600
    files: list[Path] = []
    for folder in (INBOX_DIR, PROCESSED_INBOX_DIR):
        for p in _iter_inbox_jsonl_in_folder(folder):
            try:
                if p.stat().st_mtime >= cutoff:
                    files.append(p)
            except Exception:
                continue
    files.sort(key=lambda p: p.stat().st_mtime)
    return files


def get_latest_inbox_mtime() -> float:
    """Fast stat-only check of newest active 98-Inbox jsonl (flat or YYYY-MM-DD/<conv>.jsonl)."""
    latest = 0.0
    try:
        for p in _iter_inbox_jsonl_in_folder(INBOX_DIR):
            try:
                mt = p.stat().st_mtime
                if mt > latest:
                    latest = mt
            except Exception:
                continue
    except Exception:
        return 0.0
    return latest


def _read_inbox_entries(
    *,
    now: float,
    window_sec: float = WORKING_MEMORY_WINDOW_SEC,
    since_ts: float = 0.0,
) -> list[dict[str, Any]]:
    cutoff = max(now - window_sec, since_ts)
    entries: list[dict[str, Any]] = []
    for path in _iter_recent_inbox_files(now, window_sec):
        try:
            fallback_ts = path.stat().st_mtime
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    ts = _parse_iso_ts(str(obj.get("ts") or ""), fallback_ts)
                    if ts <= cutoff:
                        continue
                    obj["_ts"] = ts
                    entries.append(obj)
        except Exception:
            continue
    entries.sort(key=lambda x: (x["_ts"], int(x.get("step") or 0)))
    return entries


def load_working_memory(
    *,
    exclude_conv_id: str = "",
    since_ts: float = 0.0,
    max_total_chars: int = MAX_WORKING_MEMORY_CHARS,
    mode: str = "start",
) -> tuple[str, float]:
    """Build progressive-resolution cross-session working memory block.

    Returns (formatted_text, latest_ts_seen).
    """
    now = time.time()
    exclude_short = (exclude_conv_id or "").strip()[:8]
    entries = _read_inbox_entries(now=now, since_ts=since_ts)
    if not entries:
        return "", since_ts

    by_conv: dict[str, dict[str, Any]] = {}
    latest_ts = since_ts
    for item in entries:
        ts = float(item["_ts"])
        if ts > latest_ts:
            latest_ts = ts
        conv = str(item.get("conv") or "").strip()[:8]
        if not conv or (exclude_short and conv == exclude_short):
            continue
        bucket = by_conv.setdefault(
            conv,
            {"conv": conv, "ws": "", "last_ts": 0.0, "users": [], "last_assistant": ""},
        )
        ws = str(item.get("ws") or "").strip()
        if ws:
            bucket["ws"] = Path(ws).name or ws
        if ts >= bucket["last_ts"]:
            bucket["last_ts"] = ts
        role = str(item.get("role") or "")
        text = str(item.get("text") or "").strip()
        if role == "user" and text:
            bucket["users"].append((ts, text))
        elif role == "assistant" and text:
            bucket["last_assistant"] = text

    if not by_conv:
        return "", latest_ts

    convs = sorted(by_conv.values(), key=lambda c: c["last_ts"], reverse=True)
    lines: list[str] = []
    used = 0

    for c in convs:
        users = c["users"]
        if not users:
            continue
        age = max(0.0, now - c["last_ts"])
        rel_time = _format_rel_time(c["last_ts"], now)
        ws_label = c["ws"] or "general"
        total_u = len(users)

        if age < 2 * 3600:
            recent_u = [_clean_snippet(t, 90) for t in _pick_meaningful_users(users, 2)]
            extra = f" ({total_u} turns)" if total_u > 2 else ""
            user_part = " / ".join(recent_u)
            ai_part = _clean_snippet(c["last_assistant"], 55) if c["last_assistant"] else ""
            if ai_part:
                line = f"- [{rel_time} · {ws_label}]{extra} User: \"{user_part}\" -> {ai_part}"
            else:
                line = f"- [{rel_time} · {ws_label}]{extra} User: \"{user_part}\""
        elif age < 24 * 3600:
            last_u = _clean_snippet(_pick_meaningful_users(users, 1)[0], 70)
            extra = f" ({total_u} turns)" if total_u > 1 else ""
            line = f"- [{rel_time} · {ws_label}]{extra} \"{last_u}\""
        else:
            if used >= 300:
                continue
            last_u = _clean_snippet(_pick_meaningful_users(users, 1)[0], 40)
            line = f"- [{rel_time} · {ws_label}] \"{last_u}\""

        if used + len(line) + 1 > max_total_chars:
            if not lines:
                line = line[: max(40, max_total_chars - 3)].rstrip() + "..."
                lines.append(line)
            break
        lines.append(line)
        used += len(line) + 1

    if not lines:
        return "", latest_ts

    if mode == "delta":
        header = "[AGY Hippocampus · Live Cross-Session Delta Sync]\n"
    else:
        header = (
            "[AGY Hippocampus · Working Memory (Recent 48h Cross-Session Activity)]\n"
            "Recent activity from other windows (regardless of project archive status):\n"
        )
    return header + "\n".join(lines), latest_ts


def load_self_recent_turns(conv_id: str, max_turns: int = 2, max_chars: int = 360) -> str:
    """For /compact self-healing: recover the latest 1-2 user turns of the current conversation."""
    short_id = (conv_id or "").strip()[:8]
    if not short_id:
        return ""
    now = time.time()
    entries = _read_inbox_entries(now=now, window_sec=WORKING_MEMORY_WINDOW_SEC)
    user_turns: list[str] = []
    for item in entries:
        if str(item.get("conv") or "").strip()[:8] != short_id:
            continue
        if str(item.get("role") or "") == "user":
            txt = str(item.get("text") or "").strip()
            if txt:
                user_turns.append(txt)
    if not user_turns:
        return ""
    picked = user_turns[-max_turns:]
    per_turn = max(60, (max_chars - 40) // len(picked))
    lines = ["[Pre-Compaction Current-Session User Turns]"]
    for t in picked:
        lines.append(f"- User recently said: \"{_clean_snippet(t, per_turn)}\"")
    return "\n".join(lines)
