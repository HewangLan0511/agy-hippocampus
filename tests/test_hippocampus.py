#!/usr/bin/env python3
"""Automated end-to-end test suite for agy-hippocampus v2.0 (stdlib unittest only)."""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"


def run_script(
    script: str,
    args: list[str] | None = None,
    *,
    stdin_obj: dict | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SCRIPTS_DIR / script), *(args or [])]
    return subprocess.run(
        cmd,
        input=json.dumps(stdin_obj) if stdin_obj is not None else None,
        text=True,
        capture_output=True,
        env=env,
        cwd=str(REPO_ROOT),
        check=check,
    )


class TestAgyHippocampusV2(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.vault = self.tmp / "vault"
        self.env = dict(os.environ, AGY_MEMORY_VAULT=str(self.vault))
        run_script("memory_tool.py", ["init"], env=self.env)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_manifests_valid_json(self) -> None:
        plugin = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        hooks = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "agy-hippocampus")
        self.assertEqual(plugin["version"], "2.0.0")
        self.assertIn("SessionStart", hooks["agy-hippocampus"])
        self.assertIn("PreInvocation", hooks["agy-hippocampus"])
        self.assertIn("Stop", hooks["agy-hippocampus"])

    def test_session_start_dual_card_working_memory_and_subagent(self) -> None:
        # Seed a recent sharded inbox entry from another window
        today = datetime.date.today().isoformat()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        shard_dir = self.vault / "98-Inbox" / today
        shard_dir.mkdir(parents=True, exist_ok=True)
        (shard_dir / "other123.jsonl").write_text(
            json.dumps({"ts": now_iso, "conv": "other123", "ws": "/proj/alpha", "step": 1, "role": "user", "text": "Refactored cache layer"}) + "\n"
            + json.dumps({"ts": now_iso, "conv": "other123", "ws": "/proj/alpha", "step": 2, "role": "assistant", "text": "All cache tests passing"}) + "\n",
            encoding="utf-8",
        )

        r_main = json.loads(
            run_script("session_start.py", stdin_obj={"conversationId": "c1", "isSubagent": False}, env=self.env).stdout
        )
        self.assertIn("injectSteps", r_main)
        msg = r_main["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Core & Radar Loaded", msg)
        self.assertIn("Locked Core Card", msg)
        self.assertIn("Active Project Radar", msg)
        self.assertIn("Working Memory", msg)
        self.assertIn("Refactored cache layer", msg)

        r_sub = json.loads(
            run_script("session_start.py", stdin_obj={"conversationId": "c2", "isSubagent": True}, env=self.env).stdout
        )
        self.assertEqual(r_sub, {})

    def test_legacy_impressions_fallback(self) -> None:
        (self.vault / "00-Core.md").unlink(missing_ok=True)
        (self.vault / "00-Radar.md").unlink(missing_ok=True)
        (self.vault / "00-Impressions.md").write_text("# Legacy Impressions\n- Legacy item\n", encoding="utf-8")

        r_main = json.loads(
            run_script("session_start.py", stdin_obj={"conversationId": "leg1", "isSubagent": False}, env=self.env).stdout
        )
        msg = r_main["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Legacy Impressions", msg)

    def test_pre_invocation_fast_path_alias_flashback_delta_sync_and_compact(self) -> None:
        (self.vault / "02-Projects" / "quantum-router.md").write_text(
            "---\ntitle: Quantum Router (quantum-router)\naliases: [edge-gw, qrouter]\ntags: [project, networking]\n---\n\n# Quantum Router\nCustom edge proxy router.\n",
            encoding="utf-8",
        )
        (self.vault / "03-Decisions" / "README.md").write_text(
            "---\ntitle: Decisions\n---\n\n- **2026-10-01 | Redis Cluster Timeout Policy**: Keep connect timeout under 200ms.\n",
            encoding="utf-8",
        )
        transcript = self.tmp / "transcript.jsonl"
        transcript.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "<USER_REQUEST>hi</USER_REQUEST>"}) + "\n",
            encoding="utf-8",
        )

        # Initialize runtime via SessionStart
        run_script("session_start.py", stdin_obj={"conversationId": "c1", "isSubagent": False}, env=self.env)

        # Steady-state invocationNum > 0 -> 0 injection
        r_loop = json.loads(
            run_script(
                "pre_invocation.py",
                stdin_obj={"conversationId": "c1", "invocationNum": 1, "lastUserInput": "edge-gw"},
                env=self.env,
            ).stdout
        )
        self.assertEqual(r_loop, {})

        # Fresh user input triggers single-shot flashback via colloquial alias + decision keyword
        r_fb = json.loads(
            run_script(
                "pre_invocation.py",
                stdin_obj={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "isSubagent": False,
                    "lastUserInput": "Let's debug edge-gw and Redis timeout",
                    "transcriptPath": str(transcript),
                },
                env=self.env,
            ).stdout
        )
        msg = r_fb["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Flashback", msg)
        self.assertIn("Quantum Router", msg)
        self.assertIn("Redis", msg)

        # Second mention in same conversation is deduplicated -> {}
        r_dup = json.loads(
            run_script(
                "pre_invocation.py",
                stdin_obj={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "isSubagent": False,
                    "lastUserInput": "Check edge-gw and Redis again",
                    "transcriptPath": str(transcript),
                },
                env=self.env,
            ).stdout
        )
        self.assertEqual(r_dup, {})

        # Parallel window writes new shard -> live delta sync on next turn
        today = datetime.date.today().isoformat()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        shard_dir = self.vault / "98-Inbox" / today
        shard_dir.mkdir(parents=True, exist_ok=True)
        time.sleep(0.05)
        (shard_dir / "peer9999.jsonl").write_text(
            json.dumps({"ts": now_iso, "conv": "peer9999", "ws": "/proj/beta", "step": 1, "role": "user", "text": "Finished DB migration"}) + "\n",
            encoding="utf-8",
        )
        # Also seed a current-session user turn in inbox for /compact recovery
        (shard_dir / "c1.jsonl").write_text(
            json.dumps({"ts": now_iso, "conv": "c1", "ws": "/proj/main", "step": 5, "role": "user", "text": "Keep retry backoff capped at 3s"}) + "\n",
            encoding="utf-8",
        )

        r_delta = json.loads(
            run_script(
                "pre_invocation.py",
                stdin_obj={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "isSubagent": False,
                    "lastUserInput": "What else happened?",
                    "transcriptPath": str(transcript),
                },
                env=self.env,
            ).stdout
        )
        delta_msg = r_delta["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Live Cross-Session Delta Sync", delta_msg)
        self.assertIn("Finished DB migration", delta_msg)

        # /compact checkpoint re-anchors dual cards + recovers current-session user turns
        with transcript.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"step_index": 30, "type": "CHECKPOINT", "source": "SYSTEM"}) + "\n")
        r_cmp = json.loads(
            run_script(
                "pre_invocation.py",
                stdin_obj={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "isSubagent": False,
                    "lastUserInput": "Continue",
                    "transcriptPath": str(transcript),
                },
                env=self.env,
            ).stdout
        )
        cmp_msg = r_cmp["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Re-anchored After /compact", cmp_msg)
        self.assertIn("Keep retry backoff capped at 3s", cmp_msg)

    def test_stop_capture_sharded_inbox_and_dump_clear(self) -> None:
        transcript = self.tmp / "t_stop.jsonl"
        transcript.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "<USER_REQUEST>Build API</USER_REQUEST>", "created_at": "2026-10-01T10:00:00Z"}) + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "content": "Done!", "created_at": "2026-10-01T10:00:05Z"}) + "\n",
            encoding="utf-8",
        )
        run_script("stop_capture.py", stdin_obj={"conversationId": "sub1", "isSubagent": True, "transcriptPath": str(transcript)}, env=self.env)
        today = datetime.date.today().isoformat()
        self.assertFalse((self.vault / "98-Inbox" / today).exists())

        run_script("stop_capture.py", stdin_obj={"conversationId": "main1234abcd", "isSubagent": False, "transcriptPath": str(transcript)}, env=self.env)
        shard_file = self.vault / "98-Inbox" / today / "main1234.jsonl"
        self.assertTrue(shard_file.is_file())
        self.assertEqual(len(shard_file.read_text(encoding="utf-8").splitlines()), 2)
        rt = json.loads((self.vault / "98-Inbox" / "runtime" / "main1234abcd.json").read_text(encoding="utf-8"))
        self.assertEqual(rt["stop_last_step"], 2)

        dump_out = run_script("memory_tool.py", ["inbox-dump"], env=self.env).stdout
        self.assertIn("INBOX_ENTRIES: 2", dump_out)
        self.assertIn("Build API", dump_out)

        clear_out = run_script("memory_tool.py", ["inbox-clear"], env=self.env).stdout
        self.assertIn("CLEARED 1 inbox file(s)", clear_out)
        self.assertFalse(shard_file.exists())

    def test_build_radar_and_core_check(self) -> None:
        for i in range(1, 7):
            day = f"2026-12-0{i}"
            (self.vault / "02-Projects" / f"proj-{i}.md").write_text(
                f"---\ntitle: Project {i}\nstatus: active\nlast_touched: {day}\nsummary: Summary for project {i}\n---\n\nBody {i}.\n",
                encoding="utf-8",
            )
        out = run_script("memory_tool.py", ["build-radar", "--top", "5"], env=self.env).stdout
        self.assertIn("shown=5 total=6 shelved=1", out)
        radar_txt = (self.vault / "00-Radar.md").read_text(encoding="utf-8")
        self.assertIn("Project 6", radar_txt)
        self.assertNotIn("Project 1", radar_txt)
        self.assertIn("1 additional project(s)", radar_txt)

        cc_ok = run_script("memory_tool.py", ["core-check"], env=self.env)
        self.assertEqual(cc_ok.returncode, 0)
        self.assertIn("state=OK", cc_ok.stdout)

        (self.vault / "00-Core.md").write_text("x" * 850, encoding="utf-8")
        cc_over = run_script("memory_tool.py", ["core-check"], env=self.env, check=False)
        self.assertEqual(cc_over.returncode, 2)
        self.assertIn("OVER_LIMIT", cc_over.stdout)

    def test_candidate_lifecycle_and_gc(self) -> None:
        # Day 1, session 1 -> observing
        r1 = run_script(
            "memory_tool.py",
            [
                "candidate-record",
                "--id", "eng-uv",
                "--category", "engineering",
                "--scope", "global",
                "--action", "add",
                "--rule", "Use uv for Python dependencies",
                "--evidence", "always use uv",
                "--session", "s1",
                "--date", "2026-12-01",
            ],
            env=self.env,
        ).stdout
        self.assertIn("CREATED: id=eng-uv status=observing", r1)

        # Same day, different session -> still observing (must cross days!)
        r2 = run_script(
            "memory_tool.py",
            [
                "candidate-record",
                "--id", "eng-uv",
                "--category", "engineering",
                "--rule", "Use uv for Python dependencies",
                "--session", "s2",
                "--date", "2026-12-01",
            ],
            env=self.env,
        ).stdout
        self.assertIn("UPDATED: id=eng-uv status=observing days=1 sessions=2", r2)

        # Next day, new session -> promoted to ready
        r3 = run_script(
            "memory_tool.py",
            [
                "candidate-record",
                "--id", "eng-uv",
                "--category", "engineering",
                "--rule", "Use uv for Python dependencies",
                "--session", "s3",
                "--date", "2026-12-02",
            ],
            env=self.env,
        ).stdout
        self.assertIn("PROMOTED_TO_READY: id=eng-uv status=ready days=2 sessions=3", r3)
        self.assertTrue((self.vault / "01-Profile" / "core-candidates.md").is_file())

        # SessionStart surfaces ready candidate hint
        ss = json.loads(
            run_script("session_start.py", stdin_obj={"conversationId": "c_hint", "isSubagent": False}, env=self.env).stdout
        )
        self.assertIn("eng-uv", ss["injectSteps"][0]["systemMessage"]["systemMessage"])

        # Snooze hides it
        run_script(
            "memory_tool.py",
            ["candidate-decide", "--id", "eng-uv", "--decision", "snooze", "--days", "7"],
            env=self.env,
        )
        ss2 = json.loads(
            run_script("session_start.py", stdin_obj={"conversationId": "c_hint2", "isSubagent": False}, env=self.env).stdout
        )
        self.assertNotIn("eng-uv", ss2["injectSteps"][0]["systemMessage"]["systemMessage"])

        # Dismiss enforces cooldown
        run_script(
            "memory_tool.py",
            ["candidate-decide", "--id", "eng-uv", "--decision", "dismiss", "--date", "2026-12-03", "--days", "60"],
            env=self.env,
        )
        r_cool = run_script(
            "memory_tool.py",
            [
                "candidate-record",
                "--id", "eng-uv",
                "--rule", "Use uv for Python dependencies",
                "--session", "s4",
                "--date", "2026-12-10",
            ],
            env=self.env,
        ).stdout
        self.assertIn("SKIPPED_DISMISSED_COOLDOWN", r_cool)

        # Stale single-hit observation expires on GC
        run_script(
            "memory_tool.py",
            [
                "candidate-record",
                "--id", "stale-1",
                "--rule", "One-off remark",
                "--session", "s9",
                "--date", "2026-11-01",
            ],
            env=self.env,
        )
        gc_out = run_script("memory_tool.py", ["candidate-gc", "--date", "2026-12-10"], env=self.env).stdout
        self.assertIn("removed_observing=1", gc_out)

    def test_decay_revive_and_backup(self) -> None:
        old_date = (datetime.date.today() - datetime.timedelta(days=120)).isoformat()
        stale = self.vault / "02-Projects" / "old-demo.md"
        stale.write_text(
            f"---\ntitle: Old Demo\ncategory: project\nweight: 2.0\nlast_touched: {old_date}\ncapability: Demo CLI\n---\n\nOld project.\n",
            encoding="utf-8",
        )
        dry_out = run_script("memory_tool.py", ["decay"], env=self.env).stdout
        self.assertIn("must NOT be archived automatically", dry_out)
        self.assertTrue(stale.exists())

        out = run_script("memory_tool.py", ["decay", "--apply"], env=self.env).stdout
        self.assertIn("MOVED to 99-Archive", out)
        self.assertFalse(stale.exists())
        self.assertTrue((self.vault / "99-Archive" / "old-demo.md").exists())

        # Touch twice -> auto-revive back to 02-Projects/
        run_script("memory_tool.py", ["touch", "99-Archive/old-demo.md"], env=self.env)
        out2 = run_script("memory_tool.py", ["touch", "99-Archive/old-demo.md"], env=self.env).stdout
        self.assertIn("REVIVED", out2)
        self.assertTrue(stale.exists())

        # Pack backup
        out_dir = self.tmp / "backups"
        zpath = Path(run_script("memory_tool.py", ["pack-backup", "--out-dir", str(out_dir)], env=self.env).stdout.strip())
        self.assertTrue(zpath.is_file())
        with zipfile.ZipFile(zpath) as zf:
            names = zf.namelist()
            self.assertIn("_persona/RESTORE.md", names)
            self.assertIn("00-Core.md", names)
            self.assertIn("00-Radar.md", names)


if __name__ == "__main__":
    unittest.main()
