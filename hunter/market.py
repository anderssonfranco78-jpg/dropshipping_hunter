"""Market score (is anyone interested *now*?) and the final, plain-language verdict per product.

The 7 Golden Rules score the PRODUCT (economics, WOW, pain, logistics). They say nothing about whether
people in the US want it right now. This module adds the MARKET side from real measurements only:

- Video interest (YouTube Shorts, the operator's own channel type): median views of the 10 most viewed
  Shorts for the product. Log scale: 1K -> 30, 10K -> 55, 100K -> 80, 1M+ -> 100.
- Crowding: Shorts above 1M views. Many mega-videos = big players already own the topic.
- Google Trends (weekly, 12 months): last 4 weeks vs the 12 before. Ignored when Google's volume is too
  low to measure (niche gadgets are found in short video, not on Google).
- Purchase demand (Amazon US): units bought per month, summed over the 10 best selling listings that really
  match the product. Log scale: 1K -> 40, 10K -> 65, 100K -> 90. It weighs 20% and only ADJUSTS a score that
  already exists from video/Google: on its own it never produces one.
Google Shopping, Reddit and Meta only add sentences: they do not separate good from bad products (Shopping),
or are partial / optional (Reddit, Meta).

Verdict (what to do with the product), shown in the panel:
    LANZAR      product passes the 7 rules (WINNER) and the market score is >= 65
    PROBAR      WINNER with a medium market (45-64), or CONTENDER with a strong market (>= 65)
    VIGILAR     everything else that is not disqualified (weak/unknown market, or conditional product)
    DESCARTAR   disqualified by the rules / KO gates
For products the operator already sells (``in_store``):
    PAUSAR      DESCARTAR now, or VIGILAR in each of the last RETIRE_AFTER_RUNS measured runs
                -> "No hacerle publicidad / Pausar promoción". NEVER delete the product from Shopify
                   (it keeps its reviews, URL and SEO; promotion resumes if the market comes back).
    MANTENER    otherwise
No measurement -> no market score (None) -> never LANZAR on a guess.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

LAUNCH_AT = 65
TRY_AT = 45
RETIRE_AFTER_RUNS = 3

VERDICTS = ("LANZAR", "PROBAR", "VIGILAR", "DESCARTAR", "MANTENER", "PAUSAR")
# Legacy code stored in old data/history snapshots; treat it exactly like PAUSAR.
LEGACY_VERDICT_ALIASES = {"RETIRAR": "PAUSAR"}


def _fmt_views(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"{n / 1_000:.0f}K"
    return str(n)


def video_score(youtube: Optional[Dict[str, Any]]) -> Optional[int]:
    if not youtube or youtube.get("comparable") is False or youtube.get("median_views_top10") is None:
        return None
    v = max(1, int(youtube["median_views_top10"]))
    return int(max(0, min(100, round(25 * math.log10(v) - 45))))


def crowding(youtube: Optional[Dict[str, Any]]) -> Optional[str]:
    if not youtube or youtube.get("comparable") is False or youtube.get("over_1m") is None:
        return None
    n = youtube["over_1m"]
    return "alta" if n >= 4 else "media" if n >= 2 else "baja"


def trend_score(trends: Optional[Dict[str, Any]]) -> Optional[int]:
    """None when Google has no usable volume for the keyword (not a failure: it is just not searched)."""
    if not trends or trends.get("low_volume") or trends.get("momentum_pct") is None:
        return None
    m = trends["momentum_pct"]
    if m >= 25:
        return 100
    if m >= 10:
        return 85
    if m >= -10:
        return 65
    if m >= -25:
        return 40
    return 20


BUY_WEIGHT = 0.2


def buy_score(amazon: Optional[Dict[str, Any]]) -> Optional[int]:
    """None when Amazon shows too few matching listings or no sales badge (absence is not proof of zero)."""
    if not amazon or amazon.get("low_sample") or not amazon.get("units_month_top10"):
        return None
    return int(max(0, min(100, round(25 * math.log10(amazon["units_month_top10"]) - 35))))


def _demand_reasons(demand: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    amazon, shopping, reddit, meta = (demand.get(k) for k in ("amazon", "shopping", "reddit", "meta"))
    if amazon:
        if amazon.get("low_sample"):
            out.append(f"Amazon: solo {amazon['matched']} productos iguales a la vista, muy pocos para medir ventas")
        elif not amazon.get("units_month_top10"):
            out.append(f"Amazon: {amazon['matched']} productos iguales, pero ninguno muestra cuántos vende")
        else:
            price = f" · precio típico ${amazon['median_price']:.2f}" if amazon.get("median_price") else ""
            when = f" · medido el {amazon['_measured_at']}" if amazon.get("_cached") else ""
            out.append(f"Amazon (EE. UU.): los 10 que más venden suman al menos "
                       f"{_fmt_views(amazon['units_month_top10'])} compras al mes{price}{when}")
    if shopping and not shopping.get("suggestions"):
        out.append("Google Shopping: nadie busca esa frase para comprar; prueba otra palabra clave")
    if reddit and reddit.get("posts_year"):
        out.append(f"Reddit: {reddit['posts_year']} publicaciones en un año, {_fmt_views(reddit['upvotes'])} votos")
    if meta:
        out.append(f"Meta: al menos {meta['active_ad_count']} anuncios activos (solo los que también salen en Europa)")
    return out


def market_score(youtube: Optional[Dict[str, Any]], trends: Optional[Dict[str, Any]],
                 demand: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Combine the live signals. Every reason is a sentence the operator can read as-is.

    ``demand`` = {"amazon", "shopping", "reddit", "meta"}: only real measurements, missing ones omitted/None.
    """
    bs = buy_score((demand or {}).get("amazon"))
    vs, ts, crowd = video_score(youtube), trend_score(trends), crowding(youtube)
    reasons: List[str] = []
    if vs is not None:
        reasons.append(
            f"Shorts: los 10 más vistos tienen una mediana de {_fmt_views(youtube['median_views_top10'])} vistas "
            f"(el mayor, {_fmt_views(youtube['max_views'])})"
        )
        reasons.append({
            "alta": f"Competencia alta: {youtube['over_1m']} Shorts pasan el millón de vistas",
            "media": f"Competencia media: {youtube['over_1m']} Shorts pasan el millón de vistas",
            "baja": "Competencia baja: casi nadie pasa el millón de vistas todavía",
        }[crowd])
        if youtube.get("recent_90d") is not None:
            reasons.append(f"Últimos 90 días: {youtube['recent_90d']} Shorts nuevos, "
                           f"{youtube['recent_over_10k']} ya pasan las 10K vistas")
    elif youtube and youtube.get("comparable") is False:
        reasons.append("Shorts: hoy solo respondió el buscador de emergencia; sus cifras no son comparables y no puntúan")
    else:
        reasons.append("Shorts: sin datos en vivo en esta corrida")
    if ts is not None:
        m = trends["momentum_pct"]
        when = ("" if not trends.get("measured_at") else
                f" (medido el {trends['measured_at']})" if trends.get("cache") == "reciente" else
                f" (medición real del {trends['measured_at']}: hoy Google no respondió)")
        reasons.append(f"Google (EE. UU.): {'sube' if m > 10 else 'baja' if m < -10 else 'estable'} "
                       f"{m:+.0f}% en las últimas 4 semanas vs las 12 anteriores{when}")
    elif trends and trends.get("low_volume"):
        reasons.append("Google: casi no se busca por nombre (normal en gadgets que se descubren en video)")
    else:
        reasons.append("Google: sin datos en vivo en esta corrida")

    reasons += _demand_reasons(demand or {})
    if vs is None and ts is None:
        score = None
    else:
        penalty = {"alta": 15, "media": 5}.get(crowd or "", 0)
        base = vs if ts is None else ts if vs is None else 0.6 * vs + 0.4 * ts
        if bs is not None:
            base = (1 - BUY_WEIGHT) * base + BUY_WEIGHT * bs
        score = int(max(0, min(100, round(base - penalty))))
    return {
        "score": score,
        "video_score": vs,
        "trend_score": ts,
        "buy_score": bs,
        "crowding": crowd,
        "partial": score is not None and (vs is None or ts is None),
        "reasons": reasons,
    }


def verdict(tier: str, score: Optional[int], in_store: bool = False,
            recent_verdicts: Optional[List[str]] = None) -> Dict[str, str]:
    """Final call. ``recent_verdicts`` = previous runs' base verdicts, newest first (for PAUSAR)."""
    if tier == "DISQUALIFIED":
        base, why = "DESCARTAR", "No pasa las reglas del producto (margen, logística, fragilidad o WOW)"
    elif score is None:
        base, why = "VIGILAR", "Sin datos de mercado en esta corrida: no se recomienda lanzar a ciegas"
    elif tier == "WINNER" and score >= LAUNCH_AT:
        base, why = "LANZAR", "Producto ganador y la gente ya mira y busca este tipo de producto"
    elif (tier == "WINNER" and score >= TRY_AT) or (tier == "CONTENDER" and score >= LAUNCH_AT):
        base, why = "PROBAR", "Buen candidato: lánzalo con pocos videos y mide la respuesta"
    else:
        base, why = "VIGILAR", "El mercado todavía no responde lo suficiente"

    if not in_store:
        return {"code": base, "base": base, "why": why}
    # A run without market data says nothing about the product: it never counts towards pausing it.
    unmeasured = score is None and base != "DESCARTAR"
    history = ([] if unmeasured else [base]) + list(recent_verdicts or [])
    if base == "DESCARTAR" or (len(history) >= RETIRE_AFTER_RUNS
                               and all(v in ("VIGILAR", "DESCARTAR") for v in history[:RETIRE_AFTER_RUNS])):
        return {"code": "PAUSAR", "base": base,
                "why": "No hacerle publicidad / Pausar promoción: sus números ya no son buenos. "
                       "Déjalo publicado en Shopify (no lo borres); si vuelve a subir, el Hunter te avisa"}
    if unmeasured:
        return {"code": "MANTENER", "base": base,
                "why": "Está en tu tienda: hoy no hubo datos de mercado y no se juzga sin medir"}
    if base == "VIGILAR":
        left = RETIRE_AFTER_RUNS - next((i for i, v in enumerate(history) if v not in ("VIGILAR", "DESCARTAR")), len(history))
        return {"code": "MANTENER", "base": base,
                "why": f"Está en tu tienda pero se enfrió: si sigue así {left} corrida(s) más, toca pausar su promoción"}
    return {"code": "MANTENER", "base": base, "why": "Está en tu tienda y sigue rindiendo: " + why[0].lower() + why[1:]}
