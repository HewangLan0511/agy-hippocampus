#!/usr/bin/env python3
"""Pure-copy installer / uninstaller for agy-hippocampus.
Zero external dependencies. Never deletes your Obsidian memory vault on uninstall.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "agy-hippocampus"
RUNTIME_ITEMS = [
    "plugin.json",
    "hooks.json",
    "rules",
    "skills",
    "scripts",
    "vault-template",
    "LICENSE",
]


def default_plugins_dir() -> Path:
    return Path.home() / ".gemini" / "config" / "plugins"


def install(repo_root: Path, plugins_dir: Path, init_vault: bool, vault_override: str | None) -> int:
    target = plugins_dir / PLUGIN_NAME
    plugins_dir.mkdir(parents=True, exist_ok=True)

    if target.exists() or target.is_symlink():
        if target.is_symlink():
            target.unlink()
        else:
            shutil.rmtree(target)

    target.mkdir(parents=True, exist_ok=True)
    for item in RUNTIME_ITEMS:
        src = repo_root / item
        if not src.exists():
            continue
        dest = target / item
        if src.is_dir():
            shutil.copytree(
                src,
                dest,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
        else:
            shutil.copy2(src, dest)

    print(f"Installed {PLUGIN_NAME} -> {target}")

    if init_vault:
        env = dict(os.environ)
        if vault_override:
            env["AGY_MEMORY_VAULT"] = vault_override
        subprocess.run(
            [sys.executable, str(target / "scripts" / "memory_tool.py"), "init"],
            env=env,
            check=True,
        )

    return 0


def uninstall(plugins_dir: Path) -> int:
    target = plugins_dir / PLUGIN_NAME
    if not target.exists() and not target.is_symlink():
        print(f"Not installed: {target}")
        return 0
    if target.is_symlink():
        target.unlink()
    else:
        shutil.rmtree(target)
    print(f"Uninstalled {PLUGIN_NAME} from {target} (your memory vault was NOT touched).")
    return 0


def status(plugins_dir: Path) -> int:
    target = plugins_dir / PLUGIN_NAME
    vault = Path(os.environ.get("AGY_MEMORY_VAULT", "")).expanduser() if os.environ.get("AGY_MEMORY_VAULT") else Path.home() / "AgyMemory"
    print(f"Plugin path : {target} ({'INSTALLED' if target.exists() else 'NOT INSTALLED'})")
    print(f"Vault path  : {vault} ({'EXISTS' if vault.exists() else 'NOT INITIALIZED'})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Install or uninstall agy-hippocampus")
    parser.add_argument("--plugins-dir", default=str(default_plugins_dir()), help="Target Antigravity plugins directory")
    parser.add_argument("--vault", default=None, help="Optional vault path to initialize (defaults to $AGY_MEMORY_VAULT or ~/AgyMemory)")
    parser.add_argument("--no-init-vault", action="store_true", help="Skip seeding the Obsidian memory vault")
    parser.add_argument("--uninstall", action="store_true", help="Remove plugin files (keeps memory vault intact)")
    parser.add_argument("--status", action="store_true", help="Show install and vault status")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    plugins_dir = Path(args.plugins_dir).expanduser()

    if args.status:
        return status(plugins_dir)
    if args.uninstall:
        return uninstall(plugins_dir)
    return install(repo_root, plugins_dir, init_vault=not args.no_init_vault, vault_override=args.vault)


if __name__ == "__main__":
    sys.exit(main())
