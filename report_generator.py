"""Publication-ready A4 HTML (PDF-printable) & Markdown Geodetic Technical Report Generator.

Pure Python + inline CSS (@media print) + crisp inline vector SVG figures (zero WeasyPrint /
headless Chrome dependencies — 100% reliable on Streamlit Cloud 1 GB RAM).

Public API:
- ``build_geodetic_elaborat_html(context: dict, lang: str = "sl") -> bytes``
- ``build_geodetic_elaborat_md(context: dict, lang: str = "sl") -> bytes``
- ``build_gnss_pdf_elaborat(context: dict, selected_sections: list[str] | None = None, lang: str = "sl") -> bytes``
- ``detect_available_pdf_sections(context: dict) -> list[dict]``
- ``build_network_elaborat_html(network_res: dict, lang: str = "sl") -> bytes``
- ``build_network_elaborat_md(network_res: dict, lang: str = "sl") -> bytes``
"""

from __future__ import annotations

from pdf_elaborat import build_gnss_pdf_elaborat, detect_available_pdf_sections  # noqa: F401

import html
import math
from datetime import datetime, timezone
from typing import Any, Sequence

import numpy as np

_PRINT_CSS = """
<style>
  @page { size: A4; margin: 15mm 14mm 15mm 14mm; }
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    color: #0F172A;
    background: #FFFFFF;
    margin: 0;
    padding: 18px 24px;
    font-size: 10.5pt;
    line-height: 1.48;
  }
  .page-wrap { max-width: 820px; margin: 0 auto; }
  .header-banner {
    border-bottom: 3px solid #0F766E;
    padding-bottom: 12px;
    margin-bottom: 16px;
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 16px;
  }
  .header-title { margin: 0; font-size: 18pt; color: #0F172A; letter-spacing: -0.02em; }
  .header-sub { margin: 4px 0 0 0; font-size: 10pt; color: #475569; }
  .header-meta { text-align: right; font-size: 9pt; color: #475569; line-height: 1.5; }
  .meta-box {
    background: #F8FAFC;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 10px 14px;
    margin-bottom: 16px;
    font-size: 9.8pt;
  }
  .meta-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 18px; }
  h2 {
    font-size: 13pt;
    color: #0F766E;
    border-bottom: 1px solid #E2E8F0;
    padding-bottom: 4px;
    margin: 20px 0 10px 0;
    page-break-after: avoid;
  }
  h3 { font-size: 11pt; color: #1E293B; margin: 14px 0 6px 0; page-break-after: avoid; }
  .kpi-row {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin: 10px 0 14px 0;
  }
  .kpi-card {
    background: #F8FAFC;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding: 8px 10px;
  }
  .kpi-label { font-size: 8.2pt; color: #64748B; text-transform: uppercase; letter-spacing: 0.03em; }
  .kpi-val { font-size: 13pt; font-weight: 700; color: #0F172A; margin-top: 2px; }
  .kpi-sub { font-size: 8.4pt; color: #475569; margin-top: 2px; }
  table {
    width: 100%;
    border-collapse: collapse;
    margin: 8px 0 14px 0;
    font-size: 9pt;
    page-break-inside: auto;
  }
  thead { display: table-header-group; }
  tr { page-break-inside: avoid; }
  th, td {
    border: 1px solid #CBD5E1;
    padding: 5px 8px;
    text-align: left;
  }
  th { background: #F1F5F9; font-weight: 600; color: #1E293B; }
  tbody tr:nth-child(even) { background: #FAFCFF; }
  .fig-row {
    display: flex;
    flex-wrap: wrap;
    gap: 14px;
    justify-content: space-between;
    align-items: flex-start;
    margin: 12px 0;
    page-break-inside: avoid;
  }
  .fig-card {
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    padding: 8px;
    background: #FFFFFF;
    text-align: center;
    flex: 1 1 320px;
  }
  .fig-cap { font-size: 8.5pt; color: #475569; margin-top: 4px; }
  .callout {
    background: #F0FDF4;
    border-left: 4px solid #16A34A;
    padding: 10px 14px;
    border-radius: 0 8px 8px 0;
    margin: 12px 0;
    font-size: 9.8pt;
  }
  .footer-note {
    margin-top: 24px;
    padding-top: 8px;
    border-top: 1px solid #E2E8F0;
    font-size: 8.2pt;
    color: #64748B;
    display: flex;
    justify-content: space-between;
  }
  @media print {
    body { padding: 0; }
    .no-print { display: none !important; }
    .section-break { page-break-before: auto; }
  }
</style>
"""


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else "—"))


def _fmt_num(val: Any, fmt: str = "{:.2f}", fallback: str = "—") -> str:
    try:
        f = float(val)
        return fmt.format(f) if math.isfinite(f) else fallback
    except Exception:
        return fallback


def _build_polar_skyplot_svg(
    horizon_deg: Sequence[float] | None,
    records: Sequence[dict[str, Any]] | None = None,
    *,
    size: int = 310,
    lang: str = "sl",
) -> str:
    """Render a crisp standalone vector SVG polar Skyplot (horizon mask + optional TP/FN/FP/TN points)."""
    cx = cy = size / 2.0
    r_max = size * 0.40
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
    ]
    # Elevation rings (0°, 30°, 60°)
    for el_r, lbl in ((0.0, "0°"), (30.0, "30°"), (60.0, "60°")):
        rad = r_max * (90.0 - el_r) / 90.0
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rad:.1f}" fill="none" stroke="#CBD5E1" stroke-width="1"/>')
        parts.append(f'<text x="{cx + 3:.1f}" y="{cy - rad + 10:.1f}" font-size="8" fill="#64748B">{lbl}</text>')

    # Cardinal crosshairs
    for az_d, c_lbl in ((0, "N"), (90, "E"), (180, "S"), (270, "W")):
        ang = math.radians(az_d)
        x2 = cx + r_max * math.sin(ang)
        y2 = cy - r_max * math.cos(ang)
        parts.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#E2E8F0" stroke-width="1"/>')
        lx = cx + (r_max + 12) * math.sin(ang)
        ly = cy - (r_max + 12) * math.cos(ang) + 3
        parts.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" font-size="10" font-weight="700" fill="#1E293B">{c_lbl}</text>'
        )

    # Horizon mask shaded ring (outer circle minus inner sky polygon using evenodd fill-rule)
    if horizon_deg is not None and len(horizon_deg) >= 8:
        hor = np.asarray(horizon_deg, dtype=np.float64)
        n_h = hor.size
        outer_pts: list[str] = []
        inner_pts: list[str] = []
        for i in range(n_h):
            az_r = 2.0 * math.pi * i / float(n_h)
            el_v = float(np.clip(hor[i], 0.0, 89.5))
            r_in = r_max * (90.0 - el_v) / 90.0
            outer_pts.append(f"{cx + r_max * math.sin(az_r):.1f},{cy - r_max * math.cos(az_r):.1f}")
            inner_pts.append(f"{cx + r_in * math.sin(az_r):.1f},{cy - r_in * math.cos(az_r):.1f}")
        d_outer = "M " + " L ".join(outer_pts) + " Z"
        d_inner = "M " + " L ".join(inner_pts) + " Z"
        parts.append(
            f'<path d="{d_outer} {d_inner}" fill="rgba(220,38,38,0.16)" fill-rule="evenodd" stroke="none"/>'
        )
        parts.append(
            f'<polygon points="{" ".join(inner_pts)}" fill="none" stroke="#DC2626" stroke-width="1.5"/>'
        )

    # Optional RINEX validation satellite points (subsampled cleanly to <= 900 dots for tiny SVG)
    if records:
        color_map = {"TP": "#16A34A", "FN": "#2563EB", "FP": "#EA580C", "TN": "#94A3B8"}
        step = max(1, len(records) // 900)
        for rec in records[::step]:
            st_c = str(rec.get("state") or "TP")
            el_v = float(rec.get("el_deg", 0.0))
            az_v = float(rec.get("az_deg", 0.0))
            if el_v < 0.0:
                continue
            rad = r_max * max(0.0, 90.0 - el_v) / 90.0
            px = cx + rad * math.sin(math.radians(az_v))
            py = cy - rad * math.cos(math.radians(az_v))
            col = color_map.get(st_c, "#16A34A")
            parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="2.2" fill="{col}" opacity="0.82"/>')

    parts.append("</svg>")
    return "".join(parts)


def _build_rinex_timeseries_svg(timeline_df: Any, *, width: int = 410, height: int = 230, lang: str = "sl") -> str:
    """Render a compact inline vector SVG comparing Predicted vs. Actual RINEX Satellite Count & PDOP."""
    if timeline_df is None or getattr(timeline_df, "empty", True):
        return ""
    n = len(timeline_df)
    if n < 2:
        return ""
    pred_c = np.asarray(timeline_df["pred_count"], dtype=np.float64)
    rnx_c = np.asarray(timeline_df["rinex_count"], dtype=np.float64)
    pred_p = np.asarray(timeline_df["pred_pdop"], dtype=np.float64)
    rnx_p = np.asarray(timeline_df["rinex_pdop"], dtype=np.float64)

    pad_l, pad_r, pad_t = 38.0, 14.0, 18.0
    pw = width - pad_l - pad_r
    h1_top, h1_bot = pad_t, height * 0.48
    h2_top, h2_bot = height * 0.58, height - 20.0

    def _polyline(vals: np.ndarray, y_top: float, y_bot: float, vmin: float, vmax: float, color: str, dash: str = "") -> str:
        pts: list[str] = []
        span = max(1e-6, vmax - vmin)
        for i, v in enumerate(vals):
            if not math.isfinite(float(v)):
                continue
            x = pad_l + (i / float(max(1, n - 1))) * pw
            y = y_bot - ((float(v) - vmin) / span) * (y_bot - y_top)
            y = max(y_top, min(y_bot, y))
            pts.append(f"{x:.1f},{y:.1f}")
        if len(pts) < 2:
            return ""
        d_attr = f' stroke-dasharray="{dash}"' if dash else ""
        return f'<polyline points="{" ".join(pts)}" fill="none" stroke="{color}" stroke-width="1.8"{d_attr}/>'

    c_max = max(5.0, float(np.nanmax([np.nanmax(pred_c), np.nanmax(rnx_c)])) + 2.0)
    p_fin = np.concatenate([pred_p[np.isfinite(pred_p)], rnx_p[np.isfinite(rnx_p)]])
    p_max = min(10.0, max(3.0, float(np.nanmax(p_fin)) + 0.5)) if p_fin.size else 5.0

    t1 = "Št. satelitov (Modra = Napoved, Zelena = RINEX)" if lang == "sl" else "Satellite Count (Blue = Pred, Green = RINEX)"
    t2 = "PDOP (Oranžna = Napoved, Rdeča = RINEX)" if lang == "sl" else "PDOP (Orange = Pred, Red = RINEX)"

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{pad_l:.0f}" y="12" font-size="8.5" font-weight="600" fill="#1E293B">{_esc(t1)}</text>',
        f'<rect x="{pad_l:.1f}" y="{h1_top:.1f}" width="{pw:.1f}" height="{h1_bot - h1_top:.1f}" fill="#FAFCFF" stroke="#CBD5E1" stroke-width="0.8"/>',
        f'<text x="{pad_l - 4:.1f}" y="{h1_top + 8:.1f}" text-anchor="end" font-size="7.5" fill="#64748B">{c_max:.0f}</text>',
        f'<text x="{pad_l - 4:.1f}" y="{h1_bot:.1f}" text-anchor="end" font-size="7.5" fill="#64748B">0</text>',
        _polyline(pred_c, h1_top, h1_bot, 0.0, c_max, "#2563EB"),
        _polyline(rnx_c, h1_top, h1_bot, 0.0, c_max, "#16A34A", dash="4,2"),
        f'<text x="{pad_l:.0f}" y="{h2_top - 5:.1f}" font-size="8.5" font-weight="600" fill="#1E293B">{_esc(t2)}</text>',
        f'<rect x="{pad_l:.1f}" y="{h2_top:.1f}" width="{pw:.1f}" height="{h2_bot - h2_top:.1f}" fill="#FAFCFF" stroke="#CBD5E1" stroke-width="0.8"/>',
        f'<text x="{pad_l - 4:.1f}" y="{h2_top + 8:.1f}" text-anchor="end" font-size="7.5" fill="#64748B">{p_max:.1f}</text>',
        f'<text x="{pad_l - 4:.1f}" y="{h2_bot:.1f}" text-anchor="end" font-size="7.5" fill="#64748B">0</text>',
        _polyline(pred_p, h2_top, h2_bot, 0.0, p_max, "#D97706"),
        _polyline(rnx_p, h2_top, h2_bot, 0.0, p_max, "#DC2626", dash="4,2"),
        "</svg>",
    ]
    return "".join(svg)


def _compute_fn_edge_offset_deg(records: Sequence[dict[str, Any]] | None) -> float | None:
    """Compute mean angular distance of FN observations below the 3D obstacle horizon edge."""
    if not records:
        return None
    diffs = [
        max(0.0, float(r.get("horizon_deg", 0.0)) - float(r.get("el_deg", 0.0)))
        for r in records
        if r.get("state") == "FN"
    ]
    return round(float(np.mean(diffs)), 2) if diffs else None


def build_geodetic_elaborat_html(context: dict[str, Any], *, lang: str = "sl") -> bytes:
    """Build a standalone A4-printable HTML Geodetic Technical Report (GNSS Plan + Photo + RINEX)."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    gnss_res = context.get("gnss_res") if isinstance(context.get("gnss_res"), dict) else None
    rinex_val = context.get("rinex_val") if isinstance(context.get("rinex_val"), dict) else None
    rmeta = (rinex_val.get("rinex_meta") or {}) if rinex_val else {}

    lat = rmeta.get("lat") if rmeta.get("lat") is not None else (gnss_res.get("lat") if gnss_res else context.get("lat"))
    lon = rmeta.get("lon") if rmeta.get("lon") is not None else (gnss_res.get("lon") if gnss_res else context.get("lon"))
    e_d96 = rmeta.get("e_d96") if rmeta.get("e_d96") is not None else (gnss_res.get("e_3794") if gnss_res else None)
    n_d96 = rmeta.get("n_d96") if rmeta.get("n_d96") is not None else (gnss_res.get("n_3794") if gnss_res else None)
    h_m = (gnss_res.get("summary") or {}).get("station_elev_m") if gnss_res else None
    station_lbl = str(rmeta.get("filename") or context.get("location_name") or (gnss_res.get("station_id") if gnss_res else None) or "GNSS stojišče")

    consts = (
        rmeta.get("constellations")
        or (gnss_res.get("constellations") if gnss_res else None)
        or ["GPS", "GLONASS", "Galileo", "BeiDou"]
    )
    cutoff_val = (
        rinex_val.get("elev_mask_deg")
        if (rinex_val and rinex_val.get("elev_mask_deg") is not None)
        else (gnss_res.get("cutoff_deg") if gnss_res else 10.0)
    )
    model_src = (
        (rinex_val.get("model_label_sl" if lang == "sl" else "model_label_en") if rinex_val else None)
        or ((gnss_res.get("s2_info") or {}).get("landcover_source") if gnss_res else None)
        or "3D model ovir (OSM / Meta 1 m / Copernicus DEM)"
    )
    orbit_src = (
        (rinex_val.get("orbit_source" if lang == "sl" else "orbit_source_en") if rinex_val else None)
        or (gnss_res.get("orbit_source") if gnss_res else "CelesTrak SGP4 TLE")
    )

    title_main = "Geodetski elaborat — Načrtovanje in validacija GNSS izmere" if lang == "sl" else "Geodetic Technical Report — GNSS Mission Planning & Validation"
    parts: list[str] = [
        '<!DOCTYPE html><html lang="sl"><head><meta charset="utf-8">',
        f"<title>{_esc(title_main)}</title>",
        _PRINT_CSS,
        '</head><body><div class="page-wrap">',
        '<div class="header-banner">',
        f'<div><h1 class="header-title">{_esc(title_main)}</h1>'
        f'<p class="header-sub">{"Pripravljeno z geodetsko platformo" if lang == "sl" else "Generated with geodetic platform"} <b>GeoSat Plan</b></p></div>',
        f'<div class="header-meta"><b>{"Datum" if lang == "sl" else "Date"}:</b> {_esc(now_str)}<br>'
        f'<b>{"Oznaka" if lang == "sl" else "Station / File"}:</b> {_esc(station_lbl)}</div>',
        "</div>",
    ]

    # Station Coordinates Meta Box
    d96_str = f"E = {_fmt_num(e_d96, '{:.2f}')} m, N = {_fmt_num(n_d96, '{:.2f}')} m" if (e_d96 is not None and n_d96 is not None) else "—"
    wgs_str = f"φ = {_fmt_num(lat, '{:.6f}')}°, λ = {_fmt_num(lon, '{:.6f}')}°" if (lat is not None and lon is not None) else "—"
    h_str = f"{_fmt_num(h_m, '{:.1f}')} m" if h_m is not None else "—"
    parts.append(
        '<div class="meta-box"><div class="meta-grid">'
        f'<div><b>D96/TM (EPSG:3794):</b> {_esc(d96_str)}</div>'
        f'<div><b>WGS84 (EPSG:4326):</b> {_esc(wgs_str)}</div>'
        f'<div><b>{"Nadmorska višina H" if lang == "sl" else "Elevation H"}:</b> {_esc(h_str)}</div>'
        f'<div><b>{"Konstelacije / Kot odseka" if lang == "sl" else "Constellations / Cutoff"}:</b> {_esc(", ".join(consts))} ({_fmt_num(cutoff_val, "{:.0f}")}°)</div>'
        "</div></div>"
    )

    # Section 1: Methodology & Data Sources
    parts.append(f'<h2>1. {"Metodologija in viri podatkov" if lang == "sl" else "Methodology & Data Sources"}</h2>')
    parts.append(
        "<ul>"
        f'<li><b>{"3D model ovir" if lang == "sl" else "3D Obstacle Model"}:</b> {_esc(model_src)}</li>'
        f'<li><b>{"Vir satelitskih orbit" if lang == "sl" else "Satellite Orbits"}:</b> {_esc(orbit_src)}</li>'
        f'<li><b>{"Vključeni sistemi in kot odseka" if lang == "sl" else "Constellations & Elevation Mask"}:</b> {_esc(", ".join(consts))} · {"Kot odseka" if lang == "sl" else "Cutoff"} {_fmt_num(cutoff_val, "{:.0f}")}°</li>'
        "</ul>"
    )

    # Section 2: Single-Point GNSS Analysis, Obstacle Mask & 24h Geometry
    if gnss_res is not None:
        summ = gnss_res.get("summary") or {}
        strat = summ.get("strategy") or gnss_res.get("strategy") or {}
        svf_v = summ.get("svf_pct", gnss_res.get("svf_pct"))
        score_v = strat.get("site_score", gnss_res.get("score"))
        method_v = strat.get("recommended_method_sl" if lang == "sl" else "recommended_method_en") or "—"
        mp_v = strat.get("multipath_risk_sl" if lang == "sl" else "multipath_risk_en") or "—"

        parts.append(f'<h2>2. {"Analiza lokacije, maske ovir in 24-urne GNSS geometrije" if lang == "sl" else "Site Analysis, Obstacle Mask & 24h GNSS Geometry"}</h2>')
        parts.append(
            '<div class="kpi-row">'
            f'<div class="kpi-card"><div class="kpi-label">SVF (odprto nebo)</div><div class="kpi-val">{_fmt_num(svf_v, "{:.1f}")} %</div><div class="kpi-sub">{"Zastirjenost" if lang == "sl" else "Blocked"}: {_fmt_num(summ.get("sky_blocked_pct"), "{:.1f}")} %</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"Ocena stojišča" if lang == "sl" else "Site Score"}</div><div class="kpi-val">{_esc(score_v)} / 100</div><div class="kpi-sub">{_esc(method_v)}</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"Povp. 24h PDOP" if lang == "sl" else "Avg 24h PDOP"}</div><div class="kpi-val">{_fmt_num(summ.get("mean_pdop_real"), "{:.2f}")}</div><div class="kpi-sub">Min: {_fmt_num(summ.get("min_pdop_real"), "{:.2f}")}</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"Povp. vidni sateliti" if lang == "sl" else "Avg Visible Sats"}</div><div class="kpi-val">{_fmt_num(summ.get("avg_vis_real"), "{:.1f}")}</div><div class="kpi-sub">Multipath: {_esc(mp_v)}</div></div>'
            "</div>"
        )

        # Top 3 Optimal Observation Windows
        top_wins = summ.get("top_windows") or summ.get("optimal_windows") or []
        if top_wins:
            parts.append(f'<h3>{"Optimalna časovna okna za GNSS izmero" if lang == "sl" else "Optimal GNSS Observation Windows"}</h3>')
            parts.append("<table><thead><tr><th>#</th><th>Časovno okno</th><th>Povp. PDOP</th><th>Povp. št. satelitov</th></tr></thead><tbody>")
            for idx_w, w in enumerate(top_wins[:3], start=1):
                w_lbl = w.get("label") or f"{w.get('start', '—')} – {w.get('end', '—')}"
                parts.append(
                    f"<tr><td>{idx_w}</td><td>{_esc(w_lbl)}</td>"
                    f"<td>{_fmt_num(w.get('mean_pdop', w.get('pdop')), '{:.2f}')}</td>"
                    f"<td>{_fmt_num(w.get('mean_sats', w.get('sats')), '{:.1f}')}</td></tr>"
                )
            parts.append("</tbody></table>")

        # Photo vs 3D model comparison if present
        p_cmp = (gnss_res.get("photo_obstruction") or {}).get("comparison") if isinstance(gnss_res.get("photo_obstruction"), dict) else None
        if isinstance(p_cmp, dict) and p_cmp.get("mae_deg") is not None:
            parts.append(f'<h3>{"Primerjava: Terenska fotografija neba vs. 3D model" if lang == "sl" else "Comparison: Field Sky Photo vs. 3D Model"}</h3>')
            parts.append(
                "<table><thead><tr><th>SVF foto [%]</th><th>SVF 3D model [%]</th><th>ΔSVF [%]</th><th>MAE [°]</th><th>RMSE [°]</th></tr></thead><tbody>"
                f"<tr><td>{_fmt_num(p_cmp.get('svf_photo_pct'), '{:.1f}')}</td>"
                f"<td>{_fmt_num(p_cmp.get('svf_model_pct'), '{:.1f}')}</td>"
                f"<td>{_fmt_num(p_cmp.get('svf_diff_pct'), '{:+.1f}')}</td>"
                f"<td>{_fmt_num(p_cmp.get('mae_deg'), '{:.1f}')}</td>"
                f"<td>{_fmt_num(p_cmp.get('rmse_deg'), '{:.1f}')}</td></tr></tbody></table>"
            )

        if rinex_val is None:
            hor_g = gnss_res.get("total_mask_deg") if gnss_res.get("total_mask_deg") is not None else gnss_res.get("horizon_deg")
            svg_h = _build_polar_skyplot_svg(hor_g, None, size=290, lang=lang)
            parts.append(f'<div class="fig-row"><div class="fig-card">{svg_h}<div class="fig-cap">{"360° maska ovir (horizont) na izbranem stojišču" if lang == "sl" else "360° Obstacle Horizon Mask at Station"}</div></div></div>')

    # Section 3: Empirical RINEX Validation
    fn_edge_deg: float | None = None
    if rinex_val is not None and isinstance(rinex_val.get("overall"), dict):
        ov = rinex_val["overall"]
        recs = rinex_val.get("records") or []
        fn_edge_deg = _compute_fn_edge_offset_deg(recs)
        sec_num = "3" if gnss_res is not None else "2"
        parts.append(f'<h2>{sec_num}. {"Empirična validacija napovedi proti dejanskim RINEX meritvam" if lang == "sl" else "Empirical Validation Against Actual RINEX Observations"}</h2>')

        excl_str = ", ".join(rinex_val.get("excluded_prns") or []) or ("Noben" if lang == "sl" else "None")
        rec_ant = " / ".join(x for x in (rmeta.get("receiver_type"), rmeta.get("antenna_type")) if x) or "—"
        parts.append(
            '<div class="meta-box"><div class="meta-grid">'
            f'<div><b>{"RINEX datoteka" if lang == "sl" else "RINEX File"}:</b> {_esc(rmeta.get("filename"))} (v{_fmt_num(rmeta.get("version"), "{:.2f}")})</div>'
            f'<div><b>{"Sprejemnik / Antena" if lang == "sl" else "Receiver / Antenna"}:</b> {_esc(rec_ant)}</div>'
            f'<div><b>{"Trajanje meritev" if lang == "sl" else "Duration"}:</b> {_fmt_num(rmeta.get("duration_min"), "{:.1f}")} min</div>'
            f'<div><b>{"Izključeni nezdravi PRN (>45°)" if lang == "sl" else "Excluded Unhealthy PRNs"}:</b> {_esc(excl_str)}</div>'
            "</div></div>"
        )

        parts.append(
            '<div class="kpi-row">'
            f'<div class="kpi-card"><div class="kpi-label">{"Točnost napovedi" if lang == "sl" else "Accuracy"}</div><div class="kpi-val">{_fmt_num(ov.get("accuracy_pct"), "{:.1f}")} %</div><div class="kpi-sub">F1 = {_fmt_num(ov.get("f1_pct"), "{:.1f}")} %</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">TP / TN / FN / FP</div><div class="kpi-val">{ov.get("tp", 0)} / {ov.get("tn", 0)}</div><div class="kpi-sub">FN={ov.get("fn", 0)}, FP={ov.get("fp", 0)}</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"Sateliti (Nap. vs RINEX)" if lang == "sl" else "Sats (Pred vs RINEX)"}</div><div class="kpi-val">{_fmt_num(rinex_val.get("mean_pred_count"), "{:.1f}")} vs {_fmt_num(rinex_val.get("mean_rinex_count"), "{:.1f}")}</div><div class="kpi-sub">RMSE = {_fmt_num(rinex_val.get("count_rmse"), "{:.2f}")} sat.</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"PDOP (Nap. vs RINEX)" if lang == "sl" else "PDOP (Pred vs RINEX)"}</div><div class="kpi-val">{_fmt_num(rinex_val.get("mean_pred_pdop"), "{:.2f}")} vs {_fmt_num(rinex_val.get("mean_rinex_pdop"), "{:.2f}")}</div><div class="kpi-sub">{"Odmik FN pod robom" if lang == "sl" else "FN edge offset"}: {_fmt_num(fn_edge_deg, "{:.1f}°")}</div></div>'
            "</div>"
        )

        # Inline SVG Validation Polar Skyplot + Dual Time-Series Chart
        svg_sky = _build_polar_skyplot_svg(rinex_val.get("horizon_mask_deg"), recs, size=300, lang=lang)
        svg_ts = _build_rinex_timeseries_svg(rinex_val.get("timeline_df"), width=400, height=230, lang=lang)
        parts.append(
            '<div class="fig-row">'
            f'<div class="fig-card">{svg_sky}<div class="fig-cap">{"Validacijski Skyplot (🟢 TP, 🔵 FN, 🟠 FP, ⬛ TN, rdeče = maska ovir)" if lang == "sl" else "Validation Skyplot (TP/FN/FP/TN + red horizon mask)"}</div></div>'
            + (f'<div class="fig-card">{svg_ts}<div class="fig-cap">{"Časovna primerjava števila satelitov in PDOP" if lang == "sl" else "Satellite Count & PDOP Comparison Over Time"}</div></div>' if svg_ts else "")
            + "</div>"
        )

        # Constellation accuracy table
        pc_map = rinex_val.get("per_constellation") or {}
        if pc_map:
            parts.append(f'<h3>{"Točnost po konstelacijah" if lang == "sl" else "Accuracy by Constellation"}</h3>')
            parts.append("<table><thead><tr><th>Konstelacija</th><th>TP</th><th>TN</th><th>FN</th><th>FP</th><th>Točnost [%]</th><th>F1 [%]</th></tr></thead><tbody>")
            for ck, d in pc_map.items():
                acc_s = "Ni v SP3" if d.get("missing_in_sp3") else _fmt_num(d.get("accuracy_pct"), "{:.1f}")
                f1_s = "Ni v SP3" if d.get("missing_in_sp3") else _fmt_num(d.get("f1_pct"), "{:.1f}")
                parts.append(
                    f"<tr><td><b>{_esc(ck)}</b></td><td>{d.get('tp', 0)}</td><td>{d.get('tn', 0)}</td>"
                    f"<td>{d.get('fn', 0)}</td><td>{d.get('fp', 0)}</td><td>{acc_s}</td><td>{f1_s}</td></tr>"
                )
            parts.append("</tbody></table>")

        # Azimuth sector table
        az_df = rinex_val.get("azimuth_summary_df")
        if az_df is not None and not getattr(az_df, "empty", True):
            parts.append(f'<h3>{"Odstopanja po azimutnih sektorjih (N–NW)" if lang == "sl" else "Azimuthal Discrepancy Summary (N–NW)"}</h3>')
            cols = list(az_df.columns)
            parts.append("<table><thead><tr>" + "".join(f"<th>{_esc(c)}</th>" for c in cols) + "</tr></thead><tbody>")
            for _, row in az_df.iterrows():
                parts.append("<tr>" + "".join(f"<td>{_esc(row[c])}</td>" for c in cols) + "</tr>")
            parts.append("</tbody></table>")

        # C/N0 Signal Strength Analysis subsection (when S* SNR columns are present)
        cn0_res = rinex_val.get("cn0_analysis")
        if isinstance(cn0_res, dict) and cn0_res.get("has_cn0"):
            z_map = cn0_res.get("zones") or {}
            z_clr = z_map.get("clear_sky") or {}
            z_edg = z_map.get("edge_diffraction") or {}
            z_beh = z_map.get("behind_obstacle") or {}
            att_e = cn0_res.get("attenuation_edge_db")
            att_b = cn0_res.get("attenuation_behind_db")
            weak_p = float(cn0_res.get("weak_signal_pct", 0.0) or 0.0)
            parts.append(
                f'<h3>{"Analiza jakosti GNSS signala (C/N0)" if lang == "sl" else "GNSS Signal Strength Analysis (C/N0)"}</h3>'
            )
            parts.append(
                '<div class="kpi-grid">'
                f'<div class="kpi-card"><div class="kpi-label">{"C/N0 prosto nebo" if lang == "sl" else "C/N0 Clear Sky"}</div><div class="kpi-val">{_fmt_num(z_clr.get("mean_cn0"), "{:.1f}")} dB-Hz</div><div class="kpi-sub">n = {z_clr.get("count", 0)}</div></div>'
                f'<div class="kpi-card"><div class="kpi-label">{"Slabljenje ob robu" if lang == "sl" else "Edge Attenuation"}</div><div class="kpi-val">-{_fmt_num(att_e, "{:.1f}")} dB</div><div class="kpi-sub">Rob: {_fmt_num(z_edg.get("mean_cn0"), "{:.1f}")} dB-Hz</div></div>'
                f'<div class="kpi-card"><div class="kpi-label">{"C/N0 za ovirami" if lang == "sl" else "C/N0 Behind Obst."}</div><div class="kpi-val">{_fmt_num(z_beh.get("mean_cn0"), "{:.1f}")} dB-Hz</div><div class="kpi-sub">Δ = -{_fmt_num(att_b, "{:.1f}")} dB</div></div>'
                f'<div class="kpi-card"><div class="kpi-label">{"Šibki <32 dB-Hz" if lang == "sl" else "Weak <32 dB-Hz"}</div><div class="kpi-val">{weak_p:.1f} %</div><div class="kpi-sub">{"Močni ≥42" if lang == "sl" else "Strong ≥42"}: {float(cn0_res.get("strong_signal_pct", 0.0)):.1f} %</div></div>'
                "</div>"
            )
            cn0_cdf = cn0_res.get("constellation_df")
            if cn0_cdf is not None and not getattr(cn0_cdf, "empty", True):
                c_cols = list(cn0_cdf.columns)
                parts.append("<table><thead><tr>" + "".join(f"<th>{_esc(c)}</th>" for c in c_cols) + "</tr></thead><tbody>")
                for _, crow in cn0_cdf.iterrows():
                    parts.append("<tr>" + "".join(f"<td>{_esc('—' if crow[c] is None or (isinstance(crow[c], float) and not math.isfinite(crow[c])) else crow[c])}</td>" for c in c_cols) + "</tr>")
                parts.append("</tbody></table>")
            interp_cn0 = (
                f"Izmerjeno slabljenje signala ob robu ovir znaša {_fmt_num(att_e, '{:.1f}')} dB-Hz (difrakcija), za ovirami pa {_fmt_num(att_b, '{:.1f}')} dB-Hz (slabljenje skozi krošnje / NLOS tveganje). Delež šibkih opazovanj pod 32 dB-Hz znaša {weak_p:.1f} %."
                if lang == "sl"
                else f"Measured signal attenuation is {_fmt_num(att_e, '{:.1f}')} dB-Hz at obstacle edges (diffraction) and {_fmt_num(att_b, '{:.1f}')} dB-Hz behind obstacles (foliage/NLOS risk), with {weak_p:.1f}% of observations below 32 dB-Hz."
            )
            parts.append(f'<div class="callout">{_esc(interp_cn0)}</div>')

        # Dual-Frequency Code Multipath (MP1) subsection (when L2/L5 phase is present)
        mp1_res = rinex_val.get("multipath_analysis")
        if isinstance(mp1_res, dict) and mp1_res.get("has_multipath"):
            parts.append(
                f'<h3>{"Analiza večpotnosti (MP1)" if lang == "sl" else "Code Multipath Analysis (MP1)"}</h3>'
            )
            parts.append(
                '<div class="kpi-row">'
                f'<div class="kpi-card"><div class="kpi-label">{"MP1 RMS skupno" if lang == "sl" else "MP1 RMS Overall"}</div><div class="kpi-val">{_fmt_num(mp1_res.get("mp1_rms_all_m"), "{:.2f}")} m</div><div class="kpi-sub">P95 = {_fmt_num(mp1_res.get("mp1_p95_m"), "{:.2f}")} m</div></div>'
                f'<div class="kpi-card"><div class="kpi-label">{"MP1 prosto nebo" if lang == "sl" else "MP1 Clear Sky"}</div><div class="kpi-val">{_fmt_num(mp1_res.get("mp1_rms_clear_m"), "{:.2f}")} m</div><div class="kpi-sub">n = {(mp1_res.get("zones") or {}).get("clear_sky", {}).get("count", 0)}</div></div>'
                f'<div class="kpi-card"><div class="kpi-label">{"MP1 ob/za ovirami" if lang == "sl" else "MP1 Edge/Behind"}</div><div class="kpi-val">{_fmt_num(mp1_res.get("mp1_rms_obstacle_m"), "{:.2f}")} m</div><div class="kpi-sub">Rob: {_fmt_num(mp1_res.get("mp1_rms_edge_m"), "{:.2f}")} m</div></div>'
                f'<div class="kpi-card"><div class="kpi-label">{"Visoka >0,5 m" if lang == "sl" else "High >0.5 m"}</div><div class="kpi-val">{float(mp1_res.get("high_mp_pct", 0.0)):.1f} %</div><div class="kpi-sub">n = {mp1_res.get("count", 0)}</div></div>'
                "</div>"
            )
            mp_cdf = mp1_res.get("constellation_df")
            if mp_cdf is not None and not getattr(mp_cdf, "empty", True):
                m_cols = list(mp_cdf.columns)
                parts.append("<table><thead><tr>" + "".join(f"<th>{_esc(c)}</th>" for c in m_cols) + "</tr></thead><tbody>")
                for _, mrow in mp_cdf.iterrows():
                    parts.append("<tr>" + "".join(f"<td>{_esc('—' if mrow[c] is None or (isinstance(mrow[c], float) and not math.isfinite(mrow[c])) else mrow[c])}</td>" for c in m_cols) + "</tr>")
                parts.append("</tbody></table>")

    # Optional Elevation Cutoff Sensitivity Analysis (5°–30°)
    sens_res = context.get("cutoff_sensitivity") if isinstance(context.get("cutoff_sensitivity"), dict) else None
    if sens_res and sens_res.get("ok") and sens_res.get("rows"):
        s_rows = sens_res["rows"]
        s_has_cn0 = bool(sens_res.get("has_cn0", False))
        s_rec = sens_res.get("recommended_cutoff_deg")
        parts.append(
            f'<h3>{"Analiza občutljivosti kota odseka (5°–30°)" if lang == "sl" else "Elevation Cutoff Sensitivity Analysis (5°–30°)"}</h3>'
        )
        s_reason = str(sens_res.get("reason_sl" if lang == "sl" else "reason_en") or "")
        if s_reason:
            parts.append(f'<div class="callout"><b>🎯 {_esc(s_reason)}</b></div>')
        if s_has_cn0:
            parts.append(
                "<table><thead><tr><th>Cutoff [°]</th><th>Točnost [%]</th><th>F1 [%]</th>"
                "<th>Povp. sat.</th><th>Izpad &lt;4 [%]</th><th>PDOP</th><th>C/N0 [dB-Hz]</th><th>Šibki &lt;32 [%]</th></tr></thead><tbody>"
            )
        else:
            parts.append(
                "<table><thead><tr><th>Cutoff [°]</th><th>Točnost [%]</th><th>F1 [%]</th>"
                "<th>Povp. sat.</th><th>Izpad &lt;4 [%]</th><th>PDOP</th></tr></thead><tbody>"
            )
        for sr in s_rows:
            is_r = (s_rec is not None) and (sr.get("cutoff_deg") == s_rec)
            b_o = "<b>" if is_r else ""
            b_c = "</b>" if is_r else ""
            star = " ★" if is_r else ""
            if s_has_cn0:
                parts.append(
                    f"<tr><td>{b_o}{sr.get('cutoff_deg')}°{star}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('accuracy_pct'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('f1_pct'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('mean_sats'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('outage_pct'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('mean_pdop'), '{:.2f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('mean_cn0_dbhz'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('weak_cn0_pct'), '{:.1f}')}{b_c}</td></tr>"
                )
            else:
                parts.append(
                    f"<tr><td>{b_o}{sr.get('cutoff_deg')}°{star}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('accuracy_pct'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('f1_pct'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('mean_sats'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('outage_pct'), '{:.1f}')}{b_c}</td>"
                    f"<td>{b_o}{_fmt_num(sr.get('mean_pdop'), '{:.2f}')}{b_c}</td></tr>"
                )
        parts.append("</tbody></table>")

    # Optional Field Conditions Section (SIGNAL, NOAA Kp, Open-Meteo, A Priori Estimates)
    fc_bundle = context.get("field_conditions") if isinstance(context.get("field_conditions"), dict) else None
    if fc_bundle and isinstance(fc_bundle.get("readiness"), dict):
        fc_sig = fc_bundle.get("signal") or {}
        fc_near = fc_sig.get("nearest") or {}
        fc_noaa = fc_bundle.get("noaa") or {}
        fc_wx = fc_bundle.get("weather") or {}
        fc_rd = fc_bundle.get("readiness") or {}
        fc_title = (
            "Terenski pogoji (SIGNAL, Kp ionosfera, a priori ocena)"
            if lang == "sl"
            else "Field Conditions (SIGNAL, Kp Ionosphere, A Priori Estimate)"
        )
        parts.append(f"<h2>{_esc(fc_title)}</h2>")
        kp_s = (
            f"Kp {float(fc_noaa['current_kp']):.1f} ({fc_noaa.get('noaa_scale', 'G0')})"
            if (fc_noaa.get("ok") and fc_noaa.get("current_kp") is not None)
            else "N/A"
        )
        sig_s = (
            f"{fc_near.get('name', '—')} ({_fmt_num(fc_near.get('distance_km'), '{:.1f}')} km)"
            if fc_near
            else "—"
        )
        wx_s = (
            f"{_fmt_num(fc_wx.get('temp_min_c'), '{:.0f}')}…{_fmt_num(fc_wx.get('temp_max_c'), '{:.0f}')} °C · {_fmt_num(fc_wx.get('precip_mm'), '{:.1f}')} mm"
            if fc_wx.get("ok")
            else ("—" if lang == "sl" else "N/A")
        )
        parts.append(
            '<div class="kpi-row">'
            f'<div class="kpi-card"><div class="kpi-label">{"Najbližja postaja SIGNAL" if lang == "sl" else "Nearest SIGNAL"}</div><div class="kpi-val">{_esc(sig_s)}</div><div class="kpi-sub">Az {_fmt_num(fc_near.get("azimuth_deg"), "{:.0f}")}°</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"Ionosfera (NOAA Kp)" if lang == "sl" else "Ionosphere (NOAA Kp)"}</div><div class="kpi-val">{_esc(kp_s)}</div><div class="kpi-sub">{_esc(fc_noaa.get("status_label_sl" if lang == "sl" else "status_label_en", ""))}</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"A priori RTK (VRS)" if lang == "sl" else "A Priori RTK (VRS)"}</div><div class="kpi-val">±{_fmt_num(fc_rd.get("sigma_hz_vrs_mm"), "{:.0f}")} / ±{_fmt_num(fc_rd.get("sigma_v_vrs_mm"), "{:.0f}")} mm</div><div class="kpi-sub">{"Statično" if lang == "sl" else "Static"} ≥ {fc_rd.get("min_static_min", "—")} min</div></div>'
            f'<div class="kpi-card"><div class="kpi-label">{"Vreme (Open-Meteo)" if lang == "sl" else "Weather (Open-Meteo)"}</div><div class="kpi-val">{_esc(wx_s)}</div><div class="kpi-sub">{_esc(fc_rd.get("status", "GO"))}</div></div>'
            "</div>"
        )
        fc_banner = str(fc_rd.get("banner_sl" if lang == "sl" else "banner_en") or "")
        fc_reasons = "; ".join(str(r) for r in (fc_rd.get("reasons_sl" if lang == "sl" else "reasons_en") or []))
        parts.append(f'<div class="callout"><b>{_esc(fc_banner)}</b> — {_esc(fc_reasons)}</div>')

    # Optional Top-3 Optimal Survey Windows & Avoid Intervals
    opt_w = context.get("optimal_windows") if isinstance(context.get("optimal_windows"), dict) else None
    if opt_w and opt_w.get("ok") and opt_w.get("windows"):
        ow_title = (
            f"Priporočeni optimalni termini izmere (Top {len(opt_w['windows'])}, {opt_w.get('duration_min', 60)} min)"
            if lang == "sl"
            else f"Recommended Optimal Survey Windows (Top {len(opt_w['windows'])}, {opt_w.get('duration_min', 60)} min)"
        )
        parts.append(f"<h2>{_esc(ow_title)}</h2>")
        parts.append(
            "<table><thead><tr><th>Rang</th><th>Termin</th><th>Ocena</th><th>PDOP (povp. / maks.)</th>"
            "<th>Sateliti (min / povp.)</th><th>Vreme / Kp</th></tr></thead><tbody>"
        )
        for w in opt_w["windows"]:
            wx_s_parts = []
            if w.get("precip_mm") is not None:
                wx_s_parts.append(f"{_fmt_num(w.get('precip_mm'), '{:.1f}')} mm")
            if w.get("kp_val") is not None:
                wx_s_parts.append(f"Kp {_fmt_num(w.get('kp_val'), '{:.1f}')}")
            wx_cell = " · ".join(wx_s_parts) if wx_s_parts else "—"
            parts.append(
                f"<tr><td><b>#{w.get('rank', 1)}</b></td>"
                f"<td><b>{_esc(w.get('start_time'))} – {_esc(w.get('end_time'))}</b></td>"
                f"<td>{_esc(w.get('rating_sl' if lang == 'sl' else 'rating_en', ''))} ({w.get('score_0_100', '—')}/100)</td>"
                f"<td>{_fmt_num(w.get('mean_pdop'), '{:.2f}')} / {_fmt_num(w.get('max_pdop'), '{:.2f}')}</td>"
                f"<td>{w.get('min_sats', '—')} / {_fmt_num(w.get('mean_sats'), '{:.1f}')}</td>"
                f"<td>{_esc(wx_cell)}</td></tr>"
            )
        parts.append("</tbody></table>")
        av_list = opt_w.get("avoid_intervals" if lang == "sl" else "avoid_intervals_en") or []
        if av_list:
            av_pref = "Termini s slabšo geometrijo (izognite se):" if lang == "sl" else "Poor geometry intervals (avoid):"
            parts.append(f'<div class="callout" style="background:#FFFBEB;border-left-color:#D97706;"><b>⚠️ {_esc(av_pref)}</b> {_esc(", ".join(av_list[:6]))}</div>')

    # Final Section: Automated Geodetic Conclusion & Field Recommendations
    conc_num = "4" if (gnss_res is not None and rinex_val is not None) else "3"
    parts.append(f'<h2>{conc_num}. {"Zaključek in priporočila za terensko izmero" if lang == "sl" else "Conclusion & Field Survey Recommendations"}</h2>')
    conc_lines: list[str] = []
    if gnss_res is not None:
        svf_f = float((gnss_res.get("summary") or {}).get("svf_pct", 0.0) or 0.0)
        if svf_f >= 80.0:
            conc_lines.append(
                f"Stojišče ima visoko odprtost neba (SVF = {svf_f:.1f} %), zato je primerno za hitro in zanesljivo RTK ali statično GNSS izmero."
                if lang == "sl"
                else f"The station exhibits high sky visibility (SVF = {svf_f:.1f}%), suitable for reliable RTK or static GNSS surveying."
            )
        elif svf_f >= 60.0:
            conc_lines.append(
                f"Stojišče je zmerno zastirano (SVF = {svf_f:.1f} %); priporočena je izbira optimalnega časovnega okna ali daljše statično opazovanje z večkonstelacijskim sprejemnikom."
                if lang == "sl"
                else f"The station has moderate obstruction (SVF = {svf_f:.1f}%); observe during optimal DOP windows or use extended static occupation."
            )
        else:
            conc_lines.append(
                f"Stojišče je močno zastirano (SVF = {svf_f:.1f} %); priporočena je ekscentrična GNSS navezava s tahimetrom na bližnjo odprto točko."
                if lang == "sl"
                else f"The station is heavily obstructed (SVF = {svf_f:.1f}%); eccentric GNSS + tachymetry tie-in from a nearby open-sky point is recommended."
            )
    if rinex_val is not None and isinstance(rinex_val.get("overall"), dict):
        acc_f = float(rinex_val["overall"].get("accuracy_pct", 0.0))
        fn_txt = f" (povp. odmik FN pod robom 3D maske: {fn_edge_deg:.1f}°)" if fn_edge_deg is not None else ""
        conc_lines.append(
            f"Empirična validacija proti dejanskim RINEX meritvam je dosegla točnost {acc_f:.1f} % (F1 = {rinex_val['overall'].get('f1_pct', 0.0):.1f} %){fn_txt}, kar potrjuje uporabnost 3D modela ovir za terensko načrtovanje."
            if lang == "sl"
            else f"Empirical RINEX validation achieved {acc_f:.1f}% accuracy (F1 = {rinex_val['overall'].get('f1_pct', 0.0):.1f}%){fn_txt}, confirming the reliability of the 3D obstacle model for mission planning."
        )
    if not conc_lines:
        conc_lines.append("Za celovito poročilo zaženite GNSS izračun in/ali validacijo RINEX." if lang == "sl" else "Run GNSS planning and/or RINEX validation for complete conclusions.")

    parts.append(f'<div class="callout">{" ".join(_esc(c) for c in conc_lines)}</div>')
    parts.append(
        '<div class="footer-note">'
        '<span>GeoSat Plan — Geodetski elaborat (A4 tisk / PDF)</span>'
        f'<span>{_esc(now_str)}</span>'
        "</div></div></body></html>"
    )
    return "\n".join(parts).encode("utf-8")


def build_geodetic_elaborat_md(context: dict[str, Any], *, lang: str = "sl") -> bytes:
    """Build a clean Markdown version of the Geodetic Technical Report (ready for Word / LaTeX)."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    gnss_res = context.get("gnss_res") if isinstance(context.get("gnss_res"), dict) else None
    rinex_val = context.get("rinex_val") if isinstance(context.get("rinex_val"), dict) else None
    rmeta = (rinex_val.get("rinex_meta") or {}) if rinex_val else {}

    lat = rmeta.get("lat") if rmeta.get("lat") is not None else (gnss_res.get("lat") if gnss_res else context.get("lat"))
    lon = rmeta.get("lon") if rmeta.get("lon") is not None else (gnss_res.get("lon") if gnss_res else context.get("lon"))
    e_d96 = rmeta.get("e_d96") if rmeta.get("e_d96") is not None else (gnss_res.get("e_3794") if gnss_res else None)
    n_d96 = rmeta.get("n_d96") if rmeta.get("n_d96") is not None else (gnss_res.get("n_3794") if gnss_res else None)

    lines: list[str] = [
        "# Geodetski elaborat — Načrtovanje in validacija GNSS izmere" if lang == "sl" else "# Geodetic Technical Report — GNSS Planning & Validation",
        "",
        f"- **Datum:** {now_str}",
        "- **Sistem:** GeoSat Plan",
        f"- **D96/TM (EPSG:3794):** E = {_fmt_num(e_d96, '{:.2f}')} m, N = {_fmt_num(n_d96, '{:.2f}')} m",
        f"- **WGS84 (EPSG:4326):** φ = {_fmt_num(lat, '{:.6f}')}°, λ = {_fmt_num(lon, '{:.6f}')}°",
        "",
    ]

    if gnss_res is not None:
        summ = gnss_res.get("summary") or {}
        strat = summ.get("strategy") or gnss_res.get("strategy") or {}
        lines.extend(
            [
                "## 1. Analiza lokacije in 24-urne GNSS geometrije" if lang == "sl" else "## 1. Site Analysis & 24h GNSS Geometry",
                f"- **Odprto nebo (SVF):** {_fmt_num(summ.get('svf_pct'), '{:.1f}')} %",
                f"- **Ocena stojišča:** {strat.get('site_score', '—')} / 100 ({strat.get('recommended_method_sl' if lang == 'sl' else 'recommended_method_en', '—')})",
                f"- **Povp. 24h PDOP:** {_fmt_num(summ.get('mean_pdop_real'), '{:.2f}')} (min {_fmt_num(summ.get('min_pdop_real'), '{:.2f}')})",
                f"- **Povp. vidni sateliti:** {_fmt_num(summ.get('avg_vis_real'), '{:.1f}')}",
                "",
            ]
        )

    if rinex_val is not None and isinstance(rinex_val.get("overall"), dict):
        ov = rinex_val["overall"]
        fn_edge = _compute_fn_edge_offset_deg(rinex_val.get("records"))
        lines.extend(
            [
                "## 2. Empirična validacija proti dejanskim RINEX meritvam" if lang == "sl" else "## 2. Empirical Validation Against Actual RINEX",
                f"- **Datoteka:** `{rmeta.get('filename', '—')}` (RINEX v{_fmt_num(rmeta.get('version'), '{:.2f}')})",
                f"- **Točnost / F1:** {_fmt_num(ov.get('accuracy_pct'), '{:.1f}')} % / {_fmt_num(ov.get('f1_pct'), '{:.1f}')} %",
                f"- **Matrika zmede:** TP = {ov.get('tp', 0)}, TN = {ov.get('tn', 0)}, FN = {ov.get('fn', 0)}, FP = {ov.get('fp', 0)}",
                f"- **Sateliti (Napoved vs. RINEX):** {_fmt_num(rinex_val.get('mean_pred_count'), '{:.1f}')} vs. {_fmt_num(rinex_val.get('mean_rinex_count'), '{:.1f}')} (RMSE = {_fmt_num(rinex_val.get('count_rmse'), '{:.2f}')})",
                f"- **PDOP (Napoved vs. RINEX):** {_fmt_num(rinex_val.get('mean_pred_pdop'), '{:.2f}')} vs. {_fmt_num(rinex_val.get('mean_rinex_pdop'), '{:.2f}')}",
                f"- **Povp. odmik FN pod robom 3D maske:** {_fmt_num(fn_edge, '{:.1f}°')}",
                "",
                "### Točnost po konstelacijah",
                "| Konstelacija | TP | TN | FN | FP | Točnost [%] | F1 [%] |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for ck, d in (rinex_val.get("per_constellation") or {}).items():
            acc_s = "Ni v SP3" if d.get("missing_in_sp3") else _fmt_num(d.get("accuracy_pct"), "{:.1f}")
            f1_s = "Ni v SP3" if d.get("missing_in_sp3") else _fmt_num(d.get("f1_pct"), "{:.1f}")
            lines.append(f"| {ck} | {d.get('tp', 0)} | {d.get('tn', 0)} | {d.get('fn', 0)} | {d.get('fp', 0)} | {acc_s} | {f1_s} |")
        lines.append("")

        cn0_res = rinex_val.get("cn0_analysis")
        if isinstance(cn0_res, dict) and cn0_res.get("has_cn0"):
            z_map = cn0_res.get("zones") or {}
            z_clr = z_map.get("clear_sky") or {}
            z_edg = z_map.get("edge_diffraction") or {}
            z_beh = z_map.get("behind_obstacle") or {}
            lines.extend(
                [
                    "### Analiza jakosti GNSS signala (C/N0)" if lang == "sl" else "### GNSS Signal Strength Analysis (C/N0)",
                    f"- **Prosto nebo:** {_fmt_num(z_clr.get('mean_cn0'), '{:.1f}')} dB-Hz (n = {z_clr.get('count', 0)})",
                    f"- **Rob ovire / difrakcija:** {_fmt_num(z_edg.get('mean_cn0'), '{:.1f}')} dB-Hz (Δ = -{_fmt_num(cn0_res.get('attenuation_edge_db'), '{:.1f}')} dB-Hz)",
                    f"- **Za oviro (NLOS/krošnje):** {_fmt_num(z_beh.get('mean_cn0'), '{:.1f}')} dB-Hz (Δ = -{_fmt_num(cn0_res.get('attenuation_behind_db'), '{:.1f}')} dB-Hz)",
                    f"- **Delež šibkih signalov (<32 dB-Hz):** {float(cn0_res.get('weak_signal_pct', 0.0)):.1f} %",
                    "",
                ]
            )

        mp1_res = rinex_val.get("multipath_analysis")
        if isinstance(mp1_res, dict) and mp1_res.get("has_multipath"):
            lines.extend(
                [
                    "### Analiza večpotnosti (MP1)" if lang == "sl" else "### Code Multipath Analysis (MP1)",
                    f"- **MP1 RMS (skupno):** {_fmt_num(mp1_res.get('mp1_rms_all_m'), '{:.2f}')} m (P95 = {_fmt_num(mp1_res.get('mp1_p95_m'), '{:.2f}')} m, n = {mp1_res.get('count', 0)})",
                    f"- **MP1 RMS (prosto nebo):** {_fmt_num(mp1_res.get('mp1_rms_clear_m'), '{:.2f}')} m",
                    f"- **MP1 RMS (ob/za ovirami):** {_fmt_num(mp1_res.get('mp1_rms_obstacle_m'), '{:.2f}')} m (rob: {_fmt_num(mp1_res.get('mp1_rms_edge_m'), '{:.2f}')} m, za oviro: {_fmt_num(mp1_res.get('mp1_rms_behind_m'), '{:.2f}')} m)",
                    f"- **Delež visoke večpotnosti (>0,5 m):** {float(mp1_res.get('high_mp_pct', 0.0)):.1f} %",
                    "",
                ]
            )

    sens_res = context.get("cutoff_sensitivity") if isinstance(context.get("cutoff_sensitivity"), dict) else None
    if sens_res and sens_res.get("ok") and sens_res.get("rows"):
        s_has_cn0 = bool(sens_res.get("has_cn0", False))
        s_rec = sens_res.get("recommended_cutoff_deg")
        lines.append("### Analiza občutljivosti kota odseka (5°–30°)" if lang == "sl" else "### Elevation Cutoff Sensitivity Analysis (5°–30°)")
        lines.append(f"- **Priporočilo:** {sens_res.get('reason_sl' if lang == 'sl' else 'reason_en', '—')}")
        lines.append("")
        if s_has_cn0:
            lines.extend(["| Cutoff [°] | Točnost [%] | F1 [%] | Povp. sat. | PDOP | C/N0 [dB-Hz] | Šibki <32 [%] |", "|---:|---:|---:|---:|---:|---:|---:|"])
            for sr in sens_res["rows"]:
                star = " ★" if (s_rec is not None and sr.get("cutoff_deg") == s_rec) else ""
                lines.append(
                    f"| {sr.get('cutoff_deg')}°{star} | {_fmt_num(sr.get('accuracy_pct'), '{:.1f}')} | {_fmt_num(sr.get('f1_pct'), '{:.1f}')} | "
                    f"{_fmt_num(sr.get('mean_sats'), '{:.1f}')} | {_fmt_num(sr.get('mean_pdop'), '{:.2f}')} | "
                    f"{_fmt_num(sr.get('mean_cn0_dbhz'), '{:.1f}')} | {_fmt_num(sr.get('weak_cn0_pct'), '{:.1f}')} |"
                )
        else:
            lines.extend(["| Cutoff [°] | Točnost [%] | F1 [%] | Povp. sat. | Izpad <4 [%] | PDOP |", "|---:|---:|---:|---:|---:|---:|"])
            for sr in sens_res["rows"]:
                star = " ★" if (s_rec is not None and sr.get("cutoff_deg") == s_rec) else ""
                lines.append(
                    f"| {sr.get('cutoff_deg')}°{star} | {_fmt_num(sr.get('accuracy_pct'), '{:.1f}')} | {_fmt_num(sr.get('f1_pct'), '{:.1f}')} | "
                    f"{_fmt_num(sr.get('mean_sats'), '{:.1f}')} | {_fmt_num(sr.get('outage_pct'), '{:.1f}')} | {_fmt_num(sr.get('mean_pdop'), '{:.2f}')} |"
                )
        lines.append("")

    fc_bundle = context.get("field_conditions") if isinstance(context.get("field_conditions"), dict) else None
    if fc_bundle and isinstance(fc_bundle.get("readiness"), dict):
        fc_sig = fc_bundle.get("signal") or {}
        fc_near = fc_sig.get("nearest") or {}
        fc_noaa = fc_bundle.get("noaa") or {}
        fc_wx = fc_bundle.get("weather") or {}
        fc_rd = fc_bundle.get("readiness") or {}
        kp_s = (
            f"Kp {float(fc_noaa['current_kp']):.1f} ({fc_noaa.get('noaa_scale', 'G0')})"
            if (fc_noaa.get("ok") and fc_noaa.get("current_kp") is not None)
            else "N/A"
        )
        lines.extend(
            [
                "## Terenski pogoji (SIGNAL, Kp ionosfera, a priori ocena)" if lang == "sl" else "## Field Conditions (SIGNAL, Kp Ionosphere, A Priori Estimate)",
                f"- **Pripravljenost:** {fc_rd.get('banner_sl' if lang == 'sl' else 'banner_en', '—')}",
                f"- **Najbližja postaja SIGNAL:** {fc_near.get('name', '—')} ({fc_near.get('code', '—')}) · {_fmt_num(fc_near.get('distance_km'), '{:.1f}')} km (Az {_fmt_num(fc_near.get('azimuth_deg'), '{:.0f}')}°)",
                f"- **Ionosfera (NOAA SWPC):** {kp_s}",
                f"- **A priori RTK (VRS):** ±{_fmt_num(fc_rd.get('sigma_hz_vrs_mm'), '{:.0f}')} mm (HZ) / ±{_fmt_num(fc_rd.get('sigma_v_vrs_mm'), '{:.0f}')} mm (V) · **Statična seja:** ≥ {fc_rd.get('min_static_min', '—')} min",
                f"- **Vreme (Open-Meteo):** {_fmt_num(fc_wx.get('temp_min_c'), '{:.0f}')}…{_fmt_num(fc_wx.get('temp_max_c'), '{:.0f}')} °C, padavine {_fmt_num(fc_wx.get('precip_mm'), '{:.1f}')} mm, veter {_fmt_num(fc_wx.get('wind_max_kmh'), '{:.0f}')} km/h"
                if fc_wx.get("ok")
                else ("- **Vreme (Open-Meteo):** ni podatka" if lang == "sl" else "- **Weather (Open-Meteo):** unavailable"),
                "",
            ]
        )

    opt_w = context.get("optimal_windows") if isinstance(context.get("optimal_windows"), dict) else None
    if opt_w and opt_w.get("ok") and opt_w.get("windows"):
        lines.extend(
            [
                f"## Priporočeni optimalni termini izmere ({opt_w.get('duration_min', 60)} min)"
                if lang == "sl"
                else f"## Recommended Optimal Survey Windows ({opt_w.get('duration_min', 60)} min)",
                "| Rang | Termin | Ocena | PDOP (povp./maks.) | Sateliti (min/povp.) |",
                "|---|---|---:|---:|---:|",
            ]
        )
        for w in opt_w["windows"]:
            lines.append(
                f"| #{w.get('rank', 1)} | {w.get('start_time')} – {w.get('end_time')} | {w.get('score_0_100', '—')}/100 | "
                f"{_fmt_num(w.get('mean_pdop'), '{:.2f}')} / {_fmt_num(w.get('max_pdop'), '{:.2f}')} | "
                f"{w.get('min_sats', '—')} / {_fmt_num(w.get('mean_sats'), '{:.1f}')} |"
            )
        av_list = opt_w.get("avoid_intervals" if lang == "sl" else "avoid_intervals_en") or []
        if av_list:
            lines.append(f"- **Izognite se (slabša geometrija):** {', '.join(av_list[:6])}" if lang == "sl" else f"- **Avoid (poor geometry):** {', '.join(av_list[:6])}")
        lines.append("")

    return "\n".join(lines).encode("utf-8")


def build_network_elaborat_html(network_res: dict[str, Any], *, lang: str = "sl") -> bytes:
    """Build an A4-printable HTML Geodetic Network Design & Qxx Least-Squares Technical Report."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    qs = network_res.get("qxx_summary") or {}
    fp = network_res.get("object_footprint") or {}
    stations = network_res.get("stations") or []
    edges = network_res.get("network_edges") or []

    title_m = "Geodetski elaborat — Zasnova in Qxx izravnava geodetske mreže" if lang == "sl" else "Geodetic Technical Report — Qxx Geodetic Network Design"
    parts = [
        '<!DOCTYPE html><html lang="sl"><head><meta charset="utf-8">',
        f"<title>{_esc(title_m)}</title>",
        _PRINT_CSS,
        '</head><body><div class="page-wrap">',
        '<div class="header-banner">',
        f'<div><h1 class="header-title">{_esc(title_m)}</h1>'
        f'<p class="header-sub"><b>GeoSat Plan</b> · 2D Gauss-Markov (GNSS + {"tahimeter" if lang == "sl" else "total station"})</p></div>',
        f'<div class="header-meta"><b>{"Datum" if lang == "sl" else "Date"}:</b> {_esc(now_str)}<br>'
        f'<b>{"Objekt" if lang == "sl" else "Object"}:</b> {_fmt_num(fp.get("area_m2"), "{:.1f}")} m² ({_esc(fp.get("source_sl" if lang == "sl" else "source_en"))})</div>',
        "</div>",
        '<div class="kpi-row">'
        f'<div class="kpi-card"><div class="kpi-label">{"Pokritost oglišč (≥2 viz.)" if lang == "sl" else "Corner Coverage"}</div><div class="kpi-val">{_fmt_num(qs.get("object_coverage_pct"), "{:.0f}")} %</div><div class="kpi-sub">{"Obroč" if lang == "sl" else "Ring"}: {_fmt_num(qs.get("encirclement_pct"), "{:.0f}")} %</div></div>'
        f'<div class="kpi-card"><div class="kpi-label">Povp. / Maks. mp</div><div class="kpi-val">{_fmt_num(qs.get("mean_mp_mm"), "{:.1f}")} / {_fmt_num(qs.get("max_mp_mm"), "{:.1f}")} mm</div><div class="kpi-sub">Povp. a = {_fmt_num(qs.get("mean_a_mm"), "{:.1f}")} mm</div></div>'
        f'<div class="kpi-card"><div class="kpi-label">Prostostne stopnje</div><div class="kpi-val">f = {qs.get("degrees_of_freedom", 0)}</div><div class="kpi-sub">n = {qs.get("n_obs", 0)}, u = {qs.get("n_unknowns", 0)}</div></div>'
        f'<div class="kpi-card"><div class="kpi-label">GNSS datum / Tahimeter</div><div class="kpi-val">{_esc(", ".join(qs.get("gnss_datum_labels") or []))}</div><div class="kpi-sub">{_esc(qs.get("tachymeter_preset", "3\""))} · {qs.get("n_edges", 0)} vizur</div></div>'
        "</div>",
        f'<h2>1. {"Izravnane točke mreže in parametri elips pogreškov (Qxx)" if lang == "sl" else "Adjusted Network Stations & Error Ellipses (Qxx)"}</h2>',
        "<table><thead><tr><th>Točka</th><th>Vloga</th><th>D96/TM E [m]</th><th>D96/TM N [m]</th><th>SVF [%]</th><th>a [mm]</th><th>b [mm]</th><th>θ [°]</th><th>mp [mm]</th></tr></thead><tbody>",
    ]
    for s in stations:
        parts.append(
            f"<tr><td><b>{_esc(s.get('label'))}</b></td><td>{_esc(s.get('role' if lang == 'sl' else 'role_en'))}</td>"
            f"<td>{_fmt_num(s.get('e_d96'), '{:.2f}')}</td><td>{_fmt_num(s.get('n_d96'), '{:.2f}')}</td>"
            f"<td>{_fmt_num(s.get('svf_pct'), '{:.1f}')}</td><td>{_fmt_num(s.get('a_mm'), '{:.2f}')}</td>"
            f"<td>{_fmt_num(s.get('b_mm'), '{:.2f}')}</td><td>{_fmt_num(s.get('theta_deg'), '{:.1f}')}</td>"
            f"<td><b>{_fmt_num(s.get('mp_mm'), '{:.2f}')}</b></td></tr>"
        )
    parts.append("</tbody></table>")

    if edges:
        parts.append(f'<h2>2. {"Seznam vizur v mreži (poligonske stranice)" if lang == "sl" else "Network Sightlines (Traverse Legs)"}</h2>')
        parts.append("<table><thead><tr><th>Od</th><th>Do</th><th>Dolžina [m]</th><th>Azimut [°]</th><th>Optična vidnost</th></tr></thead><tbody>")
        for e in edges:
            parts.append(
                f"<tr><td>{_esc(e.get('from_label'))}</td><td>{_esc(e.get('to_label'))}</td>"
                f"<td>{_fmt_num(e.get('dist_m'), '{:.1f}')}</td><td>{_fmt_num(e.get('azimuth_deg'), '{:.1f}')}</td>"
                f"<td>{_esc(e.get('los_status' if lang == 'sl' else 'los_status_en'))}</td></tr>"
            )
        parts.append("</tbody></table>")

    parts.append(
        '<div class="footer-note"><span>GeoSat Plan — Qxx Geodetski elaborat</span>'
        f"<span>{_esc(now_str)}</span></div></div></body></html>"
    )
    return "\n".join(parts).encode("utf-8")


def build_network_elaborat_md(network_res: dict[str, Any], *, lang: str = "sl") -> bytes:
    """Build a clean Markdown version of the Qxx Geodetic Network Report."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    qs = network_res.get("qxx_summary") or {}
    stations = network_res.get("stations") or []
    edges = network_res.get("network_edges") or []
    lines = [
        "# Geodetski elaborat — Zasnova in Qxx izravnava geodetske mreže" if lang == "sl" else "# Geodetic Network Qxx Report",
        "",
        f"- **Datum:** {now_str}",
        f"- **Pokritost oglišč (≥ 2 vizuri):** {_fmt_num(qs.get('object_coverage_pct'), '{:.0f}')} % (Obroč: {_fmt_num(qs.get('encirclement_pct'), '{:.0f}')} %)",
        f"- **Povp. / Maks. mp:** {_fmt_num(qs.get('mean_mp_mm'), '{:.2f}')} / {_fmt_num(qs.get('max_mp_mm'), '{:.2f}')} mm (f = {qs.get('degrees_of_freedom', 0)})",
        "",
        "## Točke mreže (Qxx)",
        "| Točka | Vloga | D96/TM E [m] | D96/TM N [m] | SVF [%] | a [mm] | b [mm] | θ [°] | mp [mm] |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in stations:
        lines.append(
            f"| {s.get('label')} | {s.get('role')} | {_fmt_num(s.get('e_d96'), '{:.2f}')} | {_fmt_num(s.get('n_d96'), '{:.2f}')} | "
            f"{_fmt_num(s.get('svf_pct'), '{:.1f}')} | {_fmt_num(s.get('a_mm'), '{:.2f}')} | {_fmt_num(s.get('b_mm'), '{:.2f}')} | "
            f"{_fmt_num(s.get('theta_deg'), '{:.1f}')} | {_fmt_num(s.get('mp_mm'), '{:.2f}')} |"
        )
    if edges:
        lines.extend(["", "## Vizure v mreži", "| Od | Do | Dolžina [m] | Azimut [°] | Vidnost |", "|---|---|---:|---:|---|"])
        for e in edges:
            lines.append(f"| {e.get('from_label')} | {e.get('to_label')} | {_fmt_num(e.get('dist_m'), '{:.1f}')} | {_fmt_num(e.get('azimuth_deg'), '{:.1f}')} | {e.get('los_status')} |")
    return "\n".join(lines).encode("utf-8")
