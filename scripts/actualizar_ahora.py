#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auditoría y Radar EN VIVO bajo demanda para Dropshipping Hunter (sin /browser).

  python scripts/actualizar_ahora.py               # dispara el robot en GitHub, espera, baja y resume
  python scripts/actualizar_ahora.py --solo-resumen  # solo imprime el resumen local (audit_results + radar)

Pasos:
  1. Toma el token de GitHub ya guardado en la PC (git credential fill, sin contraseñas hardcodeadas).
  2. Dispara workflow_dispatch de actualizar_tendencias.yml (rama main) en anderssonfranco78-jpg/dropshipping_hunter.
  3. Espera a que la corrida termine en GitHub Actions.
  4. git pull --ff-only --autostash (sin ventanas en Windows) para bajar data/.
  5. Imprime cuántas fuentes responden, el resumen de los 9 productos (tier, score, precio, costo, ganancia neta,
     margen, trends, compras/mes en Amazon) + Top 6 del Radar + productos que suben en Amazon.
El token nunca se imprime ni se guarda.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
REPO = "anderssonfranco78-jpg/dropshipping_hunter"
WORKFLOW = "actualizar_tendencias.yml"
BRANCH = "main"
API = f"https://api.github.com/repos/{REPO}"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def run(cmd: List[str], **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
        **kw,
    )


def github_token() -> str:
    res = run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n", timeout=30)
    for line in res.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    return ""


def api(method: str, path: str, token: str, body: Optional[dict] = None) -> tuple:
    req = urllib.request.Request(
        f"{API}/{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else {}
        except ValueError:
            return exc.code, {}


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def find_dispatched_run(runs: List[Dict[str, Any]], since: datetime) -> Optional[Dict[str, Any]]:
    cands = [
        r
        for r in runs
        if r.get("event") == "workflow_dispatch"
        and parse_ts(r.get("created_at", "1970-01-01T00:00:00Z")) >= since - timedelta(seconds=5)
    ]
    return max(cands, key=lambda r: r.get("created_at", ""), default=None)


SOURCE_ICONS = {"viva": "🟢", "cache": "🔵", "respaldo": "🟡", "caida": "🔴", "apagada": "⚪"}


def source_lines(health: Dict[str, Any]) -> List[str]:
    """'Fuentes: 4 de 8 respondiendo' + one line per source. Empty for health files of older versions."""
    ls = health.get("live_sources") or {}
    if not ls:
        return []
    out = [f"Fuentes: {ls['responding']} de {ls['total']} respondiendo "
           f"({ls['live_now']} en vivo ahora, {ls['cached']} con medición de hace menos de un día)"]
    for x in ls["detail"]:
        text = {"viva": f"en vivo · {x['live']} consultas", "cache": f"medición reciente · {x['cached']} datos",
                "respaldo": f"no respondió ahora · se usan {x.get('fallback', 0) + x['cached']} mediciones reales ya guardadas",
                "caida": "no respondió", "apagada": "apagada"}[x["state"]]
        why = f" — {x['reason']}" if x.get("reason") and x["state"] in ("respaldo", "caida", "apagada") else ""
        out.append(f"  {SOURCE_ICONS[x['state']]} {x['label']:<26}{text}{why}")
    return out


def compact(n: Any) -> str:
    n = int(n or 0)
    return f"{n / 1000:.0f}K" if n >= 1000 else str(n)


def summarize() -> str:
    data_dir = ROOT / "data"
    health_path = data_dir / "data_health.json"
    audit_path = data_dir / "audit_results.json"
    radar_path = data_dir / "radar.json"
    ideas_path = data_dir / "radar_ideas.json"

    updated = "—"
    red_alerts: List[str] = []
    h: Dict[str, Any] = {}
    if health_path.exists():
        h = json.loads(health_path.read_text(encoding="utf-8"))
        updated = str(h.get("generated_at", "—"))
        red_alerts = list(h.get("alerts_red") or [])

    lines = [f"Dropshipping Hunter · datos del {updated}", ""]
    sources = source_lines(h)
    if sources:
        lines += sources + [""]
    if audit_path.exists():
        items = json.loads(audit_path.read_text(encoding="utf-8"))
        head = (
            f"{'Producto':<20}{'Veredicto':<15}{'Score':>6}  "
            f"{'Venta':>7}  {'Costo':>7}  {'Neta':>7}  {'Margen':>7}  {'Trends':>7}  {'Amazon/mes':>10}"
        )
        lines += [head, "-" * len(head)]
        for it in items:
            c = it.get("candidate") or {}
            fin = it.get("financials") or {}
            name = str(c.get("name", "?")).split("—")[0].replace("™", "").strip()[:19]
            tier = str(it.get("tier", "?"))
            label = "No hacerle Ads" if tier == "DISQUALIFIED" else tier
            score = f"{float(it.get('composite_score') or 0):.1f}"
            price = float(c.get("suggested_price") or 0)
            cost = float(c.get("supplier_cost") or 0) + float(c.get("shipping_cost") or 0)
            net = float(fin.get("net_profit") or 0)
            margin = float(fin.get("net_margin_pct") or 0)
            trend = float(c.get("google_trends_momentum") or 0)
            amz = c.get("amazon") or {}
            bought = ">=" + compact(amz["units_month_top10"]) if amz.get("units_month_top10") else "—"
            lines.append(
                f"{name:<20}{label:<15}{score:>6}  "
                f"${price:>6.2f}  ${cost:>6.2f}  ${net:>6.2f}  {margin:>6.1f}%  {trend:>+6.1f}  {bought:>10}"
            )
        lines.append("-" * len(head))

    if radar_path.exists():
        rad = json.loads(radar_path.read_text(encoding="utf-8"))
        meta_map: Dict[str, Dict[str, Any]] = {}
        if ideas_path.exists():
            meta_map = {x["id"]: x for x in json.loads(ideas_path.read_text(encoding="utf-8")).get("ideas", [])}
        rows = []
        for k, v in (rad.get("ideas") or {}).items():
            market = v.get("market") or {}
            if isinstance(market.get("score"), (int, float)):
                rows.append((meta_map.get(k, {}), k, v, market["score"]))
        rows.sort(key=lambda x: x[3], reverse=True)
        lines += ["", f"Top 6 Radar (ideas por validar en DSers · {rad.get('updated_at', '—')}):"]
        for i, (m, k, v, score) in enumerate(rows[:6], 1):
            tr = v.get("trends") or {}
            yt = v.get("youtube") if v.get("youtube_status") == "LIVE" else None
            amz = (v.get("demand") or {}).get("amazon") or {}
            bits = [f"mercado {score}/100" + (" (parcial: falta medir video)" if not yt else "")]
            if yt:
                bits.append(f"Shorts mediana {compact(yt.get('median_views_top10'))} vistas")
            if isinstance(tr.get("momentum_pct"), (int, float)) and not tr.get("low_volume"):
                bits.append(f"Trends {tr['momentum_pct']:+.0f}%")
            if amz.get("units_month_top10"):
                bits.append(f"Amazon >={compact(amz['units_month_top10'])}/mes")
            lines.append(f"  {i}. {m.get('name', k)} ({m.get('niche', '')}) · " + " · ".join(bits))

    sys.path.insert(0, str(ROOT))
    from hunter.radar import radar_discoveries

    found = radar_discoveries(data_dir)
    if found:
        lines += ["", "Suben en los más vendidos de Amazon EE. UU. (ideas sin evaluar):"]
        for x in found[:6]:
            move = "nuevo en el top 30" if x["rank_prev"] is None else f"del #{x['rank_prev']}"
            lines.append(f"  #{x['rank']} {x['department']} ({move}) · ${x['price']:.2f} · {x['title'][:70]}")

    if red_alerts:
        lines += ["", "Alertas rojas:"] + [f"  - {a}" for a in red_alerts]
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Dispara el robot de Dropshipping Hunter en GitHub y baja data/.")
    ap.add_argument("--solo-resumen", action="store_true", help="No dispara nada; solo resume los JSON locales")
    ap.add_argument("--timeout", type=int, default=900, help="Segundos máximos de espera (por defecto 900)")
    args = ap.parse_args(argv)
    if args.solo_resumen:
        print(summarize())
        return 0

    token = github_token()
    if not token:
        print("ERROR: no hay token de GitHub guardado en esta PC (git credential fill vacío).")
        return 2

    since = datetime.now(timezone.utc)
    status, body = api("POST", f"actions/workflows/{WORKFLOW}/dispatches", token, {"ref": BRANCH})
    if status != 204:
        print(f"ERROR: GitHub no aceptó el disparo (HTTP {status}): {body.get('message', '')}")
        return 3
    print(f"[1/4] Hunter disparado en GitHub ({datetime.now():%H:%M:%S}). Buscando la corrida…")

    run_info = None
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        _, data = api("GET", f"actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=10", token)
        run_info = find_dispatched_run(data.get("workflow_runs", []), since)
        if run_info and run_info.get("status") == "completed":
            break
        time.sleep(8)
    if not run_info:
        print("ERROR: no apareció la corrida en GitHub Actions a tiempo.")
        return 4
    if run_info.get("status") != "completed":
        print(f"AVISO: la corrida sigue en curso tras {args.timeout} s: {run_info.get('html_url')}")
        return 5
    secs = int((parse_ts(run_info["updated_at"]) - parse_ts(run_info["created_at"])).total_seconds())
    print(f"[2/4] Corrida terminada: {run_info.get('conclusion')} en {secs} s · {run_info.get('html_url')}")
    if run_info.get("conclusion") != "success":
        print("ERROR: la corrida no terminó bien; revisa el enlace de arriba.")
        return 6

    pull = run(["git", "pull", "--ff-only", "--autostash", "origin", BRANCH], timeout=120)
    if pull.returncode != 0:
        print(f"ERROR en git pull: {(pull.stderr or pull.stdout).strip()[:300]}")
        return 7
    head = run(["git", "log", "-1", "--format=%h %s"]).stdout.strip()
    print(f"[3/4] PC actualizada · {head}")
    print("[4/4] Resumen:\n")
    print(summarize())
    return 0


if __name__ == "__main__":
    sys.exit(main())
