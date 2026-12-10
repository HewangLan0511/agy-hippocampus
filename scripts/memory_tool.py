#!/usr/bin/env python3
"""CLI helper for agy-hippocampus:
init, search, rank, touch, decay, inbox-dump, inbox-clear, commit, pack-backup.
Zero external dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import shutil
import subprocess
import sys
import zipfile
from collections import defaultdict
from pathlib import Path


def get_vault_dir() -> Path:
    env_val = os.environ.get("AGY_MEMORY_VAULT", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return Path.home() / "AgyMemory"


VAULT_DIR = get_vault_dir()
INBOX_DIR = VAULT_DIR / "98-Inbox"
PROCESSED_DIR = INBOX_DIR / "processed"
PROJECTS_DIR = VAULT_DIR / "02-Projects"
ARCHIVE_DIR = VAULT_DIR / "99-Archive"

DEFAULT_WEIGHTS = {
    "preference": 5.0,
    "decision": 4.0,
    "project": 3.0,
    "task": 1.5,
}

HALF_LIVES = {
    "preference": 90.0,
    "decision": 90.0,
    "project": 30.0,
    "task": 7.0,
}

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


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


def update_frontmatter(path: Path, updates: dict[str, str]) -> None:
    raw = path.read_text(encoding="utf-8", errors="replace")
    m = FRONTMATTER_RE.match(raw)
    if m:
        lines = m.group(1).splitlines()
        body = raw[m.end() :]
        seen = set()
        new_lines = []
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and ":" in stripped:
                key = stripped.split(":", 1)[0].strip().lower()
                if key in updates:
                    new_lines.append(f"{key}: {updates[key]}")
                    seen.add(key)
                    continue
            new_lines.append(line)
        for k, v in updates.items():
            if k not in seen:
                new_lines.append(f"{k}: {v}")
        out = "---\n" + "\n".join(new_lines) + "\n---\n" + body
    else:
        header = "\n".join(f"{k}: {v}" for k, v in updates.items())
        out = f"---\n{header}\n---\n\n{raw}"
    path.write_text(out, encoding="utf-8")


def infer_category(rel: Path, meta: dict[str, str]) -> str:
    cat = meta.get("category", "").lower()
    if cat in DEFAULT_WEIGHTS:
        return cat
    top = rel.parts[0] if rel.parts else ""
    if top == "01-Profile":
        return "preference"
    if top == "03-Decisions":
        return "decision"
    if top == "02-Projects":
        return "project"
    return "task"


def parse_date(val: str | None, fallback_path: Path) -> datetime.date:
    if val:
        try:
            return datetime.date.fromisoformat(val[:10])
        except ValueError:
            pass
    return datetime.date.fromtimestamp(fallback_path.stat().st_mtime)


def compute_note_metrics(path: Path, today: datetime.date | None = None) -> dict:
    today = today or datetime.date.today()
    rel = path.relative_to(VAULT_DIR)
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, _ = parse_frontmatter(text)

    category = infer_category(rel, meta)
    try:
        weight = float(meta.get("weight", DEFAULT_WEIGHTS.get(category, 2.0)))
    except ValueError:
        weight = DEFAULT_WEIGHTS.get(category, 2.0)

    pinned_raw = meta.get("pinned", "").lower()
    if pinned_raw in ("true", "1", "yes"):
        pinned = True
    elif pinned_raw in ("false", "0", "no"):
        pinned = False
    else:
        pinned = category in ("preference", "decision")

    last_touched = parse_date(meta.get("last_touched") or meta.get("updated"), path)
    delta_days = max(0, (today - last_touched).days)
    half_life = HALF_LIVES.get(category, 30.0)

    if pinned:
        raw_score = weight
    else:
        raw_score = weight * math.pow(0.5, delta_days / half_life)

    in_archive = "99-Archive" in rel.parts
    search_score = raw_score * (0.6 if in_archive else 1.0)

    try:
        recall_count = int(meta.get("recall_count", "0"))
    except ValueError:
        recall_count = 0

    return {
        "path": path,
        "rel": str(rel).replace("\\", "/"),
        "category": category,
        "weight": weight,
        "pinned": pinned,
        "last_touched": last_touched.isoformat(),
        "delta_days": delta_days,
        "half_life": half_life,
        "score": round(raw_score, 2),
        "search_score": round(search_score, 2),
        "in_archive": in_archive,
        "recall_count": recall_count,
        "capability": meta.get("capability", ""),
        "status": meta.get("status", ""),
        "title": meta.get("title", path.stem),
    }


def iter_memory_notes(include_archive: bool = True) -> list[Path]:
    notes = []
    if not VAULT_DIR.is_dir():
        return notes
    for path in sorted(VAULT_DIR.rglob("*.md")):
        rel = path.relative_to(VAULT_DIR)
        parts = set(rel.parts)
        if ".git" in parts or "98-Inbox" in parts:
            continue
        if not include_archive and "99-Archive" in parts:
            continue
        notes.append(path)
    return notes


def cmd_init() -> int:
    """Initialize a fresh Obsidian-compatible vault from bundled templates without overwriting."""
    template_dir = Path(__file__).resolve().parent.parent / "vault-template"
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    for sub in ("01-Profile", "02-Projects", "03-Decisions", "04-Daily", "98-Inbox", "99-Archive"):
        (VAULT_DIR / sub).mkdir(parents=True, exist_ok=True)

    copied = 0
    if template_dir.is_dir():
        for src in sorted(template_dir.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(template_dir)
            dest = VAULT_DIR / rel
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                copied += 1

    gi = VAULT_DIR / ".gitignore"
    if not gi.exists():
        gi.write_text("98-Inbox/\n*.zip\n.DS_Store\nThumbs.db\n", encoding="utf-8")

    print(f"INITIALIZED_VAULT: {VAULT_DIR} (seeded {copied} file(s))")
    return 0


def cmd_search(query: str, max_hits: int = 25, include_archive: bool = True) -> int:
    q = query.strip().lower()
    if not q:
        print("EMPTY_QUERY")
        return 1

    scored_hits = []
    for path in iter_memory_notes(include_archive=include_archive):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        lines = text.splitlines()
        matched_lines = [
            (lineno, line.strip())
            for lineno, line in enumerate(lines, start=1)
            if q in line.lower()
        ]
        if not matched_lines:
            continue
        metrics = compute_note_metrics(path)
        for lineno, line_text in matched_lines:
            scored_hits.append((metrics["search_score"], metrics["in_archive"], metrics["rel"], lineno, line_text))

    if not scored_hits:
        print(f"NO_MATCHES for '{query}'")
        return 0

    scored_hits.sort(key=lambda item: (-item[0], item[2], item[3]))
    for score, in_archive, rel, lineno, text in scored_hits[:max_hits]:
        tag = f"archive:{score:.2f}" if in_archive else f"score:{score:.2f}"
        print(f"[{tag}] {rel}:{lineno}: {text}")
    return 0


def cmd_rank(include_archive: bool = True) -> int:
    rows = []
    for path in iter_memory_notes(include_archive=include_archive):
        if path.name.lower() == "readme.md" or path.name == "00-Impressions.md":
            continue
        rows.append(compute_note_metrics(path))

    if not rows:
        print("NO_NOTES")
        return 0

    rows.sort(key=lambda r: (-r["search_score"], r["rel"]))
    print(f"{'SCORE':>6}  {'TIER':<7}  {'CAT':<10}  {'PIN':<3}  {'TOUCHED':<10}  {'FILE'}")
    print("-" * 78)
    for r in rows:
        tier = "L2:Arch" if r["in_archive"] else "L1:Actv"
        pin = "yes" if r["pinned"] else "no"
        print(f"{r['score']:6.2f}  {tier:<7}  {r['category']:<10}  {pin:<3}  {r['last_touched']:<10}  {r['rel']}")
    return 0


def cmd_touch(rel_path: str, revive: bool = False) -> int:
    target = (VAULT_DIR / rel_path).resolve()
    if not target.is_file():
        print(f"NOT_FOUND: {rel_path}")
        return 1

    today = datetime.date.today().isoformat()
    metrics = compute_note_metrics(target)
    updates = {"last_touched": today}

    if metrics["in_archive"]:
        new_count = metrics["recall_count"] + 1
        updates["recall_count"] = str(new_count)
        update_frontmatter(target, updates)
        if revive or new_count >= 2:
            PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
            dest = PROJECTS_DIR / target.name
            if dest.exists():
                dest = PROJECTS_DIR / f"{target.stem}-{today}{target.suffix}"
            shutil.move(str(target), str(dest))
            update_frontmatter(dest, {"status": "active", "recall_count": "0", "last_touched": today})
            print(f"REVIVED: {rel_path} -> {dest.relative_to(VAULT_DIR)} (recall_count={new_count})")
            return 0
        print(f"TOUCHED_ARCHIVE: {rel_path} (last_touched={today}, recall_count={new_count}/2)")
        return 0

    update_frontmatter(target, updates)
    print(f"TOUCHED: {rel_path} (last_touched={today})")
    return 0


def cmd_decay(threshold: float = 0.8, apply: bool = False) -> int:
    today = datetime.date.today()
    today_str = today.isoformat()
    candidates = []
    kept = []

    if PROJECTS_DIR.is_dir():
        for path in sorted(PROJECTS_DIR.glob("*.md")):
            if path.name.lower() == "readme.md":
                continue
            m = compute_note_metrics(path, today=today)
            if (not m["pinned"]) and m["score"] < threshold:
                candidates.append(m)
            else:
                kept.append(m)

    print(f"DECAY_CHECK (date={today_str}, threshold={threshold:.2f}, mode={'APPLY' if apply else 'DRY-RUN'})")
    print(f"KEEP: {len(kept)} note(s) | DEMOTE_CANDIDATES: {len(candidates)} note(s)")

    if not candidates:
        return 0

    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    for m in candidates:
        cap_hint = f" | capability={m['capability']}" if m["capability"] else ""
        print(f"  - {m['rel']} (score={m['score']:.2f}, days={m['delta_days']}, cat={m['category']}{cap_hint})")
        if apply:
            src: Path = m["path"]
            dest = ARCHIVE_DIR / src.name
            if dest.exists():
                dest = ARCHIVE_DIR / f"{src.stem}-{today_str}{src.suffix}"
            shutil.move(str(src), str(dest))
            update_frontmatter(
                dest,
                {
                    "status": "archived",
                    "archived_at": today_str,
                    "recall_count": "0",
                },
            )
            print(f"    -> MOVED to {dest.relative_to(VAULT_DIR)}")

    if apply:
        print("REMINDER: Distill capability tags into 00-Impressions.md and remove demoted items from active list.")
    return 0


def cmd_inbox_dump() -> int:
    if not INBOX_DIR.is_dir():
        print("INBOX_EMPTY")
        return 0

    files = sorted(INBOX_DIR.glob("*.jsonl"))
    if not files:
        print("INBOX_EMPTY")
        return 0

    grouped = defaultdict(list)
    total = 0
    for f in files:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            key = (f.stem, rec.get("conv", "unknown"), rec.get("ws", ""))
            grouped[key].append(rec)
            total += 1

    if total == 0:
        print("INBOX_EMPTY")
        return 0

    print(f"INBOX_ENTRIES: {total} across {len(grouped)} conversation(s)\n")
    for (day, conv, ws), items in grouped.items():
        ws_label = ws if ws else "(no workspace)"
        print(f"=== [{day}] conv={conv} ws={ws_label} ===")
        for it in items:
            role = "User" if it.get("role") == "user" else "Assistant"
            print(f"- ({role}) {it.get('text', '')}")
        print()
    return 0


def cmd_inbox_clear() -> int:
    if not INBOX_DIR.is_dir():
        print("INBOX_EMPTY")
        return 0

    files = sorted(INBOX_DIR.glob("*.jsonl"))
    if not files:
        print("INBOX_EMPTY")
        return 0

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    moved = 0
    for f in files:
        dest = PROCESSED_DIR / f"{f.stem}_{ts}.jsonl"
        shutil.move(str(f), str(dest))
        moved += 1

    cutoff = datetime.datetime.now() - datetime.timedelta(days=14)
    for pf in PROCESSED_DIR.glob("*.jsonl"):
        if datetime.datetime.fromtimestamp(pf.stat().st_mtime) < cutoff:
            pf.unlink(missing_ok=True)

    print(f"CLEARED {moved} inbox file(s) -> 98-Inbox/processed/")
    return 0


def cmd_commit(message: str) -> int:
    if not VAULT_DIR.is_dir():
        print(f"VAULT_NOT_FOUND: {VAULT_DIR}")
        return 1

    if not (VAULT_DIR / ".git").is_dir():
        subprocess.run(["git", "init"], cwd=VAULT_DIR, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "AGY Hippocampus"], cwd=VAULT_DIR, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "agy-hippocampus@local"], cwd=VAULT_DIR, check=True, capture_output=True)

    subprocess.run(["git", "add", "-A"], cwd=VAULT_DIR, check=True)
    status = subprocess.run(["git", "status", "--porcelain"], cwd=VAULT_DIR, check=True, capture_output=True, text=True)
    if not status.stdout.strip():
        print("NOTHING_TO_COMMIT")
        return 0

    subprocess.run(["git", "commit", "-m", message], cwd=VAULT_DIR, check=True)
    print(f"COMMITTED: {message}")
    return 0


def cmd_pack_backup(out_dir: str | None, include_persona: bool = True) -> int:
    if not VAULT_DIR.is_dir():
        print(f"VAULT_NOT_FOUND: {VAULT_DIR}")
        return 1

    target_dir = Path(out_dir) if out_dir else Path(os.environ.get("TEMP", os.environ.get("TMPDIR", str(VAULT_DIR))))
    target_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.datetime.now().strftime("%Y-%m-%d")
    zip_path = target_dir / f"agy-hippocampus-backup-{day}.zip"
    persona_file = Path.home() / ".gemini" / "config" / "GEMINI.md"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(VAULT_DIR.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(VAULT_DIR)
            parts = set(rel.parts)
            if ".git" in parts or "98-Inbox" in parts or path.suffix.lower() == ".zip":
                continue
            zf.write(path, arcname=str(rel))

        if include_persona and persona_file.is_file():
            zf.write(persona_file, arcname="_persona/GEMINI.md")

        restore_guide = (
            "# AGY Hippocampus Backup Restore Guide\n\n"
            "1. Extract all Markdown folders (excluding `_persona/`) into your vault directory (default `~/AgyMemory` or `$AGY_MEMORY_VAULT`).\n"
            "2. If `_persona/GEMINI.md` is included, copy it to `~/.gemini/config/GEMINI.md` to restore your global persona rules.\n"
            "3. Install and enable the `agy-hippocampus` plugin in Antigravity.\n"
        )
        zf.writestr("_persona/RESTORE.md", restore_guide)

    print(str(zip_path))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AGY Hippocampus CLI: human-like local Obsidian memory helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialize vault folders and starter templates")

    p_search = sub.add_parser("search", help="Search markdown memory files ranked by weight/recency")
    p_search.add_argument("query", help="Keyword to search")
    p_search.add_argument("--no-archive", action="store_true", help="Exclude 99-Archive from search")
    p_search.add_argument("--max-hits", type=int, default=25, help="Max results to print")

    p_rank = sub.add_parser("rank", help="List memory notes ranked by effective heat score")
    p_rank.add_argument("--no-archive", action="store_true", help="Exclude 99-Archive")

    p_touch = sub.add_parser("touch", help="Refresh last_touched (and increment recall_count for archived notes)")
    p_touch.add_argument("rel_path", help="Relative path inside vault, e.g. 02-Projects/my-app.md")
    p_touch.add_argument("--revive", action="store_true", help="Force revive an archived note back to 02-Projects/")

    p_decay = sub.add_parser("decay", help="Check or apply memory decay (demote cold notes to 99-Archive/)")
    p_decay.add_argument("--threshold", type=float, default=0.8, help="Demotion score threshold (default: 0.8)")
    p_decay.add_argument("--apply", action="store_true", help="Actually move cold notes to 99-Archive/ (default: dry-run)")

    sub.add_parser("inbox-dump", help="Print pending inbox items")
    sub.add_parser("inbox-clear", help="Archive processed inbox items")

    p_commit = sub.add_parser("commit", help="Git commit vault changes")
    p_commit.add_argument("message", help="Commit message")

    p_pack = sub.add_parser("pack-backup", help="Create a zip backup of the vault (and optionally GEMINI.md)")
    p_pack.add_argument("--out-dir", default=None, help="Output directory for zip")
    p_pack.add_argument("--no-persona", action="store_true", help="Exclude ~/.gemini/config/GEMINI.md from backup")

    args = parser.parse_args()
    if args.cmd == "init":
        return cmd_init()
    if args.cmd == "search":
        return cmd_search(args.query, max_hits=args.max_hits, include_archive=not args.no_archive)
    if args.cmd == "rank":
        return cmd_rank(include_archive=not args.no_archive)
    if args.cmd == "touch":
        return cmd_touch(args.rel_path, revive=args.revive)
    if args.cmd == "decay":
        return cmd_decay(threshold=args.threshold, apply=args.apply)
    if args.cmd == "inbox-dump":
        return cmd_inbox_dump()
    if args.cmd == "inbox-clear":
        return cmd_inbox_clear()
    if args.cmd == "commit":
        return cmd_commit(args.message)
    if args.cmd == "pack-backup":
        return cmd_pack_backup(args.out_dir, include_persona=not args.no_persona)
    return 1


if __name__ == "__main__":
    sys.exit(main())
