#!/usr/bin/env python3
"""SessionStart hook (v2.0):
- Skips background subagents / Swarm workers to save tokens.
- Injects dual-card surface memory (00-Core.md locked + 00-Radar.md auto Top-N,
  falling back to legacy 00-Impressions.md) + L1 recent 48h cross-session working memory.
- Initializes per-conversation sharded runtime state for /compact self-healing
  and PreInvocation incremental working-memory sync.
"""

from __future__ import annotations

from hook_common import (
    emit_json,
    get_latest_inbox_mtime,
    load_impressions_text,
    load_working_memory,
    read_conversation_signals,
    read_runtime,
    read_stdin_event,
    write_runtime,
)


def main() -> None:
    try:
        event = read_stdin_event()

        # Skip background subagents / Swarm workers
        if event:
            signals = read_conversation_signals(event, check_subagent=True, check_compact=True)
            if signals["is_subagent"]:
                emit_json({})
                return
        else:
            signals = {"is_subagent": False, "compact_marker": ""}

        conv_id = str(event.get("conversationId") or "").strip() if event else ""
        message, digest = load_impressions_text(reason="start")
        wm_text, latest_wm_ts = load_working_memory(exclude_conv_id=conv_id, mode="start")

        parts = [p for p in (message, wm_text) if p]
        if not parts:
            emit_json({})
            return

        if conv_id:
            runtime = read_runtime(conv_id)
            if digest:
                runtime["impressions_hash"] = digest
            if signals.get("compact_marker"):
                runtime["last_compact_marker"] = signals["compact_marker"]
            runtime.setdefault("flashed_notes", [])
            if latest_wm_ts > 0:
                runtime["last_wm_ts"] = latest_wm_ts
            runtime["last_wm_mtime"] = get_latest_inbox_mtime()
            write_runtime(conv_id, runtime)

        payload = {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "\n\n---\n\n".join(parts),
                    }
                }
            ]
        }
        emit_json(payload)
    except Exception:
        # Strict Fail-Open: never block session startup
        emit_json({})


if __name__ == "__main__":
    main()
