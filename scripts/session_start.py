#!/usr/bin/env python3
"""SessionStart hook:
- Skips background subagents / Swarm workers to save tokens.
- Injects compact surface impressions (00-Impressions.md) into new main conversations.
- Initializes per-conversation sharded runtime state for /compact self-healing.
"""

from __future__ import annotations

from hook_common import (
    emit_json,
    load_impressions_text,
    read_conversation_signals,
    read_runtime,
    read_stdin_event,
    write_runtime,
)


def main() -> None:
    try:
        event = read_stdin_event()

        if event:
            signals = read_conversation_signals(event, check_subagent=True, check_compact=True)
            if signals["is_subagent"]:
                emit_json({})
                return
        else:
            signals = {"is_subagent": False, "compact_marker": ""}

        message, digest = load_impressions_text(reason="start")
        if not message:
            emit_json({})
            return

        conv_id = str(event.get("conversationId") or "").strip() if event else ""
        if conv_id:
            runtime = read_runtime(conv_id)
            runtime["impressions_hash"] = digest
            if signals.get("compact_marker"):
                runtime["last_compact_marker"] = signals["compact_marker"]
            runtime.setdefault("flashed_notes", [])
            write_runtime(conv_id, runtime)

        payload = {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": message,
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
