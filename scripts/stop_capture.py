#!/usr/bin/env python3
"""Stop hook (v2.0):
- Skips background subagents / Swarm workers so inbox stays clean.
- Incrementally captures denoised conversation snippets into per-conversation sharded
  98-Inbox/YYYY-MM-DD/<convId8>.jsonl (eliminates concurrent multi-window write races).
- Uses per-conversation sharded runtime JSON with atomic writes (single-writer safe),
  seamlessly migrating cursors from legacy 98-Inbox/.cursor.json when present.
"""

from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

from hook_common import (
    INBOX_DIR,
    emit_json,
    load_legacy_cursor,
    read_conversation_signals,
    read_runtime,
    read_stdin_event,
    write_runtime,
)

USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
MAX_USER_CHARS = 500
MAX_MODEL_CHARS = 600


def clean_user_text(raw: str) -> str:
    m = USER_REQ_RE.search(raw)
    text = m.group(1) if m else raw
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_USER_CHARS:
        text = text[:MAX_USER_CHARS] + "..."
    return text


def clean_model_text(raw: str) -> str:
    text = re.sub(r"```[\s\S]*?```", "[code]", raw)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_MODEL_CHARS:
        text = text[:MAX_MODEL_CHARS] + "..."
    return text


def main() -> None:
    try:
        event = read_stdin_event()
        if not event:
            emit_json({})
            return

        # Skip background subagents / Swarm workers
        signals = read_conversation_signals(event, check_subagent=True, check_compact=False)
        if signals["is_subagent"]:
            emit_json({})
            return

        conv_id = str(event.get("conversationId") or "").strip()
        transcript_path = str(event.get("transcriptPath") or "").strip()
        workspaces = event.get("workspacePaths") or []
        workspace = workspaces[0] if workspaces else ""

        if not conv_id or not transcript_path:
            emit_json({})
            return

        tpath = Path(transcript_path)
        if not tpath.is_file():
            emit_json({})
            return

        runtime = read_runtime(conv_id)
        if "stop_last_step" in runtime:
            last_step = int(runtime["stop_last_step"])
        else:
            last_step = load_legacy_cursor(conv_id)

        max_step = last_step
        entries = []

        with tpath.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    step = json.loads(line)
                except Exception:
                    continue

                idx = step.get("step_index")
                if not isinstance(idx, int) or idx <= last_step:
                    continue
                if idx > max_step:
                    max_step = idx

                stype = step.get("type", "")
                created_at = step.get("created_at", "")

                if stype == "USER_INPUT":
                    content = step.get("content", "")
                    if isinstance(content, str):
                        cleaned = clean_user_text(content)
                        if cleaned:
                            entries.append({
                                "ts": created_at,
                                "conv": conv_id[:8],
                                "ws": workspace,
                                "step": idx,
                                "role": "user",
                                "text": cleaned,
                            })
                elif stype == "PLANNER_RESPONSE":
                    if step.get("tool_calls"):
                        continue
                    content = step.get("content") or step.get("response") or ""
                    if isinstance(content, str):
                        cleaned = clean_model_text(content)
                        if cleaned:
                            entries.append({
                                "ts": created_at,
                                "conv": conv_id[:8],
                                "ws": workspace,
                                "step": idx,
                                "role": "assistant",
                                "text": cleaned,
                            })

        if entries:
            today = datetime.datetime.now().strftime("%Y-%m-%d")
            day_dir = INBOX_DIR / today
            day_dir.mkdir(parents=True, exist_ok=True)
            out_file = day_dir / f"{conv_id[:8]}.jsonl"
            with out_file.open("a", encoding="utf-8") as out:
                for item in entries:
                    out.write(json.dumps(item, ensure_ascii=False) + "\n")

        if max_step > last_step or "stop_last_step" not in runtime:
            runtime["stop_last_step"] = max_step
            write_runtime(conv_id, runtime)

        emit_json({})
    except Exception:
        # Strict Fail-Open
        emit_json({})


if __name__ == "__main__":
    main()
