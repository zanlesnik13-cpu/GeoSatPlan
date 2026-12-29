"""Dynamic Publication-Quality A4 PDF Geodetic Elaborat Exporter (fpdf2 + Matplotlib Agg).

Features:
- 100% Slovenian Unicode support (č, š, ž, Č, Š, Ž) & geodetic symbols (°, ±, σ, Δ, ≥, ≤) via
  bundled Matplotlib DejaVuSans TrueType fonts (zero OS font-path failures on Windows/Linux).
- Strict 1 GB RAM safety: Agg backend at 150 DPI with immediate ``plt.close(fig)`` cleanup.
- Dynamic section auto-numbering: includes ONLY completed & user-selected analyses with zero
  empty placeholders or broken charts.
"""

from __future__ import annotations

import io
import math
import os
import re
from datetime import datetime, timezone
from typing import Any, Sequence

import numpy as np
from fpdf import FPDF

# ---------------------------------------------------------------------------
# Color Palette (Corporate Geodetic Navy & Slate)
# ---------------------------------------------------------------------------
_NAVY = (15, 23, 42)        # #0F172A
_ACCENT = (30, 64, 175)     # #1E40AF
_SLATE = (71, 85, 105)      # #475569
_LIGHT_BG = (241, 245, 249) # #F1F5F9
_BORDER = (226, 232, 240)   # #E2E8F0
_WHITE = (255, 255, 255)


def _find_dejavu_fonts() -> tuple[str | None, str | None]:
    """Locate DejaVuSans Regular & Bold TrueType fonts reliably via matplotlib or system paths."""
    reg_path: str | None = None
    bold_path: str | None = None
    try:
        import matplotlib.font_manager as fm

        cand_reg = fm.findfont(fm.FontProperties(family="DejaVu Sans", weight="normal"))
        cand_bold = fm.findfont(fm.FontProperties(family="DejaVu Sans", weight="bold"))
        if cand_reg and os.path.isfile(cand_reg) and "dejavu" in os.path.basename(cand_reg).lower():
            reg_path = cand_reg
        if cand_bold and os.path.isfile(cand_bold) and "dejavu" in os.path.basename(cand_bold).lower():
            bold_path = cand_bold
    except Exception:
        pass

    if not reg_path:
        for p in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "C:\\Windows\\Fonts\\arial.ttf",
        ):
            if os.path.isfile(p):
                reg_path = p
                break
    if not bold_path:
        for p in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "C:\\Windows\\Fonts\\arialbd.ttf",
        ):
            if os.path.isfile(p):
                bold_path = p
                break
    return reg_path, bold_path


_EMOJI_STRIP_RE = re.compile(
    "[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+",
    flags=re.UNICODE,
)


def _clean_txt(text: Any) -> str:
    """Clean text for DejaVuSans PDF rendering (preserve čšžČŠŽ & math symbols, remove color emojis)."""
    if text is None:
        return "—"
    s = str(text)
    s = _EMOJI_STRIP_RE.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s if s else "—"


def _fmt_num(val: Any, fmt: str = "{:.2f}") -> str:
    if val is None:
        return "—"
    try:
        f = float(val)
        return fmt.format(f) if math.isfinite(f) else "—"
    except (TypeError, ValueError):
        return "—"


# ---------------------------------------------------------------------------
# Dynamic Section Detection
# ---------------------------------------------------------------------------
SECTION_CATALOG: list[dict[str, str]] = [
    {"id": "meta", "label_sl": "Osnovni podatki in lokacija", "label_en": "Site Metadata & Coordinates", "short_sl": "Osnovni podatki", "short_en": "Metadata"},
    {"id": "field_conditions", "label_sl": "Terenski pogoji (SIGNAL, Kp, vreme)", "label_en": "Field Conditions (SIGNAL, Kp, Weather)", "short_sl": "Terenski pogoji", "short_en": "Field Conditions"},
    {"id": "obstacles_skyplot", "label_sl": "3D ovire, SVF in polarni Skyplot", "label_en": "3D Obstacles, SVF & Polar Skyplot", "short_sl": "Ovire in Skyplot", "short_en": "Obstacles & Skyplot"},
    {"id": "dop_windows", "label_sl": "24-urni DOP in Top 3 optimalni termini", "label_en": "24h DOP & Top 3 Optimal Windows", "short_sl": "24h DOP in termini", "short_en": "24h DOP & Windows"},
    {"id": "rinex_validation", "label_sl": "Empirična validacija z RINEX meritvami", "label_en": "Empirical RINEX Validation", "short_sl": "RINEX validacija", "short_en": "RINEX Validation"},
    {"id": "rinex_cn0", "label_sl": "Analiza jakosti signala (C/N0 / SNR)", "label_en": "Signal Strength Analysis (C/N0 / SNR)", "short_sl": "C/N0 jakost", "short_en": "C/N0 Strength"},
    {"id": "rinex_mp1", "label_sl": "Dvofrekvenčna večpotnost (MP1)", "label_en": "Dual-Frequency Multipath (MP1)", "short_sl": "MP1 večpotnost", "short_en": "MP1 Multipath"},
    {"id": "cutoff_sensitivity", "label_sl": "Občutljivost kota odseka (5°–30°)", "label_en": "Elevation Cutoff Sensitivity (5°–30°)", "short_sl": "Občutljivost 5°–30°", "short_en": "Cutoff 5°–30°"},
    {"id": "benchmark", "label_sl": "Primerjalna analiza več stojišč", "label_en": "Multi-Station Comparative Benchmark", "short_sl": "Primerjava stojišč", "short_en": "Station Benchmark"},
    {"id": "geodetic_network", "label_sl": "Zasnova in Qxx izravnava geodetske mreže", "label_en": "Geodetic Network Design & Qxx Adjustment", "short_sl": "Qxx mreža", "short_en": "Qxx Network"},
]


def detect_available_pdf_sections(context: dict[str, Any]) -> list[dict[str, str]]:
    """Return ordered list of section descriptors that have valid data present in ``context``."""
    gnss_res = context.get("gnss_res") if isinstance(context.get("gnss_res"), dict) else None
    rinex_val = context.get("rinex_val") if isinstance(context.get("rinex_val"), dict) else None
    fc = context.get("field_conditions") if isinstance(context.get("field_conditions"), dict) else None
    sens = context.get("cutoff_sensitivity") if isinstance(context.get("cutoff_sensitivity"), dict) else None
    bench = context.get("benchmark_records") if isinstance(context.get("benchmark_records"), list) else []
    net = context.get("network_res") if isinstance(context.get("network_res"), dict) else None

    present: set[str] = {"meta"}
    if fc and (isinstance(fc.get("readiness"), dict) or isinstance(fc.get("signal"), dict)):
        present.add("field_conditions")
    if (
        (gnss_res and (gnss_res.get("combined_phys_mask") is not None or gnss_res.get("total_mask_deg") is not None))
        or (rinex_val and rinex_val.get("horizon_mask_deg") is not None)
    ):
        present.add("obstacles_skyplot")
    if gnss_res and gnss_res.get("timeline_df") is not None and not getattr(gnss_res["timeline_df"], "empty", True):
        present.add("dop_windows")
    if rinex_val and isinstance(rinex_val.get("overall"), dict):
        present.add("rinex_validation")
    if rinex_val and isinstance(rinex_val.get("cn0_analysis"), dict) and rinex_val["cn0_analysis"].get("has_cn0"):
        present.add("rinex_cn0")
    if rinex_val and isinstance(rinex_val.get("multipath_analysis"), dict) and rinex_val["multipath_analysis"].get("has_multipath"):
        present.add("rinex_mp1")
    if sens and sens.get("ok") and sens.get("rows"):
        present.add("cutoff_sensitivity")
    if len([b for b in bench if isinstance(b, dict)]) >= 1:
        present.add("benchmark")
    if net and isinstance(net.get("stations"), list) and len(net["stations"]) >= 2:
        present.add("geodetic_network")

    return [item for item in SECTION_CATALOG if item["id"] in present]


# ---------------------------------------------------------------------------
# Lightweight Matplotlib Agg Chart Renderers (150 DPI, explicit plt.close)
# ---------------------------------------------------------------------------
_CONSTELLATION_COLORS: dict[str, str] = {
    "GPS": "#2563EB",      # blue
    "GLONASS": "#EA580C",  # orange
    "Galileo": "#059669",  # emerald green
    "BeiDou": "#7C3AED",   # purple
}
_CONSTELLATION_ORDER: tuple[str, ...] = ("GPS", "GLONASS", "Galileo", "BeiDou")


def _infer_constellation(const_val: Any, prn_val: Any) -> str:
    c = str(const_val or "").strip()
    if c in _CONSTELLATION_COLORS:
        return c
    p = str(prn_val or "").strip().upper()
    if p.startswith("G"):
        return "GPS"
    if p.startswith("R"):
        return "GLONASS"
    if p.startswith("E"):
        return "Galileo"
    if p.startswith("C"):
        return "BeiDou"
    return "GPS"


def transliterate_slovenian_filename(name: str, max_len: int = 40, default: str = "GNSS") -> str:
    """Transliterate Slovenian diacritics (č, š, ž, ć, đ) to ASCII before filename sanitization."""
    s = str(name or "").strip()
    trans = str.maketrans(
        {
            "č": "c",
            "Č": "C",
            "š": "s",
            "Š": "S",
            "ž": "z",
            "Ž": "Z",
            "ć": "c",
            "Ć": "C",
            "đ": "d",
            "Đ": "D",
        }
    )
    s = s.translate(trans)
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", s).strip("_")
    return (s[:max_len].strip("_") or default)


def _render_skyplot_png(
    horizon_mask: Sequence[float] | np.ndarray,
    *,
    cutoff_deg: float = 10.0,
    epoch_sat_states: list[list[dict[str, Any]]] | None = None,
    sat_tracks: list[dict[str, Any]] | None = None,
    constellation_avg_counts: dict[str, float] | None = None,
    ref_epoch_idx: int | None = None,
    half_window_epochs: int | None = None,
    epoch_label: str | None = None,
    lang: str = "sl",
) -> bytes | None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch

        hor = np.asarray(horizon_mask, dtype=np.float64)
        if hor.size == 0:
            return None
        n_h = hor.size
        # Gentle circular smoothing for visual clarity ONLY (does not alter actual geodetic mask arrays)
        hor_vis = (
            0.25 * np.roll(hor, -1) + 0.50 * hor + 0.25 * np.roll(hor, 1)
            if n_h >= 12
            else hor
        )
        az_rad = np.linspace(0.0, 2.0 * np.pi, n_h, endpoint=False)
        r_hor = 90.0 - np.clip(hor_vis, 0.0, 90.0)
        az_closed = np.append(az_rad, az_rad[0])
        r_closed = np.append(r_hor, r_hor[0])

        fig = plt.figure(figsize=(5.7, 5.35), dpi=150)
        ax = fig.add_subplot(111, projection="polar")
        ax.set_theta_zero_location("N")
        ax.set_theta_direction(-1)
        ax.set_ylim(0, 90)
        ax.set_yticks([0, 30, 60, 90])
        ax.set_yticklabels(["90°", "60°", "30°", "0°"], fontsize=7.5, color="#475569")
        ax.set_xticks(np.deg2rad([0, 45, 90, 135, 180, 225, 270, 315]))
        ax.set_xticklabels(
            (["S", "SV", "V", "JV", "J", "JZ", "Z", "SZ"] if lang == "sl" else ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]),
            fontsize=8.5,
            fontweight="bold",
            color="#0F172A",
        )
        ax.grid(color="#CBD5E1", linewidth=0.6)

        # 1. Muted rose/grey obstacle mask with clean dark-red outline
        ax.fill_between(az_closed, r_closed, 90.0, color="#BE123C", alpha=0.20, zorder=2)
        ax.plot(az_closed, r_closed, color="#881337", linewidth=1.2, zorder=3)

        # 2. Dashed cutoff ring
        th_c = np.linspace(0.0, 2.0 * np.pi, 120)
        ax.plot(th_c, np.full_like(th_c, 90.0 - float(cutoff_deg)), color="#1E40AF", linestyle="--", linewidth=1.0, zorder=3)

        # 3. Clean ±60 min constellation-colored orbital trails + reference-epoch PRN dots
        active_consts: set[str] = set()
        avg_counts: dict[str, float] = dict(constellation_avg_counts or {})
        ref_epoch_sats: list[dict[str, Any]] = []
        blocked_az: list[float] = []
        blocked_r: list[float] = []

        if epoch_sat_states:
            n_ep = len(epoch_sat_states)
            if half_window_epochs is not None:
                half_w = max(1, int(half_window_epochs))
            else:
                step_min_est = 1440.0 / float(max(1, n_ep))
                half_w = max(2, min(8, int(round(60.0 / max(5.0, step_min_est)))))
            if ref_epoch_idx is not None:
                r_idx = max(0, min(n_ep - 1, int(ref_epoch_idx)))
            else:
                r_idx = n_ep // 2
            lo = max(0, r_idx - half_w)
            hi = min(n_ep, r_idx + half_w + 1)
            window_eps = epoch_sat_states[lo:hi]
            ref_epoch_sats = list(epoch_sat_states[r_idx] or [])

            prn_tracks: dict[tuple[str, str], list[tuple[int, float, float, bool]]] = {}
            count_sums: dict[str, int] = {c: 0 for c in _CONSTELLATION_ORDER}
            for w_i, ep in enumerate(window_eps):
                for s in ep or []:
                    el_v = float(s.get("el_deg", -1.0))
                    if el_v < 0.0 or el_v < cutoff_deg:
                        continue
                    az_v = float(s.get("az_deg", 0.0)) % 360.0
                    prn = str(s.get("prn") or "")
                    cname = _infer_constellation(s.get("constellation"), prn)
                    vis = bool(s.get("visible_real", True))
                    active_consts.add(cname)
                    if vis:
                        count_sums[cname] = count_sums.get(cname, 0) + 1
                    else:
                        blocked_az.append(math.radians(az_v))
                        blocked_r.append(max(0.0, 90.0 - el_v))
                    if prn:
                        prn_tracks.setdefault((cname, prn), []).append((w_i, az_v, el_v, vis))

            if not avg_counts and window_eps:
                for cname in _CONSTELLATION_ORDER:
                    if cname in active_consts:
                        avg_counts[cname] = count_sums.get(cname, 0) / float(len(window_eps))

            for (cname, _prn), pts in prn_tracks.items():
                col = _CONSTELLATION_COLORS.get(cname, "#2563EB")
                seg_az: list[float] = []
                seg_r: list[float] = []
                prev_wi: int | None = None
                prev_az: float | None = None
                prev_el: float | None = None
                for w_i, az_v, el_v, vis in pts:
                    if not vis:
                        if len(seg_az) >= 2:
                            ax.plot(seg_az, seg_r, color=col, linewidth=1.2, alpha=0.65, zorder=4)
                        seg_az, seg_r, prev_wi, prev_az, prev_el = [], [], None, None, None
                        continue
                    if prev_az is not None and prev_el is not None and prev_wi is not None:
                        crossed_north = abs(az_v - prev_az) > 180.0
                        d_az = abs(((az_v - prev_az + 180.0) % 360.0) - 180.0)
                        d_el = abs(el_v - prev_el)
                        time_jump = (w_i - prev_wi) > 1
                        if crossed_north or time_jump or d_az > 25.0 or d_el > 20.0:
                            if len(seg_az) >= 2:
                                ax.plot(seg_az, seg_r, color=col, linewidth=1.2, alpha=0.65, zorder=4)
                            seg_az, seg_r = [], []
                    seg_az.append(math.radians(az_v))
                    seg_r.append(max(0.0, 90.0 - el_v))
                    prev_wi, prev_az, prev_el = w_i, az_v, el_v
                if len(seg_az) >= 2:
                    ax.plot(seg_az, seg_r, color=col, linewidth=1.2, alpha=0.65, zorder=4)

        elif sat_tracks:
            by_c: dict[str, tuple[list[float], list[float]]] = {}
            step_st = max(1, len(sat_tracks) // 260)
            for s in sat_tracks[::step_st]:
                el_v = float(s.get("el_deg", -1.0))
                if el_v < cutoff_deg:
                    continue
                az_r = math.radians(float(s.get("az_deg", 0.0)))
                r_v = max(0.0, 90.0 - el_v)
                cname = _infer_constellation(s.get("constellation"), s.get("prn"))
                if s.get("visible_real", True):
                    active_consts.add(cname)
                    by_c.setdefault(cname, ([], []))
                    by_c[cname][0].append(az_r)
                    by_c[cname][1].append(r_v)
                else:
                    blocked_az.append(az_r)
                    blocked_r.append(r_v)
            for cname, (azs, rs) in by_c.items():
                ax.scatter(azs, rs, s=9, color=_CONSTELLATION_COLORS.get(cname, "#2563EB"), alpha=0.65, zorder=4)

        if blocked_az:
            b_step = max(1, len(blocked_az) // 80)
            ax.scatter(
                blocked_az[::b_step],
                blocked_r[::b_step],
                s=6.0,
                color="#991B1B",
                alpha=0.25,
                marker="x",
                linewidths=0.75,
                zorder=3,
            )

        # 4. Overlay reference-epoch visible satellite dots with repelled non-overlapping PRN labels (handles tight urban zeniths)
        if ref_epoch_sats:
            vis_ref = [
                s for s in ref_epoch_sats
                if float(s.get("el_deg", -1.0)) >= cutoff_deg and bool(s.get("visible_real", True))
            ]
            dot_sz = 30 if len(vis_ref) >= 14 else 38
            min_lbl_sep = 8.2 if len(vis_ref) >= 14 else 9.5
            placed_lbl_xy: list[tuple[float, float]] = []
            sorted_ref = sorted(vis_ref, key=lambda x: -float(x.get("el_deg", -1.0)))
            for s in sorted_ref:
                el_v = float(s.get("el_deg", -1.0))
                az_v = float(s.get("az_deg", 0.0)) % 360.0
                prn = str(s.get("prn") or "").strip()
                cname = _infer_constellation(s.get("constellation"), prn)
                active_consts.add(cname)
                col = _CONSTELLATION_COLORS.get(cname, "#2563EB")
                az_r = math.radians(az_v)
                r_v = max(0.0, 90.0 - el_v)
                ax.scatter([az_r], [r_v], s=dot_sz, color=col, edgecolors="#FFFFFF", linewidths=0.85, zorder=6)
                if prn:
                    # Try 6 repelled candidate positions around the dot so crowded urban zenith labels fan out cleanly
                    cand_offsets = [
                        (0.0, -5.0 if r_v > 14.0 else 5.2),
                        (0.0, 5.4 if r_v > 14.0 else -5.0),
                        (14.0, -3.0),
                        (-14.0, -3.0),
                        (20.0, 4.5),
                        (-20.0, 4.5),
                    ]
                    chosen_pos: tuple[float, float] | None = None
                    for daz_d, dr_d in cand_offsets:
                        cand_r = max(3.5, min(86.0, r_v + dr_d))
                        cand_az = math.radians((az_v + daz_d) % 360.0)
                        lx = cand_r * math.sin(cand_az)
                        ly = cand_r * math.cos(cand_az)
                        if all(math.hypot(lx - ox, ly - oy) >= min_lbl_sep for ox, oy in placed_lbl_xy):
                            chosen_pos = (cand_az, cand_r)
                            placed_lbl_xy.append((lx, ly))
                            break
                    if chosen_pos is not None:
                        ax.text(
                            chosen_pos[0],
                            chosen_pos[1],
                            prn,
                            fontsize=6.4 if len(vis_ref) >= 14 else 6.8,
                            fontweight="bold",
                            color="#0F172A",
                            ha="center",
                            va="center",
                            zorder=7,
                            bbox=dict(boxstyle="round,pad=0.12", facecolor="#FFFFFF", edgecolor="#CBD5E1", linewidth=0.35, alpha=0.86),
                        )

        if epoch_label:
            title_txt = (
                f"Tirnice ±60 min  ·  {epoch_label}"
                if lang == "sl"
                else f"Orbital trails ±60 min  ·  {epoch_label}"
            )
            ax.set_title(title_txt, fontsize=8.5, fontweight="bold", color="#1E293B", pad=12)

        # 5. Clean bottom legend showing active constellations + average visible counts + mask/cutoff
        legend_handles: list[Any] = []
        for cname in _CONSTELLATION_ORDER:
            if cname in active_consts or cname in avg_counts:
                cnt_v = avg_counts.get(cname)
                lbl = f"{cname} ({cnt_v:.0f})" if (cnt_v is not None and cnt_v > 0.1) else cname
                legend_handles.append(
                    Line2D([0], [0], color=_CONSTELLATION_COLORS[cname], lw=2.0, marker="o", markersize=5.0, label=lbl)
                )
        legend_handles.append(
            Patch(facecolor="#BE123C", edgecolor="#881337", alpha=0.25, label=("Ovire" if lang == "sl" else "Obstacles"))
        )
        legend_handles.append(
            Line2D(
                [0],
                [0],
                color="#1E40AF",
                lw=1.05,
                linestyle="--",
                label=(f"Kot odseka {cutoff_deg:.0f}°" if lang == "sl" else f"Cutoff {cutoff_deg:.0f}°"),
            )
        )
        ax.legend(
            handles=legend_handles,
            loc="lower center",
            bbox_to_anchor=(0.5, -0.22),
            ncol=3,
            fontsize=7.3,
            frameon=False,
            handlelength=1.6,
            columnspacing=1.0,
        )

        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=150, bbox_inches="tight", facecolor="white")
        plt.close(fig)
        return buf.getvalue()
    except Exception:
        return None


def _render_dop_chart_png(
    timeline_df: Any,
    *,
    best_window: dict[str, Any] | None = None,
    lang: str = "sl",
) -> bytes | None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        if timeline_df is None or getattr(timeline_df, "empty", True):
            return None
        t_lbl = [str(x) for x in timeline_df["time_str"].tolist()]
        x = np.arange(len(t_lbl))
        sats = np.asarray(timeline_df["visible_real"].tolist(), dtype=np.float64)
        pdop = np.asarray(timeline_df["pdop_real"].tolist(), dtype=np.float64)
        pdop = np.where(np.isfinite(pdop) & (pdop <= 20.0), pdop, np.nan)

        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(6.8, 3.6), dpi=150, sharex=True)
        ax1.fill_between(x, 0, sats, color="#1E40AF", alpha=0.18)
        ax1.plot(x, sats, color="#1E40AF", linewidth=1.6, label="Vidni sateliti" if lang == "sl" else "Visible Sats")
        ax1.axhline(4.0, color="#DC2626", linestyle=":", linewidth=1.0)
        ax1.set_ylabel("Sateliti" if lang == "sl" else "Satellites", fontsize=8)
        ax1.grid(color="#E2E8F0", linewidth=0.6)
        ax1.tick_params(labelsize=7.5)

        ax2.plot(x, pdop, color="#0F766E", linewidth=1.7, label="PDOP")
        ax2.axhline(3.0, color="#16A34A", linestyle="--", linewidth=0.9)
        ax2.axhline(6.0, color="#DC2626", linestyle="--", linewidth=0.9)
        ax2.set_ylabel("PDOP", fontsize=8)
        ax2.set_ylim(0, max(6.5, float(np.nanmax(pdop)) + 0.8) if np.any(np.isfinite(pdop)) else 8.0)
        ax2.grid(color="#E2E8F0", linewidth=0.6)
        ax2.tick_params(labelsize=7.5)

        if isinstance(best_window, dict) and best_window.get("start_idx") is not None and best_window.get("end_idx") is not None:
            x0 = float(best_window["start_idx"])
            x1 = float(best_window["end_idx"])
            for ax in (ax1, ax2):
                ax.axvspan(x0, x1, color="#22C55E", alpha=0.18)

        step_t = max(1, len(x) // 8)
        ticks = x[::step_t]
        ax2.set_xticks(ticks)
        ax2.set_xticklabels([t_lbl[i] for i in ticks], fontsize=7.5)
        ax2.set_xlabel("Čas dneva" if lang == "sl" else "Time of Day", fontsize=8)

        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=150, bbox_inches="tight", facecolor="white")
        plt.close(fig)
        return buf.getvalue()
    except Exception:
        return None


def _render_cn0_elev_png(elev_df: Any, *, lang: str = "sl") -> bytes | None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        if elev_df is None or getattr(elev_df, "empty", True):
            return None
        x = elev_df["el_center_deg"].to_numpy(dtype=np.float64)
        y = elev_df["mean_cn0"].to_numpy(dtype=np.float64)
        fig, ax = plt.subplots(figsize=(5.6, 2.5), dpi=150)
        ax.plot(x, y, marker="o", markersize=4, color="#1E40AF", linewidth=1.8, label="Povp. C/N0" if lang == "sl" else "Mean C/N0")
        ax.axhline(32.0, color="#DC2626", linestyle="--", linewidth=1.0, label="Prag 32 dB-Hz" if lang == "sl" else "32 dB-Hz threshold")
        ax.set_xlabel("Elevacija [°]" if lang == "sl" else "Elevation [°]", fontsize=8)
        ax.set_ylabel("C/N0 [dB-Hz]", fontsize=8)
        ax.set_xlim(0, 90)
        ax.set_ylim(20, 54)
        ax.grid(color="#E2E8F0", linewidth=0.6)
        ax.legend(fontsize=7.5, frameon=False)
        ax.tick_params(labelsize=7.5)
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=150, bbox_inches="tight", facecolor="white")
        plt.close(fig)
        return buf.getvalue()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Custom A4 FPDF2 Document Class
# ---------------------------------------------------------------------------
class _GeodeticPDF(FPDF):
    def __init__(self, *, project_title: str, generated_str: str, lang: str = "sl") -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.project_title = _clean_txt(project_title)
        self.generated_str = _clean_txt(generated_str)
        self.lang = lang
        self.font_family_name = "Helvetica"

        reg_f, bold_f = _find_dejavu_fonts()
        if reg_f:
            self.add_font("DejaVu", "", reg_f)
            self.add_font("DejaVu", "B", bold_f or reg_f)
            self.font_family_name = "DejaVu"

        self.set_margins(14, 16, 14)
        self.set_auto_page_break(auto=True, margin=16)
        self.alias_nb_pages()

    def header(self) -> None:
        if self.page_no() == 1:
            return
        self.set_y(7)
        self.set_font(self.font_family_name, "B", 8)
        self.set_text_color(*_SLATE)
        hdr_left = (
            "GeoSat Plan — Geodetski elaborat GNSS izmere"
            if self.lang == "sl"
            else "GeoSat Plan — GNSS Geodetic Technical Report"
        )
        self.cell(105, 5, _clean_txt(hdr_left), align="L")
        self.set_font(self.font_family_name, "", 8)
        self.cell(77, 5, _clean_txt(self.project_title[:48]), align="R", new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(*_BORDER)
        self.line(14, 13, 196, 13)
        self.set_y(16)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_draw_color(*_BORDER)
        self.line(14, self.get_y() - 1, 196, self.get_y() - 1)
        self.set_font(self.font_family_name, "", 7.5)
        self.set_text_color(*_SLATE)
        self.cell(68, 5, f"{self.generated_str}", align="L")
        self.cell(66, 5, "D96/TM (EPSG:3794) & WGS84", align="C")
        pg_lbl = f"Stran {self.page_no()} / {{nb}}" if self.lang == "sl" else f"Page {self.page_no()} / {{nb}}"
        self.cell(48, 5, pg_lbl, align="R")

    def add_section_title(self, num: int, title: str) -> None:
        if self.get_y() > 255:
            self.add_page()
        self.ln(3)
        self.set_font(self.font_family_name, "B", 11.5)
        self.set_text_color(*_ACCENT)
        self.cell(0, 7, _clean_txt(f"{num}. {title}"), new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(*_ACCENT)
        self.set_line_width(0.4)
        self.line(14, self.get_y(), 196, self.get_y())
        self.set_line_width(0.2)
        self.ln(2.5)
        self.set_text_color(*_NAVY)

    def add_kpi_row(self, items: Sequence[tuple[str, str, str]]) -> None:
        if not items:
            return
        if self.get_y() > 258:
            self.add_page()
        n_c = len(items)
        gap = 3.0
        total_w = 182.0
        card_w = (total_w - gap * (n_c - 1)) / n_c
        card_h = 17.5
        y0 = self.get_y()
        x0 = 14.0

        for idx, (lbl, val, sub) in enumerate(items):
            cx = x0 + idx * (card_w + gap)
            self.set_fill_color(*_LIGHT_BG)
            self.set_draw_color(*_BORDER)
            self.rect(cx, y0, card_w, card_h, style="DF")

            self.set_xy(cx + 2, y0 + 1.5)
            self.set_font(self.font_family_name, "", 7)
            self.set_text_color(*_SLATE)
            self.cell(card_w - 4, 3.8, _clean_txt(lbl)[:30], align="L")

            self.set_xy(cx + 2, y0 + 6.0)
            self.set_font(self.font_family_name, "B", 10.5)
            self.set_text_color(*_NAVY)
            self.cell(card_w - 4, 5.2, _clean_txt(val)[:26], align="L")

            self.set_xy(cx + 2, y0 + 12.0)
            self.set_font(self.font_family_name, "", 7)
            self.set_text_color(*_SLATE)
            self.cell(card_w - 4, 4.0, _clean_txt(sub)[:34], align="L")

        self.set_y(y0 + card_h + 3.0)
        self.set_text_color(*_NAVY)

    def add_callout(self, text: str, tone: str = "info") -> None:
        if self.get_y() > 260:
            self.add_page()
        tones = {
            "ok": ((240, 253, 244), (22, 163, 74)),
            "warn": ((255, 251, 235), (217, 119, 6)),
            "err": ((254, 242, 242), (220, 38, 38)),
            "info": ((241, 245, 249), (30, 64, 175)),
        }
        fill_c, bar_c = tones.get(tone, tones["info"])
        self.set_font(self.font_family_name, "", 8.5)
        self.set_text_color(*_NAVY)
        y_start = self.get_y()
        self.set_fill_color(*fill_c)
        self.set_x(16.5)
        self.multi_cell(179.5, 4.8, _clean_txt(text), fill=True)
        y_end = self.get_y()
        self.set_fill_color(*bar_c)
        self.rect(14.0, y_start, 2.2, max(4.8, y_end - y_start), style="F")
        self.ln(2.5)

    def add_styled_table(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[Any]],
        col_widths: Sequence[float] | None = None,
        highlight_row_idx: int | None = None,
    ) -> None:
        if not headers or not rows:
            return
        n_cols = len(headers)
        widths = list(col_widths) if (col_widths and len(col_widths) == n_cols) else [182.0 / n_cols] * n_cols
        scale = 182.0 / sum(widths)
        widths = [w * scale for w in widths]

        def _draw_header() -> None:
            self.set_fill_color(*_NAVY)
            self.set_text_color(*_WHITE)
            self.set_font(self.font_family_name, "B", 8)
            for h_txt, w in zip(headers, widths):
                self.cell(w, 6.2, _clean_txt(h_txt)[:28], border=1, align="C", fill=True)
            self.ln()
            self.set_text_color(*_NAVY)

        if self.get_y() > 258:
            self.add_page()
        _draw_header()

        for r_i, row in enumerate(rows):
            if self.get_y() > 272:
                self.add_page()
                _draw_header()
            is_hi = (highlight_row_idx is not None) and (r_i == highlight_row_idx)
            if is_hi:
                self.set_fill_color(220, 252, 231)
                self.set_font(self.font_family_name, "B", 8)
            else:
                self.set_fill_color(*(_LIGHT_BG if r_i % 2 == 1 else _WHITE))
                self.set_font(self.font_family_name, "", 8)
            self.set_draw_color(*_BORDER)
            for c_i, (cell_v, w) in enumerate(zip(row, widths)):
                al = "L" if c_i == 0 else "C"
                self.cell(w, 5.6, _clean_txt(cell_v)[:34], border=1, align=al, fill=True)
            self.ln()
        self.ln(2.5)

    def add_chart_image(self, png_bytes: bytes | None, caption: str, width_mm: float = 158.0) -> None:
        if not png_bytes:
            return
        if self.get_y() > 195:
            self.add_page()
        x_pos = 14.0 + (182.0 - width_mm) * 0.5
        self.image(io.BytesIO(png_bytes), x=x_pos, w=width_mm)
        self.ln(1.2)
        self.set_font(self.font_family_name, "", 7.8)
        self.set_text_color(*_SLATE)
        self.multi_cell(0, 4.2, _clean_txt(caption), align="C")
        self.set_text_color(*_NAVY)
        self.ln(2.5)


# ---------------------------------------------------------------------------
# Main Public Builder: build_gnss_pdf_elaborat
# ---------------------------------------------------------------------------
def build_gnss_pdf_elaborat(
    context: dict[str, Any],
    selected_sections: Sequence[str] | None = None,
    *,
    lang: str = "sl",
) -> bytes:
    """Build a dynamic, publication-quality A4 PDF Geodetic Elaborat from active session data."""
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    gnss_res = context.get("gnss_res") if isinstance(context.get("gnss_res"), dict) else None
    rinex_val = context.get("rinex_val") if isinstance(context.get("rinex_val"), dict) else None
    fc = context.get("field_conditions") if isinstance(context.get("field_conditions"), dict) else None
    opt_w = context.get("optimal_windows") if isinstance(context.get("optimal_windows"), dict) else None
    sens = context.get("cutoff_sensitivity") if isinstance(context.get("cutoff_sensitivity"), dict) else None
    bench = [b for b in (context.get("benchmark_records") or []) if isinstance(b, dict)]
    net = context.get("network_res") if isinstance(context.get("network_res"), dict) else None

    rmeta = (rinex_val.get("rinex_meta") or {}) if rinex_val else {}
    g_sum = (gnss_res.get("summary") or {}) if gnss_res else {}

    project_name = str(
        context.get("project_name")
        or context.get("location_name")
        or rmeta.get("marker_name")
        or "GNSS stojišče – GeoSat Plan"
    ).strip()
    author_name = str(context.get("author") or "").strip()

    lat = rmeta.get("lat") if rmeta.get("lat") is not None else (gnss_res.get("lat") if gnss_res else context.get("lat"))
    lon = rmeta.get("lon") if rmeta.get("lon") is not None else (gnss_res.get("lon") if gnss_res else context.get("lon"))
    e_d96 = rmeta.get("e_d96") if rmeta.get("e_d96") is not None else (gnss_res.get("e_3794") if gnss_res else context.get("e_3794"))
    n_d96 = rmeta.get("n_d96") if rmeta.get("n_d96") is not None else (gnss_res.get("n_3794") if gnss_res else context.get("n_3794"))
    h_m = g_sum.get("station_elev_m") if g_sum.get("station_elev_m") is not None else rmeta.get("h_ell")
    plan_date = str(gnss_res.get("plan_date") if gnss_res else (context.get("plan_date") or now_str[:10]))
    cutoff_deg = float(
        rinex_val.get("elev_mask_deg")
        if (rinex_val and rinex_val.get("elev_mask_deg") is not None)
        else (gnss_res.get("cutoff_deg", 10.0) if gnss_res else context.get("cutoff_deg", 10.0))
    )
    consts = ", ".join(gnss_res.get("constellations") or ["GPS", "GLONASS", "Galileo", "BeiDou"]) if gnss_res else "GPS, GLONASS, Galileo, BeiDou"

    avail_ids = [s["id"] for s in detect_available_pdf_sections(context)]
    if selected_sections is None:
        active_ids = avail_ids
    else:
        sel_set = set(selected_sections) | {"meta"}
        active_ids = [sid for sid in avail_ids if sid in sel_set]

    pdf = _GeodeticPDF(project_title=project_name, generated_str=now_str, lang=lang)
    pdf.add_page()

    # --- Title Banner (Page 1) ---
    pdf.set_fill_color(*_NAVY)
    pdf.rect(14, 14, 182, 24, style="F")
    pdf.set_xy(18, 17.5)
    pdf.set_font(pdf.font_family_name, "B", 15)
    pdf.set_text_color(*_WHITE)
    main_title = "Geodetski elaborat GNSS izmere" if lang == "sl" else "GNSS Geodetic Survey Technical Report"
    pdf.cell(174, 7.5, _clean_txt(main_title), new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(18)
    pdf.set_font(pdf.font_family_name, "", 9.5)
    pdf.set_text_color(203, 213, 225)
    sub_line = f"GeoSat Plan  |  {project_name}" + (f"  |  {author_name}" if author_name else "")
    pdf.cell(174, 6.0, _clean_txt(sub_line)[:92], new_x="LMARGIN", new_y="NEXT")
    pdf.set_y(41)
    pdf.set_text_color(*_NAVY)

    sec_num = 0
    conclusions: list[str] = []

    # 1. META (Always included)
    sec_num += 1
    pdf.add_section_title(sec_num, "Osnovni podatki in koordinate stojišča" if lang == "sl" else "Station Metadata & Coordinates")
    obs_src = "3D satelitski / LiDAR model"
    if gnss_res:
        pm = str(gnss_res.get("photo_analysis_mode") or "none")
        if pm == "photo_only":
            obs_src = "Terenska 360° / AR fotografija neba"
        elif pm == "fused":
            obs_src = "Združeno (terenska fotografija + 3D model)"
        elif gnss_res.get("lidar_active"):
            obs_src = "GURS / ARSO LiDAR (2 m nDSM) + OSM"
        else:
            obs_src = "OSM stavbe + Meta/WRI 1 m + Copernicus DEM"

    meta_rows = [
        ["Projekt / stojišče" if lang == "sl" else "Project / Station", project_name],
        ["Datum izmere / generiranja" if lang == "sl" else "Survey / Report Date", f"{plan_date}  ({now_str})"],
        ["D96/TM (EPSG:3794)", f"E = {_fmt_num(e_d96, '{:.2f}')} m,  N = {_fmt_num(n_d96, '{:.2f}')} m,  H = {_fmt_num(h_m, '{:.1f}')} m"],
        ["WGS84 (EPSG:4326)", f"φ = {_fmt_num(lat, '{:.6f}')}°,  λ = {_fmt_num(lon, '{:.6f}')}°"],
        ["Konstelacije in kot odseka" if lang == "sl" else "Constellations & Cutoff", f"{consts}  |  {'Kot odseka' if lang == 'sl' else 'Cutoff'} = {cutoff_deg:.0f}°"],
        ["Vir modela ovir" if lang == "sl" else "Obstacle Model Source", obs_src],
    ]
    if author_name:
        meta_rows.insert(1, ["Avtor / uporabnik" if lang == "sl" else "Author / User", author_name])
    pdf.add_styled_table(
        ["Parameter", "Vrednost" if lang == "sl" else "Value"],
        meta_rows,
        col_widths=[56, 126],
    )

    # 2. FIELD CONDITIONS (SIGNAL, NOAA Kp, Open-Meteo, Go/No-Go)
    if "field_conditions" in active_ids and fc:
        sec_num += 1
        pdf.add_section_title(sec_num, "Terenski pogoji: mreža SIGNAL, ionosfera (Kp) in vreme" if lang == "sl" else "Field Conditions: SIGNAL Network, Ionosphere (Kp) & Weather")
        sig = fc.get("signal") or {}
        near = sig.get("nearest") or {}
        noaa = fc.get("noaa") or {}
        wx = fc.get("weather") or {}
        rd = fc.get("readiness") or {}

        st_code = str(rd.get("status") or "GO")
        tone = "ok" if st_code == "GO" else ("warn" if st_code == "CAUTION" else "err")
        banner = str(rd.get("banner_sl" if lang == "sl" else "banner_en") or st_code)
        reasons = "; ".join(str(r) for r in (rd.get("reasons_sl" if lang == "sl" else "reasons_en") or []))
        pdf.add_callout(f"{banner}: {reasons}", tone=tone)
        conclusions.append(f"Terenska pripravljenost: {_clean_txt(banner)} (najbližja postaja SIGNAL: {near.get('name', '—')}, {_fmt_num(near.get('distance_km'), '{:.1f}')} km).")

        kp_s = f"Kp {_fmt_num(noaa.get('current_kp'), '{:.1f}')} ({noaa.get('noaa_scale', 'G0')})" if noaa.get("ok") else "N/A"
        wx_s = f"{_fmt_num(wx.get('temp_min_c'), '{:.0f}')}..{_fmt_num(wx.get('temp_max_c'), '{:.0f}')} °C" if wx.get("ok") else "N/A"
        wx_sub = f"{_fmt_num(wx.get('precip_mm'), '{:.1f}')} mm | {_fmt_num(wx.get('wind_max_kmh'), '{:.0f}')} km/h" if wx.get("ok") else "—"
        pdf.add_kpi_row(
            [
                ("Najbližja SIGNAL", f"{near.get('name', '—')} ({_fmt_num(near.get('distance_km'), '{:.1f}')} km)", f"Az {_fmt_num(near.get('azimuth_deg'), '{:.0f}')}° ({near.get('code', '')})"),
                ("Ionosfera (Kp)", kp_s, str(noaa.get("status_label_sl" if lang == "sl" else "status_label_en") or "")),
                ("A priori RTK VRS", f"±{_fmt_num(rd.get('sigma_hz_vrs_mm'), '{:.0f}')} / ±{_fmt_num(rd.get('sigma_v_vrs_mm'), '{:.0f}')} mm", f"Statično ≥ {rd.get('min_static_min', '—')} min"),
                ("Vreme (Open-Meteo)", wx_s, wx_sub),
            ]
        )
        sig_list = sig.get("stations") or []
        if sig_list:
            pdf.add_styled_table(
                ["Postaja SIGNAL", "Koda", "Razdalja [km]", "Azimut [°]"],
                [[s.get("name"), s.get("code"), _fmt_num(s.get("distance_km"), "{:.2f}"), _fmt_num(s.get("azimuth_deg"), "{:.1f}")] for s in sig_list],
                col_widths=[68, 30, 42, 42],
            )

    # 3. OBSTACLES & POLAR SKYPLOT
    if "obstacles_skyplot" in active_ids:
        sec_num += 1
        pdf.add_section_title(sec_num, "3D ovire, odprtost neba (SVF) in polarni Skyplot" if lang == "sl" else "3D Obstacles, Sky View Factor (SVF) & Polar Skyplot")
        hor_m = None
        if gnss_res:
            if gnss_res.get("combined_phys_mask") is not None:
                hor_m = gnss_res.get("combined_phys_mask")
            elif gnss_res.get("total_mask_deg") is not None:
                hor_m = gnss_res.get("total_mask_deg")
        if hor_m is None and rinex_val:
            hor_m = rinex_val.get("horizon_mask_deg")
        hor_np = np.asarray(hor_m, dtype=np.float64) if hor_m is not None else np.zeros(72)
        svf_v = g_sum.get("svf_pct")
        if svf_v is None and hor_np.size > 0:
            svf_v = float(np.mean(np.cos(np.deg2rad(np.clip(hor_np, 0.0, 90.0))) ** 2) * 100.0)
        mean_ob = float(np.mean(hor_np)) if hor_np.size > 0 else 0.0
        max_ob = float(np.max(hor_np)) if hor_np.size > 0 else 0.0
        pdf.add_kpi_row(
            [
                ("Sky View Factor (SVF)", f"{_fmt_num(svf_v, '{:.1f}')} %", f"Zastiranje: {_fmt_num(100.0 - float(svf_v or 0.0), '{:.1f}')} %"),
                ("Povp. višina ovir", f"{mean_ob:.1f}°", "360° obzorje"),
                ("Maks. višina ovir", f"{max_ob:.1f}°", f"{'Kot odseka' if lang == 'sl' else 'Cutoff'}: {cutoff_deg:.0f}°"),
                ("Vir maske ovir", obs_src[:22], "3D horizont"),
            ]
        )
        # Extract constellation averages from timeline_df (if available) + full epoch_sat_states for clean orbital arcs
        const_avgs: dict[str, float] = {}
        if gnss_res and gnss_res.get("timeline_df") is not None and not getattr(gnss_res["timeline_df"], "empty", True):
            _tl = gnss_res["timeline_df"]
            for cname in _CONSTELLATION_ORDER:
                col_k = f"vis_{cname}"
                if col_k in _tl.columns:
                    v_m = float(_tl[col_k].mean())
                    if v_m > 0.05:
                        const_avgs[cname] = v_m

        ep_states_in = gnss_res.get("epoch_sat_states") if (gnss_res and gnss_res.get("epoch_sat_states")) else None
        ref_ep_idx: int | None = None
        ep_label_str: str | None = None
        if ep_states_in:
            n_ep_tot = len(ep_states_in)
            ref_ep_idx = n_ep_tot // 2
            _tl_ref = gnss_res.get("timeline_df") if gnss_res else None
            _win_list = (opt_w.get("windows") or []) if isinstance(opt_w, dict) else []
            if _win_list and isinstance(_win_list[0], dict):
                w0 = _win_list[0]
                if w0.get("start_idx") is not None and w0.get("end_idx") is not None:
                    ref_ep_idx = max(0, min(n_ep_tot - 1, (int(w0["start_idx"]) + int(w0["end_idx"])) // 2))
                elif _tl_ref is not None and not getattr(_tl_ref, "empty", True) and "time_local" in _tl_ref.columns and w0.get("start_local"):
                    try:
                        _t_strs = [str(v) for v in _tl_ref["time_local"].tolist()]
                        _s_str = str(w0.get("start_local"))[:5]
                        _e_str = str(w0.get("end_local") or _s_str)[:5]
                        _s_i = next((i for i, ts in enumerate(_t_strs) if _s_str in ts), None)
                        _e_i = next((i for i, ts in enumerate(_t_strs) if _e_str in ts), None)
                        if _s_i is not None:
                            ref_ep_idx = max(0, min(n_ep_tot - 1, (_s_i + (_e_i if _e_i is not None else _s_i)) // 2))
                    except Exception:
                        pass
                w_span = f"{w0.get('start_local', '')}–{w0.get('end_local', '')}".strip("–")
                if w_span:
                    ep_label_str = (f"Opt. okno #1 ({w_span})" if lang == "sl" else f"Best window #1 ({w_span})")
            if not ep_label_str and _tl_ref is not None and not getattr(_tl_ref, "empty", True) and ref_ep_idx < len(_tl_ref):
                for _tcol in ("time_local", "time_utc", "time"):
                    if _tcol in _tl_ref.columns:
                        _tv = str(_tl_ref.iloc[ref_ep_idx][_tcol])
                        ep_label_str = (f"Epoha {_tv}" if lang == "sl" else f"Epoch {_tv}")
                        break

        sat_pts: list[dict[str, Any]] = []
        if not ep_states_in and rinex_val and rinex_val.get("records"):
            recs_s = rinex_val["records"]
            step_r = max(1, len(recs_s) // 400)
            for r in recs_s[::step_r]:
                sat_pts.append(
                    {
                        "prn": r.get("prn", ""),
                        "constellation": r.get("constellation", ""),
                        "az_deg": r["az_deg"],
                        "el_deg": r["el_deg"],
                        "visible_real": r.get("state") in ("TP", "FN"),
                    }
                )

        sky_png = _render_skyplot_png(
            hor_np,
            cutoff_deg=cutoff_deg,
            epoch_sat_states=ep_states_in,
            sat_tracks=sat_pts if not ep_states_in else None,
            constellation_avg_counts=const_avgs or None,
            ref_epoch_idx=ref_ep_idx,
            epoch_label=ep_label_str,
            lang=lang,
        )
        pdf.add_chart_image(
            sky_png,
            "Slika: Polarni Skyplot s 360° masko ovir, kotom odseka in satelitskimi tirnicami (±60 min) z oznakami PRN."
            if lang == "sl"
            else "Figure: Polar Skyplot with 360° obstacle mask, cutoff ring, and ±60 min constellation tracks with PRN labels.",
            width_mm=124.0,
        )
        if svf_v is not None:
            if float(svf_v) >= 80.0:
                conclusions.append(f"Visoka odprtost neba (SVF = {float(svf_v):.1f} %) omogoča zanesljivo RTK/VRS ali statično izmero.")
            elif float(svf_v) >= 60.0:
                conclusions.append(f"Zmerno zastiranje neba (SVF = {float(svf_v):.1f} %, maks. ovira {max_ob:.0f}°): priporočeno daljše opazovanje ali izbor optimalnega okna.")
            else:
                conclusions.append(f"Močno zastiranje neba (SVF = {float(svf_v):.1f} %): priporočena ekscentrična GNSS + tahimetrična navezava.")

    # 4. 24h DOP & TOP 3 OPTIMAL WINDOWS
    if "dop_windows" in active_ids and gnss_res:
        sec_num += 1
        pdf.add_section_title(sec_num, "24-urna GNSS geometrija (DOP) in Top 3 optimalni termini" if lang == "sl" else "24h GNSS Geometry (DOP) & Top 3 Optimal Survey Windows")
        tl_df = gnss_res["timeline_df"]
        pdop_s = tl_df["pdop_real"].dropna()
        pdop_le3 = round(100.0 * float((pdop_s <= 3.0).mean()), 1) if len(pdop_s) else 0.0
        max_pd = float(pdop_s.max()) if len(pdop_s) else None
        pdf.add_kpi_row(
            [
                ("Povp. 24h PDOP", _fmt_num(g_sum.get("mean_pdop_real"), "{:.2f}"), f"Min: {_fmt_num(g_sum.get('min_pdop_real'), '{:.2f}')}"),
                ("Maks. 24h PDOP", _fmt_num(max_pd, "{:.2f}"), "V 24-urnem oknu"),
                ("Povp. vidni sateliti", _fmt_num(g_sum.get("avg_vis_real"), "{:.1f}"), f"Odprto nebo: {_fmt_num(g_sum.get('avg_vis_open'), '{:.1f}')}"),
                ("Delež PDOP ≤ 3", f"{pdop_le3:.1f} %", "Zanesljiva geometrija"),
            ]
        )
        best_w = (opt_w.get("windows")[0]) if (opt_w and opt_w.get("ok") and opt_w.get("windows")) else None
        dop_png = _render_dop_chart_png(tl_df, best_window=best_w, lang=lang)
        pdf.add_chart_image(
            dop_png,
            "Slika: 24-urni potek števila vidnih satelitov in PDOP (zeleni pas = #1 optimalni termin)." if lang == "sl" else "Figure: 24h visible satellites and PDOP (green band = #1 optimal window).",
            width_mm=166.0,
        )
        if opt_w and opt_w.get("ok") and opt_w.get("windows"):
            w_rows = [
                [
                    f"#{w.get('rank', 1)}",
                    f"{w.get('start_time')} – {w.get('end_time')}",
                    f"{w.get('score_0_100', '—')}/100",
                    f"{_fmt_num(w.get('mean_pdop'), '{:.2f}')} / {_fmt_num(w.get('max_pdop'), '{:.2f}')}",
                    f"{w.get('min_sats', '—')} / {_fmt_num(w.get('mean_sats'), '{:.1f}')}",
                ]
                for w in opt_w["windows"]
            ]
            pdf.add_styled_table(
                ["Rang", f"Termin ({opt_w.get('duration_min', 60)} min)", "Ocena", "PDOP (povp./maks.)", "Sat. (min/povp.)"],
                w_rows,
                col_widths=[18, 46, 30, 44, 44],
                highlight_row_idx=0,
            )
            w1 = opt_w["windows"][0]
            conclusions.append(f"Najboljši predlagani termin izmere: {w1['start_time']}–{w1['end_time']} (ocena {w1['score_0_100']}/100, povp. PDOP = {_fmt_num(w1.get('mean_pdop'), '{:.2f}')}).")
            av = opt_w.get("avoid_intervals" if lang == "sl" else "avoid_intervals_en") or []
            if av:
                pdf.add_callout(("Izognite se terminom s slabšo geometrijo: " if lang == "sl" else "Avoid poor geometry intervals: ") + ", ".join(av[:6]), tone="warn")

    # 5. EMPIRICAL RINEX VALIDATION
    if "rinex_validation" in active_ids and rinex_val:
        sec_num += 1
        pdf.add_section_title(sec_num, "Empirična validacija napovedi proti dejanskim RINEX meritvam" if lang == "sl" else "Empirical Validation Against Actual RINEX Observations")
        ov = rinex_val["overall"]
        pdf.add_kpi_row(
            [
                ("Skupna točnost", f"{_fmt_num(ov.get('accuracy_pct'), '{:.1f}')} %", f"N = {ov.get('total', 0):,}"),
                ("F1 mera", f"{_fmt_num(ov.get('f1_pct'), '{:.1f}')} %", f"P={_fmt_num(ov.get('precision_pct'), '{:.1f}')}% / R={_fmt_num(ov.get('recall_pct'), '{:.1f}')}%"),
                ("Matrika zmede", f"TP {ov.get('tp', 0)} / TN {ov.get('tn', 0)}", f"FP {ov.get('fp', 0)} / FN {ov.get('fn', 0)}"),
                ("Sateliti / PDOP", f"RMSE {_fmt_num(rinex_val.get('count_rmse'), '{:.2f}')}", f"RINEX PDOP {_fmt_num(rinex_val.get('mean_rinex_pdop'), '{:.2f}')}"),
            ]
        )
        pc = rinex_val.get("per_constellation") or {}
        if pc:
            pc_rows = [
                [
                    ck,
                    d.get("tp", 0),
                    d.get("tn", 0),
                    d.get("fp", 0),
                    d.get("fn", 0),
                    "Ni v SP3" if d.get("missing_in_sp3") else _fmt_num(d.get("accuracy_pct"), "{:.1f}"),
                    "Ni v SP3" if d.get("missing_in_sp3") else _fmt_num(d.get("f1_pct"), "{:.1f}"),
                ]
                for ck, d in pc.items()
            ]
            pdf.add_styled_table(
                ["Konstelacija", "TP", "TN", "FP", "FN", "Točnost [%]", "F1 [%]"],
                pc_rows,
                col_widths=[36, 22, 22, 22, 22, 29, 29],
            )
        conclusions.append(f"Empirična validacija RINEX je dosegla točnost {_fmt_num(ov.get('accuracy_pct'), '{:.1f}')} % in F1 = {_fmt_num(ov.get('f1_pct'), '{:.1f}')} % (RMSE št. satelitov = {_fmt_num(rinex_val.get('count_rmse'), '{:.2f}')}).")

    # 6. RINEX C/N0 SIGNAL STRENGTH
    if "rinex_cn0" in active_ids and rinex_val:
        sec_num += 1
        pdf.add_section_title(sec_num, "Analiza jakosti GNSS signala (C/N0 / SNR)" if lang == "sl" else "GNSS Signal Strength Analysis (C/N0 / SNR)")
        cn0 = rinex_val["cn0_analysis"]
        zm = cn0.get("zones") or {}
        pdf.add_kpi_row(
            [
                ("C/N0 prosto nebo", f"{_fmt_num((zm.get('clear_sky') or {}).get('mean_cn0'), '{:.1f}')} dB-Hz", f"n = {(zm.get('clear_sky') or {}).get('count', 0)}"),
                ("Slabljenje ob robu", f"-{_fmt_num(cn0.get('attenuation_edge_db'), '{:.1f}')} dB", f"Rob: {_fmt_num((zm.get('edge_diffraction') or {}).get('mean_cn0'), '{:.1f}')} dB-Hz"),
                ("C/N0 za ovirami", f"{_fmt_num((zm.get('behind_obstacle') or {}).get('mean_cn0'), '{:.1f}')} dB-Hz", f"Δ = -{_fmt_num(cn0.get('attenuation_behind_db'), '{:.1f}')} dB"),
                ("Šibki < 32 dB-Hz", f"{_fmt_num(cn0.get('weak_signal_pct'), '{:.1f}')} %", f"Močni ≥42: {_fmt_num(cn0.get('strong_signal_pct'), '{:.1f}')}%"),
            ]
        )
        cn0_cdf = cn0.get("constellation_df")
        if cn0_cdf is not None and not getattr(cn0_cdf, "empty", True):
            pdf.add_styled_table(
                list(cn0_cdf.columns),
                [[row[c] for c in cn0_cdf.columns] for _, row in cn0_cdf.iterrows()],
            )
        cn0_png = _render_cn0_elev_png(cn0.get("elevation_profile_df"), lang=lang)
        pdf.add_chart_image(
            cn0_png,
            "Slika: Profil povprečne jakosti signala C/N0 v odvisnosti od elevacijskega kota (0°–90°)." if lang == "sl" else "Figure: Mean C/N0 signal strength profile vs. elevation angle (0°–90°).",
            width_mm=142.0,
        )

    # 7. RINEX MP1 MULTIPATH
    if "rinex_mp1" in active_ids and rinex_val:
        sec_num += 1
        pdf.add_section_title(sec_num, "Dvofrekvenčna analiza kodne večpotnosti (Multipath MP1)" if lang == "sl" else "Dual-Frequency Code Multipath Analysis (MP1)")
        mp1 = rinex_val["multipath_analysis"]
        pdf.add_kpi_row(
            [
                ("MP1 RMS skupno", f"{_fmt_num(mp1.get('mp1_rms_all_m'), '{:.2f}')} m", f"P95 = {_fmt_num(mp1.get('mp1_p95_m'), '{:.2f}')} m"),
                ("MP1 prosto nebo", f"{_fmt_num(mp1.get('mp1_rms_clear_m'), '{:.2f}')} m", "Nizka večpotnost"),
                ("MP1 ob/za ovirami", f"{_fmt_num(mp1.get('mp1_rms_obstacle_m'), '{:.2f}')} m", f"Rob: {_fmt_num(mp1.get('mp1_rms_edge_m'), '{:.2f}')} m"),
                ("Visoka > 0,5 m", f"{_fmt_num(mp1.get('high_mp_pct'), '{:.1f}')} %", f"n = {mp1.get('count', 0)}"),
            ]
        )
        mp_cdf = mp1.get("constellation_df")
        if mp_cdf is not None and not getattr(mp_cdf, "empty", True):
            pdf.add_styled_table(
                list(mp_cdf.columns),
                [[row[c] for c in mp_cdf.columns] for _, row in mp_cdf.iterrows()],
            )
        conclusions.append(f"Kodna večpotnost MP1 znaša {_fmt_num(mp1.get('mp1_rms_clear_m'), '{:.2f}')} m na prostem nebu in {_fmt_num(mp1.get('mp1_rms_obstacle_m'), '{:.2f}')} m ob/za ovirami ({_fmt_num(mp1.get('high_mp_pct'), '{:.1f}')} % opazovanj > 0,5 m).")

    # 8. CUTOFF SENSITIVITY (5°–30°)
    if "cutoff_sensitivity" in active_ids and sens:
        sec_num += 1
        pdf.add_section_title(sec_num, "Analiza občutljivosti kota odseka (5°–30°)" if lang == "sl" else "Elevation Cutoff Sensitivity Analysis (5°–30°)")
        s_rec = sens.get("recommended_cutoff_deg")
        pdf.add_callout(str(sens.get("reason_sl" if lang == "sl" else "reason_en") or ""), tone="ok")
        s_rows = sens.get("rows") or []
        hi_idx = next((i for i, r in enumerate(s_rows) if s_rec is not None and r.get("cutoff_deg") == s_rec), None)
        cut_hdr = "Kot odseka [°]" if lang == "sl" else "Cutoff [°]"
        if sens.get("has_cn0"):
            pdf.add_styled_table(
                [cut_hdr, "Točnost [%]", "F1 [%]", "Povp. sat.", "PDOP", "C/N0 [dB-Hz]", "Šibki <32 [%]"],
                [[f"{r['cutoff_deg']}°", _fmt_num(r["accuracy_pct"], "{:.1f}"), _fmt_num(r["f1_pct"], "{:.1f}"), _fmt_num(r["mean_sats"], "{:.1f}"), _fmt_num(r["mean_pdop"], "{:.2f}"), _fmt_num(r["mean_cn0_dbhz"], "{:.1f}"), _fmt_num(r["weak_cn0_pct"], "{:.1f}")] for r in s_rows],
                highlight_row_idx=hi_idx,
            )
        else:
            pdf.add_styled_table(
                [cut_hdr, "Točnost [%]", "F1 [%]", "Povp. sat.", "Izpad <4 [%]", "PDOP"],
                [[f"{r['cutoff_deg']}°", _fmt_num(r["accuracy_pct"], "{:.1f}"), _fmt_num(r["f1_pct"], "{:.1f}"), _fmt_num(r["mean_sats"], "{:.1f}"), _fmt_num(r["outage_pct"], "{:.1f}"), _fmt_num(r["mean_pdop"], "{:.2f}")] for r in s_rows],
                highlight_row_idx=hi_idx,
            )

    # 9. MULTI-STATION BENCHMARK
    if "benchmark" in active_ids and bench:
        sec_num += 1
        pdf.add_section_title(sec_num, "Primerjalna analiza več stojišč" if lang == "sl" else "Multi-Station Comparative Benchmark")
        b_rows = [
            [
                r.get("label", "—"),
                _fmt_num(r.get("svf_pct"), "{:.1f}"),
                _fmt_num(r.get("mean_pdop"), "{:.2f}"),
                _fmt_num(r.get("f1_pct"), "{:.1f}"),
                _fmt_num(r.get("mean_cn0_clear_db"), "{:.1f}"),
                _fmt_num(r.get("mp1_rms_all_m"), "{:.2f}"),
            ]
            for r in bench
        ]
        pdf.add_styled_table(
            ["Stojišče", "SVF [%]", "PDOP", "F1 [%]", "C/N0 [dB-Hz]", "MP1 RMS [m]"],
            b_rows,
            col_widths=[52, 24, 24, 24, 30, 28],
        )

    # 10. Qxx GEODETIC NETWORK
    if "geodetic_network" in active_ids and net:
        sec_num += 1
        pdf.add_section_title(sec_num, "Zasnova in Qxx izravnava geodetske mreže" if lang == "sl" else "Geodetic Network Design & Qxx Adjustment")
        qs = net.get("qxx_summary") or {}
        pdf.add_kpi_row(
            [
                ("Pokritost oglišč", f"{_fmt_num(qs.get('object_coverage_pct'), '{:.0f}')} %", f"Obroč: {_fmt_num(qs.get('encirclement_pct'), '{:.0f}')} %"),
                ("Povp. / Maks. mp", f"{_fmt_num(qs.get('mean_mp_mm'), '{:.1f}')} / {_fmt_num(qs.get('max_mp_mm'), '{:.1f}')} mm", f"Povp. a = {_fmt_num(qs.get('mean_a_mm'), '{:.1f}')} mm"),
                ("Prostostne stopnje", f"f = {qs.get('degrees_of_freedom', 0)}", f"n={qs.get('n_obs', 0)}, u={qs.get('n_unknowns', 0)}"),
                ("GNSS datum", ", ".join(qs.get("gnss_datum_labels") or ["G1", "G2"]), f"{qs.get('n_edges', 0)} vizur"),
            ]
        )
        st_rows = [
            [
                s.get("label", "—"),
                s.get("role" if lang == "sl" else "role_en", "—"),
                _fmt_num(s.get("e_d96"), "{:.2f}"),
                _fmt_num(s.get("n_d96"), "{:.2f}"),
                _fmt_num(s.get("a_mm"), "{:.2f}"),
                _fmt_num(s.get("b_mm"), "{:.2f}"),
                _fmt_num(s.get("theta_deg"), "{:.1f}"),
                _fmt_num(s.get("mp_mm"), "{:.2f}"),
            ]
            for s in (net.get("stations") or [])
        ]
        pdf.add_styled_table(
            ["Točka", "Vloga", "E [m]", "N [m]", "a [mm]", "b [mm]", "θ [°]", "mp [mm]"],
            st_rows,
            col_widths=[18, 36, 26, 26, 19, 19, 19, 19],
        )

    # FINAL SECTION: AUTOMATIC GEODETIC CONCLUSION
    sec_num += 1
    pdf.add_section_title(sec_num, "Zaključek in priporočila za terensko izmero" if lang == "sl" else "Conclusion & Field Survey Recommendations")
    if not conclusions:
        conclusions.append(
            "Elaborat povzema razpoložljive parametre načrtovanja GNSS izmere v sistemu GeoSat Plan (D96/TM & WGS84)."
            if lang == "sl"
            else "This report summarizes available GNSS survey planning parameters generated in GeoSat Plan (D96/TM & WGS84)."
        )
    pdf.set_font(pdf.font_family_name, "", 8.8)
    pdf.set_text_color(*_NAVY)
    for bullet in conclusions[:5]:
        if pdf.get_y() > 268:
            pdf.add_page()
        pdf.set_x(16)
        pdf.multi_cell(178, 5.0, f"•  {_clean_txt(bullet)}")
        pdf.ln(0.8)

    out_raw = pdf.output()
    return bytes(out_raw) if isinstance(out_raw, (bytes, bytearray)) else out_raw.encode("latin-1")
