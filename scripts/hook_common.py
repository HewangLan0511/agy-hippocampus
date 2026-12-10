#!/usr/bin/env python3
"""Shared utilities for agy-hippocampus hooks:
- Cross-platform vault resolution (AGY_MEMORY_VAULT env or ~/AgyMemory)
- Per-conversation sharded runtime state with atomic writes (single-writer safe)
- Read-only SQLite / transcript probes for subagent detection & /compact checkpoints
- Strict Fail-Open stdin/stdout JSON helpers
"""

from __future__ import annotations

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
IMPRESSIONS_FILE = VAULT_DIR / "00-Impressions.md"
INBOX_DIR = VAULT_DIR / "98-Inbox"
LEGACY_CURSOR_FILE = INBOX_DIR / ".cursor.json"
RUNTIME_DIR = INBOX_DIR / "runtime"

MAX_IMPRESSIONS_CHARS = 2500
MAX_RUNTIME_FILES = 200
CHECKPOINT_STEP_TYPE = 23
SQLITE_TIMEOUT_SEC = 0.05
TRANSCRIPT_FULL_SCAN_MAX_BYTES = 1024 * 1024
TRANSCRIPT_TAIL_BYTES = 512 * 1024

SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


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


def load_impressions_text(reason: str = "start") -> tuple[str, str]:
    """Load 00-Impressions.md and return (formatted_message, sha256_hash)."""
    if not IMPRESSIONS_FILE.is_file():
        return "", ""
    content = IMPRESSIONS_FILE.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        return "", ""
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    if len(content) > MAX_IMPRESSIONS_CHARS:
        content = (
            content[:MAX_IMPRESSIONS_CHARS].rstrip()
            + f"\n\n...(truncated; full file at {IMPRESSIONS_FILE})"
        )
    if reason == "compact":
        header = (
            "[AGY Hippocampus · Surface Impressions Re-anchored After /compact]\n"
            f"Context compaction detected. Re-anchored surface impressions from {VAULT_DIR}.\n\n"
        )
    else:
        header = (
            "[AGY Hippocampus · Surface Impressions Loaded]\n"
            f"Below are compact cross-project impressions (local vault: {VAULT_DIR}). "
            "Do not recite them unprompted; read full notes on demand when clues arise.\n\n"
        )
    return header + content, digest
