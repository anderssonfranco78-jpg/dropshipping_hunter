"""Master CLI Entrypoint: Dropshipping Winner Intelligence & Prospecting System.

Unified programmatically driven entrypoint coordinating the complete 4-stage pipeline:
1. Data Prospecting & Multi-Source Extraction (hunter.hunter_engine.HunterEngine)
   -> Persists raw structured candidates to data/candidates.json
2. 7 Golden Rules Quantitative Audit (hunter.audit_engine.AuditEngine)
   -> Audits 4 KO Gates, 7 Operational Rubrics, Unit Economics -> data/audit_results.json
3. Visual Analytics & Comparison Dashboard (hunter.visualizer.Visualizer)
   -> Generates ranking_productos.png (1080p @ 300 DPI) & ranking_productos.html
4. Winner Dossier & 4 Conversion Hooks Synthesizer (hunter.dossier_generator.DossierGenerator)
   -> Formats Remotion Modalidad 3 blueprints -> dossier_productos_ganadores.md

Strictly adheres to headless constraints:
- Zero PyAutoGUI / zero visible window hijackers / non-blocking execution.
- Windows PowerShell UTF-8 console output safe.
- Deterministic offline fallback enabled via --offline flag.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple, Union

# Windows console encoding safeguard
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Ensure project root is on sys.path
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from hunter.audit_engine import AuditEngine
from hunter.dossier_generator import DossierGenerator
from hunter.hunter_engine import HunterEngine
from hunter.models import AuditResult, RawCandidate
from hunter.dashboard_data import write_dashboard_files
from hunter.provenance import LIVE, MOCK, NO_LIVE_DATA
from hunter.scrapers.live_supplier_sync import VERIFIED_SUPPLIERS, LiveSupplierSync
from hunter.user_products import load_user_products
from hunter.radar import run_radar
from hunter.scrapers.amazon_demand import update_bestsellers

# Lazy/conditional import for visualizer
try:
    from hunter.visualizer import Visualizer
    HAS_VISUALIZER = True
except ImportError:
    HAS_VISUALIZER = False

# Configure logging
logger = logging.getLogger("hunter.cli")


def setup_logging(verbose: bool = False, quiet: bool = False) -> None:
    """Configure console logger formatting and severity level."""
    if quiet:
        level = logging.WARNING
    elif verbose:
        level = logging.DEBUG
    else:
        level = logging.INFO

    logger.setLevel(level)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)


# Errors found in data/user_products.json during the last harvest (shown as red alerts in the panel).
INPUT_ERRORS: List[str] = []
# What each source did during the last harvest (live / cached / failed / off + reason), for data_health.json.
SOURCE_REPORT: Dict[str, Dict[str, Any]] = {}


def run_harvest_stage(
    data_dir: Path,
    offline_mode: bool = False,
    keywords: Optional[List[str]] = None,
    scrape_suppliers: bool = False,
    probe_all_sources: bool = False,
    radar: bool = True,
) -> Tuple[List[RawCandidate], Path]:
    """Execute Stage 1: load operator products and enrich them with live signals.

    Source of truth: data/user_products.json (read-only for the robot). If that file does not exist
    (fresh checkout / tests), the legacy seed candidates in HunterEngine are used instead.
    """
    logger.info("================================================================================")
    logger.info(" [STAGE 1/4] PRODUCTOS DEL OPERADOR + SEÑALES EN VIVO (HunterEngine)")
    logger.info("================================================================================")
    logger.info(" Mode: %s", "Deterministic Offline Mock" if offline_mode else "Live")

    engine = HunterEngine(offline_mode=offline_mode, youtube=True, demand=True)  # never queried offline
    trends_cache_path = data_dir / "trends_cache.json"
    if not offline_mode:
        engine.load_trends_cache(trends_cache_path)
        engine.signals.load(data_dir / "signals_cache.json")
    INPUT_ERRORS.clear()
    SOURCE_REPORT.clear()
    products_path = data_dir / "user_products.json"
    if products_path.exists():
        try:
            candidates, errors = load_user_products(products_path)
        except (ValueError, OSError) as exc:  # unreadable JSON: stop, never fall back to stale data
            raise RuntimeError(f"No se pudo leer {products_path}: {exc}") from exc
        INPUT_ERRORS.extend(errors)
        for err in errors:
            logger.error(" [user_products.json] %s", err)
        logger.info(" [+] %d productos leídos de %s", len(candidates), products_path)
        candidates = engine.harvest_products(candidates, probe_all=probe_all_sources)
    else:
        logger.warning(" %s no existe: usando los candidatos semilla del código.", products_path)
        candidates = engine.harvest(search_keywords=keywords, include_seeds=True)

    if offline_mode:
        for cand in candidates:
            cand.data_status["supplier"] = MOCK
        logger.warning(" [MOCK] Modo offline: TODOS los datos son fixtures. NO publicar estos resultados.")
    elif scrape_suppliers:
        os.environ["SCRAPE_ALIEXPRESS"] = "1"
        logger.info(" [SUPPLIER] Leyendo precio y stock por variante en AliExpress (headless)...")
        syncer = LiveSupplierSync(enabled=True)
        for cand in candidates:
            if cand.candidate_id not in VERIFIED_SUPPLIERS:
                continue
            quote = syncer.fetch_live_quote(cand.candidate_id)
            if syncer.apply_quote(cand, quote):
                cand.data_status["supplier"] = LIVE
                logger.info(" [+] %s: %s $%.2f, stock %s", cand.candidate_id, quote.variant_name,
                            quote.product_price_usd, quote.variant_stock)
            else:
                cand.data_status["supplier"] = NO_LIVE_DATA
                logger.error(" [!] %s: SIN DATOS EN VIVO / variante no sana -> %s", cand.candidate_id, quote.reason)
    else:
        logger.info(" [SUPPLIER] Scraping de AliExpress apagado (por defecto): se usan costo y stock del operador.")

    if radar and not offline_mode:
        logger.info(" [RADAR] Midiendo ideas nuevas (YouTube, Google, Amazon y las demás fuentes activas)...")
        try:
            youtube = SimpleNamespace(measure=lambda kw: engine.measured("youtube", kw))  # shared cache + breaker
            state = run_radar(data_dir, engine.trends_scraper, youtube,
                              google_paused=engine.google_paused, trends_fn=engine._trends, rising_fn=engine.rising,
                              demand_fn=engine.measured, demand_sources=engine.demand_sources())
            logger.info(" [RADAR] %d ideas con medición guardada en data/radar.json", len(state["ideas"]))
        except Exception as exc:  # the radar must never break the main evaluation
            logger.error(" [RADAR] falló sin afectar la evaluación: %s", exc)

        try:
            best = update_bestsellers(data_dir, engine.amazon_scraper)
            for outcome, n in (("live", best["ok"]), ("failed", 1 if best["error"] else 0)):
                for _ in range(n):
                    engine.signals.note("amazon", outcome, best["error"])
            logger.info(" [RADAR] Best Sellers de Amazon: %d departamentos actualizados", best["ok"])
        except Exception as exc:
            logger.error(" [RADAR] Best Sellers falló sin afectar la evaluación: %s", exc)

    if not offline_mode:
        engine.save_trends_cache(trends_cache_path)
        engine.signals.save(data_dir / "signals_cache.json")
        SOURCE_REPORT.update(engine.signals.report)

    candidates_path = data_dir / "candidates.json"
    engine.save_candidates(candidates, output_path=candidates_path)
    logger.info(" [+] Extracted %d product candidates -> %s", len(candidates), candidates_path)
    return candidates, candidates_path


def run_audit_stage(
    candidates: List[RawCandidate],
    data_dir: Path,
    export_json_path: Optional[Union[str, Path]] = None,
) -> Tuple[List[AuditResult], Path]:
    """Execute Stage 2: 7 Golden Rules Audit & Unit Economics calculation."""
    logger.info("================================================================================")
    logger.info(" [STAGE 2/4] 7 GOLDEN RULES AUDIT & SCORING (AuditEngine)")
    logger.info("================================================================================")

    auditor = AuditEngine(data_dir=data_dir)
    results = auditor.audit_candidates(candidates)

    audit_path = Path(export_json_path) if export_json_path else data_dir / "audit_results.json"
    audit_path.parent.mkdir(parents=True, exist_ok=True)

    serialized = [r.to_dict() for r in results]
    with open(audit_path, "w", encoding="utf-8") as f:
        json.dump(serialized, f, indent=2, ensure_ascii=False)

    winners = [r for r in results if r.tier == "WINNER"]
    contenders = [r for r in results if r.tier == "CONTENDER"]
    disqualified = [r for r in results if r.tier == "DISQUALIFIED"]

    logger.info(
        " [+] Audited %d candidates: 🏆 %d Winners, ⚠️ %d Contenders, ❌ %d Disqualified -> %s",
        len(results), len(winners), len(contenders), len(disqualified), audit_path
    )
    return results, audit_path


def run_visualize_stage(
    results: List[AuditResult],
    output_png: str = "ranking_productos.png",
    output_html: str = "ranking_productos.html",
) -> Dict[str, str]:
    """Execute Stage 3: High-Res PNG and Interactive HTML Ranking Dashboard."""
    logger.info("================================================================================")
    logger.info(" [STAGE 3/4] VISUAL ANALYTICS & DASHBOARD (Visualizer)")
    logger.info("================================================================================")

    if not HAS_VISUALIZER:
        logger.warning("Visualizer module (hunter.visualizer) not available. Skipping visual generation.")
        return {"png": "", "html": ""}

    vis = Visualizer()
    paths = vis.visualize_all(results, output_png=output_png, output_html=output_html)
    logger.info(" [+] Generated Comparison Chart (1080p @ 300 DPI): %s", paths.get("png"))
    logger.info(" [+] Generated Interactive Dashboard (HTML5): %s", paths.get("html"))
    return paths


def run_dossier_stage(
    results: List[AuditResult],
    data_dir: Path,
    output_path: str = "dossier_productos_ganadores.md",
) -> Path:
    """Execute Stage 4: Winner Dossier & 4 Remotion Modalidad 3 Conversion Hooks."""
    logger.info("================================================================================")
    logger.info(" [STAGE 4/4] WINNER DOSSIER & 4 CONVERSION HOOKS (DossierGenerator)")
    logger.info("================================================================================")

    generator = DossierGenerator(data_dir=data_dir)
    dossier_file = Path(output_path)
    generator.generate_dossier(results, output_path=dossier_file)

    winners = [r for r in results if r.tier == "WINNER" or r.passed_audit]
    logger.info(
        " [+] Compiled Winner Dossier containing %d validated products & Remotion specs -> %s",
        len(winners), dossier_file
    )
    return dossier_file


def parse_arguments(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments supporting full pipeline and individual stages."""
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Dropshipping Winner Intelligence & Prospecting System — Master CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --offline                     # Run full end-to-end pipeline in deterministic offline mode
  python main.py --harvest-only                # Extract raw candidates to data/candidates.json
  python main.py --audit-only                  # Audit existing candidates to data/audit_results.json
  python main.py --visualize-only              # Render ranking_productos.png & ranking_productos.html
  python main.py --dossier-only                # Compile dossier_productos_ganadores.md
  python main.py --export-json custom.json     # Export audit results to custom JSON path
  python main.py --generate-dossier out.md     # Compile dossier to custom Markdown path
        """,
    )

    # Core Execution Modes
    parser.add_argument(
        "--offline",
        action="store_true",
        default=False,
        help="DEV/TEST ONLY: MOCK fixtures, zero network calls. Results are stamped MOCK; never publish them.",
    )

    # Single-stage execution switches
    parser.add_argument(
        "--harvest-only",
        action="store_true",
        default=False,
        help="Run only Stage 1: Prospecting / data harvesting",
    )
    parser.add_argument(
        "--audit-only",
        action="store_true",
        default=False,
        help="Run only Stage 2: 7 Golden Rules quantitative audit",
    )
    parser.add_argument(
        "--visualize-only",
        action="store_true",
        default=False,
        help="Run only Stage 3: Visual analytics (ranking_productos.png & .html)",
    )
    parser.add_argument(
        "--dossier-only",
        action="store_true",
        default=False,
        help="Run only Stage 4: Winner dossier and 4 conversion hooks",
    )

    # Artifact output overrides
    parser.add_argument(
        "--export-json",
        nargs="?",
        const="data/audit_results.json",
        default=None,
        metavar="PATH",
        help="Export structured audit results to JSON (default: data/audit_results.json)",
    )
    parser.add_argument(
        "--scrape-suppliers",
        action="store_true",
        default=False,
        help="Opt-in: leer precio/stock por variante en AliExpress con Chrome headless (apagado por defecto).",
    )
    parser.add_argument(
        "--probe-all-sources",
        action="store_true",
        default=False,
        help="Opt-in: consultar también TikTok/Meta/Freight (endpoints retirados; por defecto 'No disponible').",
    )
    parser.add_argument(
        "--no-radar",
        action="store_true",
        default=False,
        help="No medir las ideas del Radar en esta corrida (solo los productos en evaluación).",
    )
    parser.add_argument(
        "--require-live",
        action="store_true",
        default=False,
        help="Exit with code 3 if any source has no live data (or MOCK mode). Use in CI to avoid publishing stale results.",
    )
    parser.add_argument(
        "--generate-dossier",
        nargs="?",
        const="dossier_productos_ganadores.md",
        default="dossier_productos_ganadores.md",
        metavar="PATH",
        help="Destination path for winner dossier Markdown (default: dossier_productos_ganadores.md)",
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        default="data",
        help="Base directory for persistence data files (default: 'data')",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=str,
        default=None,
        help="Generic target output file override",
    )
    parser.add_argument(
        "--keywords",
        type=str,
        nargs="*",
        default=None,
        help="Optional search query keywords for prospecting",
    )

    # Logging controls
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        default=False,
        help="Enable detailed debug logging output",
    )
    parser.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        default=False,
        help="Suppress informational console logs",
    )

    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    """Master CLI execution function."""
    args = parse_arguments(argv)
    setup_logging(verbose=args.verbose, quiet=args.quiet)

    data_dir = (PROJECT_ROOT / args.data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    dossier_output = args.output if (args.dossier_only and args.output) else args.generate_dossier

    logger.info("================================================================================")
    logger.info(" 🚀 DROPSHIPPING HUNTER — WINNER INTELLIGENCE & PROSPECTING SYSTEM")
    logger.info("================================================================================")
    logger.info(" Project Root: %s", PROJECT_ROOT)
    logger.info(" Data Dir    : %s", data_dir)
    logger.info(" Mode        : %s", "Deterministic Offline" if args.offline else "Programmatic Live")
    logger.info(" Headless    : True (Zero GUI / Windows PowerShell Clean)")
    logger.info("--------------------------------------------------------------------------------")

    try:
        # Check single-stage triggers
        if args.harvest_only:
            run_harvest_stage(data_dir=data_dir, offline_mode=args.offline, keywords=args.keywords,
                              scrape_suppliers=args.scrape_suppliers, probe_all_sources=args.probe_all_sources)
            print("\n[SUCCESS] Stage 1 (Harvest) completed successfully.")
            return 0

        if args.audit_only:
            candidates_path = data_dir / "candidates.json"
            if not candidates_path.exists():
                logger.info("candidates.json not found; running harvest first...")
                candidates, _ = run_harvest_stage(data_dir=data_dir, offline_mode=args.offline, keywords=args.keywords,
                              scrape_suppliers=args.scrape_suppliers, probe_all_sources=args.probe_all_sources)
            else:
                with open(candidates_path, "r", encoding="utf-8") as f:
                    raw_data = json.load(f)
                candidates = [RawCandidate.from_dict(item) for item in raw_data]
            run_audit_stage(candidates, data_dir=data_dir, export_json_path=args.export_json)
            print("\n[SUCCESS] Stage 2 (Audit) completed successfully.")
            return 0

        if args.visualize_only:
            audit_path = data_dir / "audit_results.json"
            if not audit_path.exists():
                logger.error("Audit results not found at: %s. Run audit stage first.", audit_path)
                return 1
            with open(audit_path, "r", encoding="utf-8") as f:
                raw_audit = json.load(f)
            audit_results = [AuditResult.from_dict(item) for item in raw_audit]
            vis_dir = PROJECT_ROOT if data_dir == (PROJECT_ROOT / "data").resolve() else data_dir
            run_visualize_stage(
                audit_results,
                output_png=str(vis_dir / "ranking_productos.png"),
                output_html=str(vis_dir / "ranking_productos.html"),
            )
            print("\n[SUCCESS] Stage 3 (Visualize) completed successfully.")
            return 0

        if args.dossier_only:
            audit_path = data_dir / "audit_results.json"
            if not audit_path.exists():
                logger.error("Audit results not found at: %s. Run audit stage first.", audit_path)
                return 1
            with open(audit_path, "r", encoding="utf-8") as f:
                raw_audit = json.load(f)
            audit_results = [AuditResult.from_dict(item) for item in raw_audit]
            run_dossier_stage(audit_results, data_dir=data_dir, output_path=dossier_output)
            print(f"\n[SUCCESS] Stage 4 (Dossier) completed successfully -> {dossier_output}")
            return 0

        # Full End-to-End Pipeline Execution
        # 1. Harvest
        candidates, _ = run_harvest_stage(
            data_dir=data_dir,
            offline_mode=args.offline,
            keywords=args.keywords,
            scrape_suppliers=args.scrape_suppliers,
            probe_all_sources=args.probe_all_sources,
            radar=not args.no_radar,
        )

        # 2. Audit
        audit_results, _ = run_audit_stage(
            candidates=candidates,
            data_dir=data_dir,
            export_json_path=args.export_json,
        )

        # 3a. Data health + dashboard payload for index.html
        files = write_dashboard_files(audit_results, data_dir, offline=args.offline, input_errors=INPUT_ERRORS,
                                      source_report=SOURCE_REPORT)
        health = json.loads(files["health"].read_text(encoding="utf-8"))
        for alert in health["alerts_red"]:
            logger.error(" 🔴 %s", alert)
        for alert in health["alerts_yellow"]:
            logger.warning(" 🟡 %s", alert)
        ls = health["live_sources"]
        logger.info(" [FUENTES] %d de %d respondiendo (%d en vivo ahora, %d con medición reciente)",
                    ls["responding"], ls["total"], ls["live_now"], ls["cached"])

        # 3. Visualize
        vis_dir = PROJECT_ROOT if data_dir == (PROJECT_ROOT / "data").resolve() else data_dir
        run_visualize_stage(
            results=audit_results,
            output_png=str(vis_dir / "ranking_productos.png"),
            output_html=str(vis_dir / "ranking_productos.html"),
        )

        # 4. Dossier & Hooks
        dossier_path = run_dossier_stage(
            results=audit_results,
            data_dir=data_dir,
            output_path=dossier_output,
        )

        # 5. Social Multi-Account Centinela (9 products / 27 organic channels)
        try:
            from hunter.social_centinela import run_social_centinela
            cent_snap = run_social_centinela(data_dir=str(data_dir), probe_live=not args.offline)
            logger.info(
                " [STAGE 5] Social Centinela synced %d active businesses (%d active channels) -> %s",
                cent_snap.get("active_businesses", 9),
                cent_snap.get("active_channels", 27),
                data_dir / "cuentas_metricas.json",
            )
        except Exception as cent_exc:
            logger.warning(" [STAGE 5] Social Centinela warning (non-fatal): %s", cent_exc)

        logger.info("================================================================================")
        logger.info(" ✨ FULL PIPELINE EXECUTED SUCCESSFULLY")
        logger.info("================================================================================")
        logger.info(" 1. Candidates Dataset : %s", data_dir / "candidates.json")
        logger.info(" 2. Audit Report       : %s", data_dir / "audit_results.json")
        logger.info(" 3. Comparison Chart   : ranking_productos.png")
        logger.info(" 4. HTML Dashboard     : ranking_productos.html")
        logger.info(" 5. Winner Dossier     : %s", dossier_path)
        logger.info(" 6. Social Centinela   : %s", data_dir / "cuentas_metricas.json")
        logger.info("================================================================================")
        print(f"\n[SUCCESS] End-to-End Execution Complete. Winner dossier ready at: {dossier_path}")
        if args.require_live and (health["has_failures"] or health["is_mock"]):
            print("\n[FAIL] --require-live: hay fuentes sin datos en vivo o modo MOCK.")
            return 3
        return 0

    except Exception as exc:
        logger.exception("Fatal unhandled error in pipeline: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
