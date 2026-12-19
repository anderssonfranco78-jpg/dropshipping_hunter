#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sincronizador silencioso PC <-> GitHub de Dropshipping Hunter.

Se ejecuta con pythonw.exe (lanzado por wscript //B desde la Tarea Programada
"DropshippingHunter_SyncGitHub"): cero ventanas negras. Mantiene data/ local
sincronizada con lo que el robot de GitHub Actions publica cada 6 horas.

Uso manual:  pythonw scripts/sync_github_silencioso.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "sync_github.log"
BRANCH = "main"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def log(msg: str) -> None:
    LOG_DIR.mkdir(exist_ok=True)
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n"
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(line)
    lines = LOG_FILE.read_text(encoding="utf-8").splitlines(True)
    if len(lines) > 400:
        LOG_FILE.write_text("".join(lines[-400:]), encoding="utf-8")


def git(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=NO_WINDOW,
    )


def main() -> int:
    try:
        if git("rev-parse", "--is-inside-work-tree").returncode != 0:
            log("ERROR: la carpeta no es un repositorio git")
            return 1
        fetch = git("fetch", "origin", BRANCH)
        if fetch.returncode != 0:
            log(f"Sin internet o GitHub no responde: {fetch.stderr.strip()[:200]}")
            return 1

        pull = git("pull", "--rebase", "--autostash", "origin", BRANCH)
        if pull.returncode != 0:
            git("rebase", "--abort")
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            audit = ROOT / "data" / "audit_results.json"
            if audit.exists():
                LOG_DIR.mkdir(exist_ok=True)
                backup = LOG_DIR / f"audit_results_local_{stamp}.json"
                shutil.copy2(audit, backup)
                log(f"Choque con GitHub: copia local guardada en {backup.name}")
            git("checkout", "--", "data/audit_results.json", "data/radar.json", "data/data_health.json")
            pull = git("pull", "--rebase", "--autostash", "origin", BRANCH)

        behind = git("rev-list", "--count", f"HEAD..origin/{BRANCH}").stdout.strip()
        ahead = git("rev-list", "--count", f"origin/{BRANCH}..HEAD").stdout.strip()
        head = git("log", "-1", "--format=%h %ci %s").stdout.strip()
        log(f"OK pull rc={pull.returncode} | atras={behind} adelante={ahead} | HEAD {head}")
        return 0 if pull.returncode == 0 else 1
    except Exception as exc:
        log(f"ERROR inesperado: {exc!r}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
