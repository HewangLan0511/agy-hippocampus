#!/usr/bin/env python3
"""Optional offline semantic index & 1-hop association engine for agy-hippocampus (v2.1).

Design principles:
- Markdown vault ($AGY_MEMORY_VAULT or ~/AgyMemory) remains the sole source of truth.
- Derived SQLite index lives under 98-Inbox/runtime/semantic_index.sqlite
  (automatically excluded from Git history and portable zip backups).
- Bring-Your-Own-Model (BYOM): drop any standard ONNX sentence-embedding model
  (model.onnx + tokenizer.json) into $AGY_EMBED_MODEL_DIR or <plugin>/models/.
  No model binaries are bundled; no daemon or network access at runtime.
- Strict Fail-Open: missing model, optional packages, or index silently degrades to
  empty results so core zero-dependency keyword/alias features keep working seamlessly.
- 1-hop association lookup (get_related_entries) is pure read-only SQLite (<2ms)
  and never imports numpy/onnxruntime.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "2.1.0"

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
UNTIL_TAG_RE = re.compile(r"\[until:(\d{4}-\d{2}-\d{2})\]", re.IGNORECASE)
MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
WHITESPACE_RE = re.compile(r"\s+")

GENERIC_TAGS = {
    "project", "projects", "plugin", "plugins", "antigravity", "hippocampus",
    "decisions", "decision", "profile", "archive", "archived", "task",
    "note", "notes", "local", "windows", "macos", "linux", "python", "node", "git",
}

MAX_NEIGHBORS_PER_DOC = 5
MAX_SNIPPET_CHARS = 420
EMBED_EXCERPT_CHARS = 680

INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS docs (
    entry_id TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    snippet TEXT NOT NULL,
    aliases_json TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    links_json TEXT NOT NULL,
    until_day TEXT NOT NULL DEFAULT '',
    in_archive INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL DEFAULT 3.0,
    last_touched TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL,
    embedding BLOB NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS associations (
    src_id TEXT NOT NULL,
    dst_id TEXT NOT NULL,
    strength REAL NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (src_id, dst_id)
);
CREATE INDEX IF NOT EXISTS idx_assoc_src ON associations(src_id, strength DESC);
"""


def default_vault_dir() -> Path:
    env_vault = os.environ.get("AGY_MEMORY_VAULT", "").strip()
    if env_vault:
        return Path(env_vault).expanduser()
    return Path.home() / "AgyMemory"


def default_index_path(vault_dir: Path | None = None) -> Path:
    vdir = vault_dir or default_vault_dir()
    return vdir / "98-Inbox" / "runtime" / "semantic_index.sqlite"


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        s = line.strip()
        if not s or s.startswith("#") or ":" not in s:
            continue
        k, v = s.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, text[m.end() :]


def clean_list_field(raw: str) -> list[str]:
    if not raw:
        return []
    inner = raw.strip().strip("[]")
    return [p.strip().strip('"').strip("'") for p in re.split(r"[,，]", inner) if p.strip()]


def parse_until_date(raw: str | None) -> str:
    if not raw:
        return ""
    s = raw.strip()[:10]
    try:
        return datetime.date.fromisoformat(s).isoformat()
    except ValueError:
        return ""


def is_expired(until_day: str | None, today: datetime.date | None = None) -> bool:
    """Return True if until_day is set and strictly earlier than today (valid through until_day)."""
    cleaned = parse_until_date(until_day)
    if not cleaned:
        return False
    ref = today or datetime.date.today()
    return ref.isoformat() > cleaned


def _clean_markdown_text(raw: str, max_len: int) -> str:
    text = MD_IMG_RE.sub("", raw or "")
    text = MD_LINK_RE.sub(r"\1", text)
    text = WIKILINK_RE.sub(r"\1", text)
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"(?m)^\s*#+\s*", "", text)
    text = WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > max_len:
        text = text[: max(1, max_len - 1)].rstrip() + "..."
    return text


def _summarize_body_snippet(body: str, max_chars: int = MAX_SNIPPET_CHARS) -> str:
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


def _find_onnx_pair(directory: Path) -> tuple[Path, Path] | None:
    """Find (model_onnx, tokenizer_json) in flat or HuggingFace onnx/ layout."""
    tok = directory / "tokenizer.json"
    if not tok.is_file():
        return None
    for rel in ("model.onnx", "model_quantized.onnx", "onnx/model_quantized.onnx", "onnx/model.onnx"):
        candidate = directory / rel
        if candidate.is_file():
            return candidate, tok
    return None


def resolve_model_paths() -> tuple[Path, Path, Path] | None:
    """Locate user-supplied ONNX embedding model directory (read-only).

    Search order:
    1. $AGY_EMBED_MODEL_DIR
    2. <plugin_root>/models/
    Returns (model_dir, model_onnx_path, tokenizer_json_path) or None.
    """
    candidates: list[Path] = []
    env_dir = os.environ.get("AGY_EMBED_MODEL_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    candidates.append(Path(__file__).resolve().parent.parent / "models")

    for d in candidates:
        try:
            if not d.is_dir():
                continue
            pair = _find_onnx_pair(d)
            if pair is not None:
                return d, pair[0], pair[1]
        except Exception:
            continue
    return None


def resolve_query_prefix(model_dir: Path | None) -> str:
    """Resolve optional retrieval query prefix via $AGY_EMBED_QUERY_PREFIX or model-name heuristics."""
    if "AGY_EMBED_QUERY_PREFIX" in os.environ:
        return os.environ["AGY_EMBED_QUERY_PREFIX"]
    if model_dir is None:
        return ""
    hint = str(model_dir).lower()
    if "bge" in hint:
        if "zh" in hint or "chinese" in hint:
            return "为这个句子生成表示以用于检索相关文章："
        return "Represent this sentence for searching relevant passages: "
    if "e5" in hint:
        return "query: "
    return ""


def resolve_pooling(model_dir: Path | None) -> str:
    """Resolve pooling mode ('cls' or 'mean') via $AGY_EMBED_POOLING or model-name heuristics."""
    env_pool = os.environ.get("AGY_EMBED_POOLING", "").strip().lower()
    if env_pool in ("cls", "mean"):
        return env_pool
    if model_dir is not None:
        hint = str(model_dir).lower()
        if any(k in hint for k in ("e5", "minilm", "mpnet", "gte")):
            return "mean"
    return "cls"


def _model_signature(model_onnx: Path, pooling: str) -> str:
    try:
        st = model_onnx.stat()
        return f"{model_onnx.name}:{st.st_size}:{int(st.st_mtime)}:{pooling}"
    except Exception:
        return f"{model_onnx.name}:{pooling}"


@lru_cache(maxsize=2)
def _load_encoder(model_dir_str: str, model_onnx_str: str, tokenizer_str: str):
    model_dir = Path(model_dir_str)
    deps_dir = model_dir / "deps"
    if deps_dir.is_dir():
        deps_str = str(deps_dir)
        if deps_str not in sys.path:
            sys.path.insert(0, deps_str)

    import numpy as np  # noqa: F401
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(tokenizer_str)
    tok.enable_truncation(max_length=512)
    tok.enable_padding(pad_id=0, pad_token="[PAD]")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 3
    opts.inter_op_num_threads = 1
    opts.log_severity_level = 3
    sess = ort.InferenceSession(model_onnx_str, opts, providers=["CPUExecutionProvider"])
    return tok, sess


def embed_texts(texts: list[str], resolved: tuple[Path, Path, Path] | None = None) -> list[bytes]:
    """Encode texts one-by-one (avoiding dynamic-quant batch drift) into L2-normalized <f4 blobs."""
    if not texts:
        return []
    model_info = resolved or resolve_model_paths()
    if model_info is None:
        raise RuntimeError("Local ONNX embedding model not configured")
    mdir, model_onnx, tok_path = model_info
    pooling = resolve_pooling(mdir)
    tok, sess = _load_encoder(str(mdir.resolve()), str(model_onnx.resolve()), str(tok_path.resolve()))
    import numpy as np

    input_names = [item.name for item in sess.get_inputs()]
    output_name = sess.get_outputs()[0].name
    field_map = {
        "input_ids": "ids",
        "attention_mask": "attention_mask",
        "token_type_ids": "type_ids",
    }
    blobs: list[bytes] = []
    for text in texts:
        enc = tok.encode(text)
        feed = {
            name: np.asarray([getattr(enc, field_map[name])], dtype=np.int64)
            for name in input_names
            if name in field_map
        }
        out = sess.run([output_name], feed)[0]
        if out.ndim == 3:
            if pooling == "mean":
                mask = np.asarray(enc.attention_mask, dtype=np.float32)[:, None]
                vec = (out[0] * mask).sum(axis=0) / max(float(mask.sum()), 1e-9)
            else:
                vec = out[0, 0, :]
        else:
            vec = out[0]
        norm = float(np.linalg.norm(vec))
        unit = (vec / max(norm, 1e-9)).astype("<f4")
        blobs.append(unit.tobytes())
    return blobs


def _cosine_blob(a: bytes, b: bytes) -> float:
    import numpy as np

    va = np.frombuffer(a, dtype="<f4")
    vb = np.frombuffer(b, dtype="<f4")
    if va.shape != vb.shape or va.size == 0:
        return 0.0
    return float(va @ vb)


def _extract_wikilinks(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for m in WIKILINK_RE.finditer(text or ""):
        target = m.group(1).strip().replace("\\", "/")
        if target and target not in seen:
            seen.add(target)
            found.append(target)
    return found


def collect_vault_entries(vault_dir: Path | None = None) -> list[dict[str, Any]]:
    """Scan Markdown notes and decision bullets into normalized indexable records."""
    root = vault_dir or default_vault_dir()
    entries: list[dict[str, Any]] = []
    if not root.is_dir():
        return entries

    note_specs: list[tuple[Path, str, int]] = []
    for folder_name, kind, in_archive in (
        ("02-Projects", "project", 0),
        ("99-Archive", "archive", 1),
    ):
        folder = root / folder_name
        if folder.is_dir():
            for p in sorted(folder.glob("*.md")):
                if p.name.lower() != "readme.md":
                    note_specs.append((p, kind, in_archive))

    pref_file = root / "01-Profile" / "preferences.md"
    if pref_file.is_file():
        note_specs.append((pref_file, "preference", 0))

    for path, kind, in_archive in note_specs:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        rel = str(path.relative_to(root)).replace("\\", "/")
        meta, body = parse_frontmatter(raw)
        title = meta.get("title") or path.stem
        aliases = clean_list_field(meta.get("aliases", "")) + clean_list_field(meta.get("keywords", ""))
        tags = clean_list_field(meta.get("tags", ""))
        summary = meta.get("summary", "").strip()
        capability = meta.get("capability", "").strip()
        until_day = parse_until_date(meta.get("until"))
        last_touched = meta.get("last_touched") or meta.get("updated") or ""
        try:
            weight = float(meta.get("weight", "3.0"))
        except ValueError:
            weight = 3.0

        snippet = _summarize_body_snippet(body)
        body_clean = _clean_markdown_text(body, EMBED_EXCERPT_CHARS)
        parts = [title]
        if aliases:
            parts.append("Aliases: " + ", ".join(dict.fromkeys(aliases)))
        if summary:
            parts.append("Summary: " + summary)
        if capability:
            parts.append("Capability: " + capability)
        if body_clean:
            parts.append(body_clean)
        embed_text = ". ".join(parts)
        content_hash = hashlib.sha256(embed_text.encode("utf-8")).hexdigest()[:16]

        entries.append(
            {
                "entry_id": rel,
                "rel_path": rel,
                "kind": kind,
                "title": title,
                "summary": summary or _clean_markdown_text(snippet, 120),
                "snippet": snippet,
                "aliases": list(dict.fromkeys(aliases)),
                "tags": list(dict.fromkeys(tags)),
                "links": _extract_wikilinks(body),
                "until_day": until_day,
                "in_archive": in_archive,
                "weight": weight,
                "last_touched": last_touched,
                "embed_text": embed_text,
                "content_hash": content_hash,
            }
        )

    decisions_path = root / "03-Decisions" / "README.md"
    if decisions_path.is_file():
        try:
            raw = decisions_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            raw = ""
        rel = str(decisions_path.relative_to(root)).replace("\\", "/")
        meta, body = parse_frontmatter(raw)
        for line in body.splitlines():
            s = line.strip()
            if not s.startswith("- "):
                continue
            m = re.match(r"-\s+\*\*(.*?)\*\*[：:]\s*(.*)", s)
            if not m:
                continue
            topic = m.group(1)
            bullet_body = m.group(2)
            topic_clean = re.sub(r"^\d{4}-\d{2}-\d{2}\s*\|\s*", "", topic).strip()
            date_m = re.match(r"^(\d{4}-\d{2}-\d{2})", topic.strip())
            date_str = date_m.group(1) if date_m else (meta.get("updated") or "")

            until_m = UNTIL_TAG_RE.search(s)
            until_day = parse_until_date(until_m.group(1)) if until_m else ""

            entry_hash = hashlib.sha1(topic_clean.encode("utf-8")).hexdigest()[:8]
            entry_id = f"{rel}#{entry_hash}"
            snippet = s[:MAX_SNIPPET_CHARS].rstrip() + ("..." if len(s) > MAX_SNIPPET_CHARS else "")
            embed_text = f"{topic_clean}: {_clean_markdown_text(bullet_body, EMBED_EXCERPT_CHARS)}"
            content_hash = hashlib.sha256(embed_text.encode("utf-8")).hexdigest()[:16]

            entries.append(
                {
                    "entry_id": entry_id,
                    "rel_path": rel,
                    "kind": "decision",
                    "title": topic_clean,
                    "summary": _clean_markdown_text(bullet_body, 120),
                    "snippet": snippet,
                    "aliases": [],
                    "tags": ["decision"],
                    "links": _extract_wikilinks(s),
                    "until_day": until_day,
                    "in_archive": 0,
                    "weight": 4.0,
                    "last_touched": date_str,
                    "embed_text": embed_text,
                    "content_hash": content_hash,
                }
            )

    return entries


def _resolve_wikilink_target(link: str, id_by_rel_no_ext: dict[str, str], id_by_stem: dict[str, str]) -> str | None:
    norm = link.strip().replace("\\", "/")
    if norm.endswith(".md"):
        norm = norm[:-3]
    low = norm.lower()
    if low in id_by_rel_no_ext:
        return id_by_rel_no_ext[low]
    stem = Path(norm).name.lower()
    return id_by_stem.get(stem)


def _rebuild_associations(db: sqlite3.Connection) -> int:
    rows = db.execute(
        "SELECT entry_id, rel_path, kind, aliases_json, tags_json, links_json, embedding FROM docs"
    ).fetchall()
    if not rows:
        db.execute("DELETE FROM associations")
        return 0

    id_by_rel_no_ext: dict[str, str] = {}
    id_by_stem: dict[str, str] = {}
    for r in rows:
        if "#" in r["entry_id"]:
            continue
        rel_no_ext = r["rel_path"][:-3] if r["rel_path"].lower().endswith(".md") else r["rel_path"]
        id_by_rel_no_ext[rel_no_ext.lower()] = r["entry_id"]
        id_by_stem[Path(r["rel_path"]).stem.lower()] = r["entry_id"]

    meta_map: dict[str, dict[str, Any]] = {}
    for r in rows:
        eid = r["entry_id"]
        raw_tags = json.loads(r["tags_json"] or "[]")
        raw_aliases = json.loads(r["aliases_json"] or "[]")
        raw_links = json.loads(r["links_json"] or "[]")
        cues = {
            str(x).strip().lower()
            for x in (raw_tags + raw_aliases)
            if str(x).strip() and str(x).strip().lower() not in GENERIC_TAGS and len(str(x).strip()) >= 2
        }
        resolved_links: set[str] = set()
        for lk in raw_links:
            target_id = _resolve_wikilink_target(str(lk), id_by_rel_no_ext, id_by_stem)
            if target_id and target_id != eid:
                resolved_links.add(target_id)
        meta_map[eid] = {
            "rel_path": r["rel_path"],
            "kind": r["kind"],
            "cues": cues,
            "links": resolved_links,
            "embedding": r["embedding"],
        }

    neighbors: dict[str, list[tuple[float, str, str]]] = {r["entry_id"]: [] for r in rows}
    ids = [r["entry_id"] for r in rows]
    n = len(ids)

    for i in range(n):
        id_a = ids[i]
        ma = meta_map[id_a]
        for j in range(i + 1, n):
            id_b = ids[j]
            mb = meta_map[id_b]
            same_file = ma["rel_path"] == mb["rel_path"]
            has_wikilink = (id_b in ma["links"]) or (id_a in mb["links"])
            if same_file and not has_wikilink:
                continue

            cos = _cosine_blob(ma["embedding"], mb["embedding"])
            overlap = ma["cues"] & mb["cues"]

            strength = 0.0
            reason = ""
            if has_wikilink:
                strength = round(max(0.85, cos), 4)
                reason = "wikilink"
            elif cos >= 0.70:
                strength = round(cos, 4)
                reason = "semantic"
            elif cos >= 0.56 and overlap:
                strength = round(min(0.84, cos + 0.05), 4)
                reason = "hybrid"

            if strength > 0.0:
                neighbors[id_a].append((strength, id_b, reason))
                neighbors[id_b].append((strength, id_a, reason))

    db.execute("DELETE FROM associations")
    edges: list[tuple[str, str, float, str]] = []
    for src_id, lst in neighbors.items():
        lst.sort(key=lambda item: (-item[0], item[1]))
        for strength, dst_id, reason in lst[:MAX_NEIGHBORS_PER_DOC]:
            edges.append((src_id, dst_id, strength, reason))

    db.executemany(
        "INSERT OR REPLACE INTO associations (src_id, dst_id, strength, reason) VALUES (?, ?, ?, ?)",
        edges,
    )
    return len(edges)


def build_index(
    *,
    vault_dir: Path | None = None,
    db_path: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally (or fully when force=True) build semantic vectors & 1-hop associations."""
    t0 = time.perf_counter()
    vdir = vault_dir or default_vault_dir()
    idx_path = db_path or default_index_path(vdir)
    model_info = resolve_model_paths()
    if model_info is None:
        return {
            "ok": False,
            "reason": "model_not_configured",
            "db_path": str(idx_path),
        }

    mdir, model_onnx, _ = model_info
    pooling = resolve_pooling(mdir)
    entries = collect_vault_entries(vdir)
    sig = _model_signature(model_onnx, pooling)
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()

    with closing(sqlite3.connect(idx_path, timeout=10.0)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(INDEX_SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            prev_sig_row = db.execute("SELECT v FROM meta WHERE k = 'model_sig'").fetchone()
            prev_ver_row = db.execute("SELECT v FROM meta WHERE k = 'schema_version'").fetchone()
            model_changed = (
                force
                or not prev_sig_row
                or prev_sig_row["v"] != sig
                or not prev_ver_row
                or prev_ver_row["v"] != SCHEMA_VERSION
            )

            existing_hashes: dict[str, str] = {}
            if not model_changed:
                for r in db.execute("SELECT entry_id, content_hash FROM docs"):
                    existing_hashes[r["entry_id"]] = r["content_hash"]

            active_ids = {e["entry_id"] for e in entries}
            stale_ids = [
                r["entry_id"]
                for r in db.execute("SELECT entry_id FROM docs")
                if r["entry_id"] not in active_ids
            ]
            if stale_ids:
                db.executemany("DELETE FROM docs WHERE entry_id = ?", [(x,) for x in stale_ids])

            to_encode = [
                e for e in entries if model_changed or existing_hashes.get(e["entry_id"]) != e["content_hash"]
            ]

            blobs = embed_texts([e["embed_text"] for e in to_encode], resolved=model_info) if to_encode else []
            for entry, blob in zip(to_encode, blobs, strict=True):
                db.execute(
                    """
                    INSERT OR REPLACE INTO docs (
                        entry_id, rel_path, kind, title, summary, snippet,
                        aliases_json, tags_json, links_json, until_day,
                        in_archive, weight, last_touched, content_hash, embedding, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry["entry_id"],
                        entry["rel_path"],
                        entry["kind"],
                        entry["title"],
                        entry["summary"],
                        entry["snippet"],
                        json.dumps(entry["aliases"], ensure_ascii=False),
                        json.dumps(entry["tags"], ensure_ascii=False),
                        json.dumps(entry["links"], ensure_ascii=False),
                        entry["until_day"],
                        entry["in_archive"],
                        entry["weight"],
                        entry["last_touched"],
                        entry["content_hash"],
                        blob,
                        now,
                    ),
                )

            to_encode_ids = {e["entry_id"] for e in to_encode}
            for entry in entries:
                if entry["entry_id"] in to_encode_ids:
                    continue
                db.execute(
                    """
                    UPDATE docs SET
                        until_day = ?, in_archive = ?, weight = ?, last_touched = ?,
                        tags_json = ?, links_json = ?, summary = ?, snippet = ?
                    WHERE entry_id = ?
                    """,
                    (
                        entry["until_day"],
                        entry["in_archive"],
                        entry["weight"],
                        entry["last_touched"],
                        json.dumps(entry["tags"], ensure_ascii=False),
                        json.dumps(entry["links"], ensure_ascii=False),
                        entry["summary"],
                        entry["snippet"],
                        entry["entry_id"],
                    ),
                )

            edge_count = _rebuild_associations(db)
            db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('model_sig', ?)", (sig,))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('model_dir', ?)", (str(mdir),))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('pooling', ?)", (pooling,))
            db.execute(
                "INSERT OR REPLACE INTO meta VALUES ('built_at', ?)",
                (datetime.datetime.now().isoformat(timespec="seconds"),),
            )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "ok": True,
        "db_path": str(idx_path),
        "model_dir": str(mdir),
        "pooling": pooling,
        "total_docs": len(entries),
        "encoded": len(to_encode),
        "removed": len(stale_ids),
        "edges": edge_count,
        "force": model_changed,
        "elapsed_ms": elapsed_ms,
    }


def _open_readonly(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.2)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


def index_status(
    *,
    vault_dir: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Read-only status check of optional local model and semantic index cache."""
    vdir = vault_dir or default_vault_dir()
    idx_path = db_path or default_index_path(vdir)
    model_info = resolve_model_paths()
    mdir = model_info[0] if model_info else None
    info: dict[str, Any] = {
        "model_available": model_info is not None,
        "model_dir": str(mdir) if mdir else "",
        "query_prefix": resolve_query_prefix(mdir),
        "pooling": resolve_pooling(mdir),
        "index_exists": idx_path.is_file(),
        "db_path": str(idx_path),
        "docs": 0,
        "edges": 0,
        "built_at": "",
        "stale_or_new": 0,
    }
    conn = _open_readonly(idx_path)
    if conn is None:
        return info
    try:
        with closing(conn) as db:
            meta = {r["k"]: r["v"] for r in db.execute("SELECT k, v FROM meta")}
            info["built_at"] = meta.get("built_at", "")
            info["schema_version"] = meta.get("schema_version", "")
            rows = db.execute("SELECT entry_id, content_hash FROM docs").fetchall()
            info["docs"] = len(rows)
            info["edges"] = db.execute("SELECT count(*) FROM associations").fetchone()[0]
            stored_hashes = {r["entry_id"]: r["content_hash"] for r in rows}
            current = collect_vault_entries(vdir)
            stale = sum(1 for e in current if stored_hashes.get(e["entry_id"]) != e["content_hash"])
            removed = sum(1 for eid in stored_hashes if eid not in {e["entry_id"] for e in current})
            info["stale_or_new"] = stale + removed
    except Exception:
        pass
    return info


def semantic_search(
    query: str,
    *,
    top_k: int = 5,
    min_cosine: float = 0.42,
    include_archive: bool = True,
    exclude_ids: set[str] | None = None,
    vault_dir: Path | None = None,
    db_path: Path | None = None,
    today: datetime.date | None = None,
) -> list[dict[str, Any]]:
    """Offline vector search against prebuilt read-only SQLite index. Strict Fail-Open."""
    q = (query or "").strip()
    if len(q) < 4:
        return []
    vdir = vault_dir or default_vault_dir()
    idx_path = db_path or default_index_path(vdir)
    conn = _open_readonly(idx_path)
    if conn is None:
        return []

    try:
        with closing(conn) as db:
            sql = "SELECT * FROM docs"
            if not include_archive:
                sql += " WHERE in_archive = 0"
            rows = db.execute(sql).fetchall()
    except Exception:
        return []

    if not rows:
        return []

    ref_day = today or datetime.date.today()
    active_rows = [r for r in rows if not is_expired(r["until_day"], ref_day)]
    if not active_rows:
        return []

    model_info = resolve_model_paths()
    if model_info is None:
        return []

    prefix = resolve_query_prefix(model_info[0])
    encoded_query = f"{prefix}{q}" if prefix else q
    try:
        q_blob = embed_texts([encoded_query], resolved=model_info)[0]
    except Exception:
        return []

    import numpy as np

    q_vec = np.frombuffer(q_blob, dtype="<f4")
    all_scored: list[tuple[float, float, sqlite3.Row]] = []
    for r in active_rows:
        doc_vec = np.frombuffer(r["embedding"], dtype="<f4")
        if doc_vec.shape != q_vec.shape:
            continue
        cos = float(q_vec @ doc_vec)
        rank_score = cos * (0.97 if r["in_archive"] else 1.0)
        all_scored.append((rank_score, cos, r))

    all_scored.sort(key=lambda item: (-item[0], item[2]["entry_id"]))
    excl = exclude_ids or set()
    results: list[dict[str, Any]] = []
    for idx, (rank_score, cos, r) in enumerate(all_scored):
        if cos < min_cosine:
            continue
        if r["entry_id"] in excl:
            continue
        next_rank = all_scored[idx + 1][0] if (idx + 1) < len(all_scored) else 0.0
        margin = round(rank_score - next_rank, 3)
        results.append(
            {
                "entry_id": r["entry_id"],
                "rel_path": r["rel_path"],
                "kind": r["kind"],
                "title": r["title"],
                "summary": r["summary"],
                "snippet": r["snippet"],
                "in_archive": bool(r["in_archive"]),
                "until_day": r["until_day"],
                "cosine": round(cos, 3),
                "margin": margin,
                "score": round(rank_score, 3),
            }
        )
        if len(results) >= max(1, top_k):
            break
    return results


def get_related_entries(
    anchor_ids: list[str],
    *,
    exclude_ids: set[str] | None = None,
    max_items: int = 1,
    min_strength: float = 0.64,
    include_archive: bool = True,
    vault_dir: Path | None = None,
    db_path: Path | None = None,
    today: datetime.date | None = None,
) -> list[dict[str, Any]]:
    """Pure SQLite 1-hop association lookup (<2ms, never imports ONNX/NumPy). Strict Fail-Open."""
    if not anchor_ids or max_items <= 0:
        return []
    vdir = vault_dir or default_vault_dir()
    idx_path = db_path or default_index_path(vdir)
    conn = _open_readonly(idx_path)
    if conn is None:
        return []

    excl = set(exclude_ids or set()) | set(anchor_ids)
    ref_day = today or datetime.date.today()
    found: list[dict[str, Any]] = []

    try:
        with closing(conn) as db:
            for anchor in anchor_ids:
                if len(found) >= max_items:
                    break
                anchor_row = db.execute(
                    "SELECT title, rel_path FROM docs WHERE entry_id = ?", (anchor,)
                ).fetchone()
                anchor_title = anchor_row["title"] if anchor_row else anchor
                anchor_rel = anchor_row["rel_path"] if anchor_row else ""

                rows = db.execute(
                    """
                    SELECT a.dst_id, a.strength, a.reason,
                           d.rel_path, d.kind, d.title, d.summary, d.snippet, d.until_day, d.in_archive
                    FROM associations a
                    JOIN docs d ON d.entry_id = a.dst_id
                    WHERE a.src_id = ? AND a.strength >= ?
                    ORDER BY a.strength DESC
                    LIMIT 5
                    """,
                    (anchor, min_strength),
                ).fetchall()

                for r in rows:
                    if len(found) >= max_items:
                        break
                    dst_id = r["dst_id"]
                    if dst_id in excl:
                        continue
                    if not include_archive and r["in_archive"]:
                        continue
                    if is_expired(r["until_day"], ref_day):
                        continue
                    if anchor_rel and r["rel_path"] == anchor_rel and r["reason"] != "wikilink":
                        continue
                    excl.add(dst_id)
                    found.append(
                        {
                            "entry_id": dst_id,
                            "rel_path": r["rel_path"],
                            "kind": r["kind"],
                            "title": r["title"],
                            "summary": r["summary"],
                            "snippet": r["snippet"],
                            "in_archive": bool(r["in_archive"]),
                            "strength": round(float(r["strength"]), 3),
                            "reason": r["reason"],
                            "anchor_id": anchor,
                            "anchor_title": anchor_title,
                        }
                    )
    except Exception:
        return []
    return found


if __name__ == "__main__":
    force_flag = "--force" in sys.argv[1:]
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(build_index(force=force_flag), ensure_ascii=False, indent=2))
