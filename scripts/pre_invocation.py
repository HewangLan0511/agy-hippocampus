#!/usr/bin/env python3
"""PreInvocation hook (v2.1):
1. Steady-state fast path: invocationNum > 0 -> 0 injection, 0 disk writes (KV-cache friendly).
2. Subagent guard: skip background subagents / Swarm workers.
3. /compact self-healing: re-anchor dual cards (00-Core.md + 00-Radar.md) + recent self user turns.
4. Parallel-session live delta sync: lightweight stat-gated incremental sync of other windows' updates.
5. Three-stage single-shot deduplicated flashback (respecting optional `until` expiry):
   - Stage 1 (0ms): high-precision keyword & colloquial alias matching.
   - Stage 2 (on-demand): optional local ONNX semantic fallback when Stage 1 finds 0 hits.
   - Stage 3 (<2ms, pure SQLite): 1-hop gentle association from primary hits (max 1 neighbor).
"""

from __future__ import annotations

import datetime
import hashlib
import re
from pathlib import Path
from typing import Any

from hook_common import (
    MAX_DELTA_WM_CHARS,
    TRIVIAL_CONFIRM_RE,
    VAULT_DIR,
    emit_json,
    get_latest_inbox_mtime,
    load_impressions_text,
    load_self_recent_turns,
    load_working_memory,
    read_conversation_signals,
    read_runtime,
    read_stdin_event,
    write_runtime,
)

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
TOKEN_SPLIT_RE = re.compile(r"[\s,，、/|()（）\[\]《》「」【】`\"':：;；·\-_]+")

# Too generic words that should never trigger a flashback on their own
STOP_TRIGGERS = {
    "project", "projects", "plugin", "plugins", "memory", "memories", "readme",
    "active", "done", "archived", "archive", "decision", "decisions", "daily",
    "task", "tasks", "note", "notes", "work", "test", "code", "file", "files",
    "python", "node", "git", "windows", "macos", "linux", "local", "tool", "tools",
    "script", "antigravity", "hippocampus", "项目", "插件", "记忆", "记录", "决策",
    "备忘", "归档", "笔记", "文件", "问题", "方案", "设置", "配置", "系统",
}

MAX_FLASHBACK_ITEMS = 2
MAX_FLASHBACK_TOTAL_CHARS = 900
MAX_SINGLE_SNIPPET_CHARS = 420
MAX_RELATED_SNIPPET_CHARS = 260

SEMANTIC_MIN_QUERY_CHARS = 5
SEMANTIC_STRONG_COSINE = 0.56
SEMANTIC_MARGIN_COSINE = 0.44
SEMANTIC_MIN_MARGIN = 0.06
ASSOC_MIN_STRENGTH = 0.70

UNTIL_TAG_RE = re.compile(r"\[until:(\d{4}-\d{2}-\d{2})\]", re.IGNORECASE)
CHITCHAT_ONLY_RE = re.compile(
    r"^(?:thanks?|thank you|thx|hi|hello|hey|bye|good morning|good night|got it|sounds good|"
    r"嗯+|哦+|好[的呀啊啦]?|行[啊吧]?|可以[呀啊]?|收到|谢谢[你呀]?|哈哈+|早安|晚安|拜拜|没问题|明白了|懂了)[!！。.?？~～\s]*$",
    re.IGNORECASE,
)


def _is_until_expired(until_raw: str | None, today_iso: str) -> bool:
    if not until_raw:
        return False
    s = until_raw.strip()[:10]
    try:
        cleaned = datetime.date.fromisoformat(s).isoformat()
    except ValueError:
        return False
    return today_iso > cleaned


def _should_try_semantic(user_clean: str) -> bool:
    if not user_clean or user_clean.startswith("/"):
        return False
    compact = re.sub(r"\s+", "", user_clean)
    if len(compact) < SEMANTIC_MIN_QUERY_CHARS:
        return False
    if TRIVIAL_CONFIRM_RE.match(compact) or CHITCHAT_ONLY_RE.match(user_clean):
        return False
    return True


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, text[m.end() :]


def _clean_list_field(raw: str) -> list[str]:
    if not raw:
        return []
    inner = raw.strip().strip("[]")
    return [p.strip().strip('"').strip("'") for p in re.split(r"[,，]", inner) if p.strip()]


def _extract_triggers_from_note(path: Path, meta: dict[str, str]) -> list[str]:
    triggers: list[str] = []

    # 1. Explicit keywords / colloquial aliases in YAML frontmatter (highest precision)
    for key in ("keywords", "aliases"):
        triggers.extend(_clean_list_field(meta.get(key, "")))

    # 2. Stem (e.g. quantum-router, billing-service)
    stem = path.stem.strip()
    if stem.lower() != "readme":
        triggers.append(stem)
        if "-" in stem or "_" in stem:
            parts = [p for p in re.split(r"[-_]+", stem) if len(p) >= 3]
            for p in parts:
                triggers.append(p)

    # 3. Title chunks
    title = meta.get("title", "").strip()
    if title:
        for chunk in re.split(r"[()（）/|\-—:：]+", title):
            c = chunk.strip()
            if c:
                triggers.append(c)

    # 4. Specific tags
    for tag in _clean_list_field(meta.get("tags", "")):
        triggers.append(tag)

    seen: set[str] = set()
    cleaned: list[str] = []
    for t in triggers:
        tl = t.strip().lower()
        if not tl or tl in seen or tl in STOP_TRIGGERS:
            continue
        is_ascii = all(ord(ch) < 128 for ch in tl)
        if is_ascii and len(tl) < 3:
            continue
        if (not is_ascii) and len(tl) < 2:
            continue
        seen.add(tl)
        cleaned.append(t.strip())
    return cleaned


def _keyword_matches(user_lower: str, trigger: str) -> bool:
    tl = trigger.lower()
    if all(ord(ch) < 128 for ch in tl):
        return re.search(rf"(?<![a-z0-9]){re.escape(tl)}(?![a-z0-9])", user_lower) is not None
    return tl in user_lower


def _summarize_note_body(body: str, max_chars: int = MAX_SINGLE_SNIPPET_CHARS) -> str:
    lines: list[str] = []
    for raw in body.splitlines():
        s = raw.strip()
        if not s or s.startswith("# "):
            continue
        lines.append(s)
        if sum(len(x) + 1 for x in lines) >= max_chars:
            break
    joined = "\n".join(lines).strip()
    if len(joined) > max_chars:
        joined = joined[:max_chars].rstrip() + "..."
    return joined


def _match_decision_bullets(
    path: Path,
    rel: str,
    user_lower: str,
    already_flashed: set[str],
) -> list[tuple[str, str, str]]:
    """For bullet-list notes like 03-Decisions/README.md, match individual bullet lines."""
    hits: list[tuple[str, str, str]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return hits

    _, body = parse_frontmatter(text)
    today_iso = datetime.date.today().isoformat()
    for line in body.splitlines():
        s = line.strip()
        if not s.startswith("- "):
            continue
        until_m = UNTIL_TAG_RE.search(s)
        if until_m and _is_until_expired(until_m.group(1), today_iso):
            continue
        m = re.match(r"-\s+\*\*(.*?)\*\*[：:]\s*(.*)", s)
        if not m:
            continue
        topic = m.group(1)
        topic_clean = re.sub(r"^\d{4}-\d{2}-\d{2}\s*\|\s*", "", topic).strip()
        candidates = [
            tok.strip()
            for tok in TOKEN_SPLIT_RE.split(topic_clean)
            if tok.strip()
        ]
        matched_kw = ""
        for cand in candidates:
            cl = cand.lower()
            if cl in STOP_TRIGGERS:
                continue
            is_ascii = all(ord(ch) < 128 for ch in cl)
            if (is_ascii and len(cl) < 3) or ((not is_ascii) and len(cl) < 2):
                continue
            if _keyword_matches(user_lower, cand):
                matched_kw = cand
                break
        if not matched_kw:
            continue

        entry_hash = hashlib.sha1(topic_clean.encode("utf-8")).hexdigest()[:8]
        entry_id = f"{rel}#{entry_hash}"
        if entry_id in already_flashed:
            continue

        snippet = s
        if len(snippet) > MAX_SINGLE_SNIPPET_CHARS:
            snippet = snippet[:MAX_SINGLE_SNIPPET_CHARS].rstrip() + "..."
        hits.append((entry_id, f"{rel} (matched '{matched_kw}')", snippet))
    return hits


def find_flashbacks(user_input: str, already_flashed: set[str]) -> list[tuple[str, str, str]]:
    """Return up to MAX_FLASHBACK_ITEMS tuples of (entry_id, label, snippet)."""
    user_clean = (user_input or "").strip()
    if len(user_clean) < 2:
        return []
    user_lower = user_clean.lower()

    results: list[tuple[str, str, str]] = []
    total_chars = 0

    # 1. Decision bullets (high-value pitfall reminders)
    decisions_readme = VAULT_DIR / "03-Decisions" / "README.md"
    if decisions_readme.is_file():
        rel = str(decisions_readme.relative_to(VAULT_DIR)).replace("\\", "/")
        for item in _match_decision_bullets(decisions_readme, rel, user_lower, already_flashed):
            if len(results) >= MAX_FLASHBACK_ITEMS:
                break
            if total_chars + len(item[2]) > MAX_FLASHBACK_TOTAL_CHARS and results:
                break
            results.append(item)
            total_chars += len(item[2])

    # 2. Active project notes & archived notes
    scan_dirs = [VAULT_DIR / "02-Projects", VAULT_DIR / "99-Archive"]
    for folder in scan_dirs:
        if len(results) >= MAX_FLASHBACK_ITEMS or not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            if len(results) >= MAX_FLASHBACK_ITEMS:
                break
            if path.name.lower() == "readme.md":
                continue
            rel = str(path.relative_to(VAULT_DIR)).replace("\\", "/")
            if rel in already_flashed:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            meta, body = parse_frontmatter(text)
            if _is_until_expired(meta.get("until"), datetime.date.today().isoformat()):
                continue
            triggers = _extract_triggers_from_note(path, meta)
            matched_kw = ""
            for trig in triggers:
                if _keyword_matches(user_lower, trig):
                    matched_kw = trig
                    break
            if not matched_kw:
                continue
            snippet = _summarize_note_body(body)
            if not snippet:
                continue
            if total_chars + len(snippet) > MAX_FLASHBACK_TOTAL_CHARS and results:
                break
            title = meta.get("title") or path.stem
            results.append((rel, f"{title} ({rel} · matched '{matched_kw}')", snippet))
            total_chars += len(snippet)

    # 3. Stage 2 (optional offline semantic fallback): only when keyword matching found 0 hits
    if not results and _should_try_semantic(user_clean):
        try:
            import semantic_index as si

            sem_hits = si.semantic_search(
                user_clean,
                top_k=2,
                min_cosine=SEMANTIC_MARGIN_COSINE,
                include_archive=True,
                exclude_ids=already_flashed,
                vault_dir=VAULT_DIR,
            )
            if sem_hits:
                top = sem_hits[0]
                cos = float(top["cosine"])
                margin = float(top.get("margin", 0.0))
                if cos >= SEMANTIC_STRONG_COSINE or (
                    cos >= SEMANTIC_MARGIN_COSINE and margin >= SEMANTIC_MIN_MARGIN
                ):
                    snippet = (top.get("snippet") or top.get("summary") or "").strip()
                    if snippet:
                        if len(snippet) > MAX_SINGLE_SNIPPET_CHARS:
                            snippet = snippet[:MAX_SINGLE_SNIPPET_CHARS].rstrip() + "..."
                        label = f"{top['title']} ({top['rel_path']} · semantic {cos:.2f})"
                        results.append((top["entry_id"], label, snippet))
                        total_chars += len(snippet)
        except Exception:
            pass

    # 4. Stage 3 (<2ms pure SQLite 1-hop gentle association): at most 1 strong neighbor
    if results and len(results) < MAX_FLASHBACK_ITEMS:
        try:
            import semantic_index as si

            anchor_ids = [item[0] for item in results]
            excl = set(already_flashed) | set(anchor_ids)
            related = si.get_related_entries(
                anchor_ids,
                exclude_ids=excl,
                max_items=1,
                min_strength=ASSOC_MIN_STRENGTH,
                include_archive=True,
                vault_dir=VAULT_DIR,
            )
            if related:
                rel_item = related[0]
                snippet = (rel_item.get("snippet") or rel_item.get("summary") or "").strip()
                if snippet:
                    if len(snippet) > MAX_RELATED_SNIPPET_CHARS:
                        snippet = snippet[:MAX_RELATED_SNIPPET_CHARS].rstrip() + "..."
                    if total_chars + len(snippet) <= MAX_FLASHBACK_TOTAL_CHARS:
                        label = (
                            f"{rel_item['title']} ({rel_item['rel_path']} · "
                            f"1-hop {rel_item['reason']} from '{rel_item['anchor_title']}' {rel_item['strength']:.2f})"
                        )
                        results.append((rel_item["entry_id"], label, snippet))
                        total_chars += len(snippet)
        except Exception:
            pass

    return results


def run_pre_invocation(event: dict[str, Any]) -> dict[str, Any]:
    # Fast path 1: steady-state tool loop -> 0 injection, 0 disk I/O
    inv_num = event.get("invocationNum", 0)
    try:
        if int(inv_num) > 0:
            return {}
    except (TypeError, ValueError):
        pass

    conv_id = str(event.get("conversationId") or "").strip()
    if not conv_id:
        return {}

    # Fast path 2: skip subagents / Swarm workers + check /compact checkpoint
    signals = read_conversation_signals(event, check_subagent=True, check_compact=True)
    if signals["is_subagent"]:
        return {}

    runtime = read_runtime(conv_id)
    last_compact = str(runtime.get("last_compact_marker") or "")
    curr_compact = str(signals.get("compact_marker") or "")
    flashed_set = set(str(x) for x in runtime.get("flashed_notes", []) if x)
    prev_user_input = str(runtime.get("last_user_input") or "")
    curr_user_input = str(event.get("lastUserInput") or "").strip()

    inject_parts: list[str] = []
    dirty = False

    # 1. /compact self-healing: re-anchor dual cards + recent self user turns
    if curr_compact and curr_compact != last_compact:
        msg, digest = load_impressions_text(reason="compact")
        if msg:
            inject_parts.append(msg)
            runtime["impressions_hash"] = digest
        self_recent = load_self_recent_turns(conv_id, max_turns=2)
        if self_recent:
            inject_parts.append(self_recent)
        runtime["last_compact_marker"] = curr_compact
        flashed_set.clear()
        dirty = True

    # 2. Fresh user input: parallel-session working memory delta sync + keyword flashback
    if curr_user_input and curr_user_input != prev_user_input:
        latest_mtime = get_latest_inbox_mtime()
        last_wm_mtime = float(runtime.get("last_wm_mtime") or 0.0)
        last_wm_ts = float(runtime.get("last_wm_ts") or 0.0)
        if latest_mtime > last_wm_mtime:
            wm_delta, new_wm_ts = load_working_memory(
                exclude_conv_id=conv_id,
                since_ts=last_wm_ts,
                max_total_chars=MAX_DELTA_WM_CHARS,
                mode="delta",
            )
            if wm_delta:
                inject_parts.append(wm_delta)
            if new_wm_ts > last_wm_ts:
                runtime["last_wm_ts"] = new_wm_ts
            runtime["last_wm_mtime"] = latest_mtime

        flashbacks = find_flashbacks(curr_user_input, flashed_set)
        if flashbacks:
            lines = ["[AGY Hippocampus · Single-Shot Memory Flashback]"]
            for entry_id, label, snippet in flashbacks:
                flashed_set.add(entry_id)
                lines.append(f"### {label}\n{snippet}")
            lines.append("(Read the full Markdown note via read_file if deeper context is needed.)")
            inject_parts.append("\n\n".join(lines))
        runtime["last_user_input"] = curr_user_input
        dirty = True

    if dirty:
        runtime["flashed_notes"] = sorted(flashed_set)
        write_runtime(conv_id, runtime)

    if not inject_parts:
        return {}

    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": "\n\n---\n\n".join(inject_parts)
                }
            }
        ]
    }


def main() -> None:
    try:
        event = read_stdin_event()
        if not event:
            emit_json({})
            return
        emit_json(run_pre_invocation(event))
    except Exception:
        # Strict Fail-Open: never block model invocation
        emit_json({})


if __name__ == "__main__":
    main()
