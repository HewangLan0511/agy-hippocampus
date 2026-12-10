#!/usr/bin/env python3
"""Automated end-to-end test suite for agy-hippocampus (stdlib unittest only)."""

from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"


def run_script(script: str, args: list[str] | None = None, *, stdin_obj: dict | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SCRIPTS_DIR / script), *(args or [])]
    return subprocess.run(
        cmd,
        input=json.dumps(stdin_obj) if stdin_obj is not None else None,
        text=True,
        capture_output=True,
        env=env,
        cwd=str(REPO_ROOT),
        check=True,
    )


class TestAgyHippocampus(unittest.TestCase):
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
        self.assertIn("SessionStart", hooks["agy-hippocampus"])
        self.assertIn("PreInvocation", hooks["agy-hippocampus"])
        self.assertIn("Stop", hooks["agy-hippocampus"])

    def test_session_start_main_and_subagent(self) -> None:
        r_main = json.loads(
            run_script("session_start.py", stdin_obj={"conversationId": "c1", "isSubagent": False}, env=self.env).stdout
        )
        self.assertIn("injectSteps", r_main)
        self.assertIn("Surface Impressions", r_main["injectSteps"][0]["systemMessage"]["systemMessage"])

        r_sub = json.loads(
            run_script("session_start.py", stdin_obj={"conversationId": "c2", "isSubagent": True}, env=self.env).stdout
        )
        self.assertEqual(r_sub, {})

    def test_pre_invocation_fast_path_flashback_dedupe_and_compact(self) -> None:
        (self.vault / "02-Projects" / "quantum-router.md").write_text(
            "---\ntitle: Quantum Router (quantum-router)\ntags: [project, networking]\n---\n\n# Quantum Router\nCustom edge proxy router.\n",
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

        # Steady-state invocationNum > 0 -> 0 injection
        r_loop = json.loads(
            run_script(
                "pre_invocation.py",
                stdin_obj={"conversationId": "c1", "invocationNum": 1, "lastUserInput": "quantum-router"},
                env=self.env,
            ).stdout
        )
        self.assertEqual(r_loop, {})

        # Fresh user input triggers single-shot flashback
        r_fb = json.loads(
            run_script(
                "pre_invocation.py",
                stdin_obj={
                    "conversationId": "c1",
                    "invocationNum": 0,
                    "isSubagent": False,
                    "lastUserInput": "Let's debug quantum-router and Redis timeout",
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
                    "lastUserInput": "Check quantum-router and Redis again",
                    "transcriptPath": str(transcript),
                },
                env=self.env,
            ).stdout
        )
        self.assertEqual(r_dup, {})

        # /compact checkpoint re-anchors surface impressions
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
        self.assertIn("Re-anchored After /compact", r_cmp["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_stop_capture_sharded_and_subagent_skipped(self) -> None:
        transcript = self.tmp / "t_stop.jsonl"
        transcript.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "<USER_REQUEST>Build API</USER_REQUEST>", "created_at": "2026-10-01T10:00:00Z"}) + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "content": "Done!", "created_at": "2026-10-01T10:00:05Z"}) + "\n",
            encoding="utf-8",
        )
        run_script("stop_capture.py", stdin_obj={"conversationId": "sub1", "isSubagent": True, "transcriptPath": str(transcript)}, env=self.env)
        self.assertEqual(list((self.vault / "98-Inbox").glob("*.jsonl")), [])

        run_script("stop_capture.py", stdin_obj={"conversationId": "main1", "isSubagent": False, "transcriptPath": str(transcript)}, env=self.env)
        inbox = list((self.vault / "98-Inbox").glob("*.jsonl"))
        self.assertEqual(len(inbox), 1)
        self.assertEqual(len(inbox[0].read_text(encoding="utf-8").splitlines()), 2)
        rt = json.loads((self.vault / "98-Inbox" / "runtime" / "main1.json").read_text(encoding="utf-8"))
        self.assertEqual(rt["stop_last_step"], 2)

    def test_decay_revive_and_backup(self) -> None:
        old_date = (datetime.date.today() - datetime.timedelta(days=120)).isoformat()
        stale = self.vault / "02-Projects" / "old-demo.md"
        stale.write_text(
            f"---\ntitle: Old Demo\ncategory: project\nweight: 2.0\nlast_touched: {old_date}\ncapability: Demo CLI\n---\n\nOld project.\n",
            encoding="utf-8",
        )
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
            self.assertIn("_persona/RESTORE.md", zf.namelist())
            self.assertIn("00-Impressions.md", zf.namelist())


if __name__ == "__main__":
    unittest.main()
