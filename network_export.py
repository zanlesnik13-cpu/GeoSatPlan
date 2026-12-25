"""CAD & Field Controller Export Engine for Geodetic Networks (Pure Python, 1 GB RAM safe).

Exports single/multi-point and Qxx-adjusted geodetic networks in:
- ASCII DXF R12 (AC1009) in metric D96/TM (EPSG:3794) with named CAD layers & scaled Qxx error ellipses
- Leica Captivate / Trimble Access / Excel UTF-8-BOM CSV (D96/TM + WGS84 + Qxx accuracy)
- Standard KML 2.2 (WGS84) for Google Earth / mobile field navigation
- 1-click ZIP bundle combining DXF, CSV, KML, and README_IZVOZ.txt
"""

from __future__ import annotations

import csv
import io
import math
import xml.sax.saxutils as saxutils
import zipfile
from datetime import datetime, timezone
from typing import Any, Sequence


def _wgs84_to_d96tm(lat: float, lon: float) -> tuple[float, float]:
    """Convert WGS84 (lat, lon) degrees to Slovenian D96/TM (EPSG:3794) (E, N) in meters."""
    try:
        from geodezija_crs import EPSG_D96TM, EPSG_WGS84, transform_coords

        e_val, n_val = transform_coords(float(lon), float(lat), EPSG_WGS84, EPSG_D96TM)
        return float(e_val), float(n_val)
    except Exception:
        pass
    try:
        from pyproj import Transformer  # type: ignore

        tr = Transformer.from_crs("EPSG:4326", "EPSG:3794", always_xy=True)
        e_val, n_val = tr.transform(float(lon), float(lat))
        return float(e_val), float(n_val)
    except Exception:
        # Approximate local Slovenia fallback only if pyproj unavailable
        e_val = 500000.0 + (float(lon) - 15.0) * 77500.0
        n_val = (float(lat) - 45.0) * 111132.0 - 15000.0
        return float(e_val), float(n_val)


def _safe_float(val: Any, default: float | None = None) -> float | None:
    if val is None:
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _ascii_dxf_text(text: str) -> str:
    """Transliterate common Slovenian diacritics for universal DXF R12 (AC1009) compatibility."""
    rep = str.maketrans("čšžČŠŽćđĆĐ", "cszCSZcdCD")
    return str(text).translate(rep).encode("ascii", errors="replace").decode("ascii")


def _normalize_stations(stations: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize station dicts from either geodetic_network (Qxx) or manual multi-point mode."""
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(stations or []):
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or raw.get("id") or f"T{idx + 1}").strip()
        lat = _safe_float(raw.get("lat"))
        lon = _safe_float(raw.get("lon"))
        e_d96 = _safe_float(raw.get("e_d96") if raw.get("e_d96") is not None else raw.get("e_3794"))
        n_d96 = _safe_float(raw.get("n_d96") if raw.get("n_d96") is not None else raw.get("n_3794"))

        if (e_d96 is None or n_d96 is None) and (lat is not None and lon is not None):
            e_d96, n_d96 = _wgs84_to_d96tm(lat, lon)
        if e_d96 is None or n_d96 is None:
            continue

        h_m = _safe_float(raw.get("h_ground_m") if raw.get("h_ground_m") is not None else raw.get("h_m"), 0.0) or 0.0
        is_gnss = bool(raw.get("is_gnss_datum", False)) or label.upper().startswith("G")
        code = "GNSS" if is_gnss else "TAH"

        a_mm = _safe_float(raw.get("a_mm"))
        b_mm = _safe_float(raw.get("b_mm"))
        theta_deg = _safe_float(raw.get("theta_deg"), 0.0)
        mp_mm = _safe_float(raw.get("mp_mm"))
        sigma_e = _safe_float(raw.get("sigma_e_mm"))
        sigma_n = _safe_float(raw.get("sigma_n_mm"))
        if sigma_e is None and a_mm is not None and b_mm is not None:
            th = math.radians(theta_deg or 0.0)
            sigma_e = round(math.hypot(a_mm * math.sin(th), b_mm * math.cos(th)), 2)
            sigma_n = round(math.hypot(a_mm * math.cos(th), b_mm * math.sin(th)), 2)

        svf_pct = _safe_float(raw.get("svf_pct"))
        pdop = _safe_float(raw.get("mean_pdop_24h"))
        role = str(raw.get("role") or raw.get("method_sl") or ("GNSS datum" if is_gnss else "Tahimetrično stojišče"))

        out.append(
            {
                "label": label,
                "code": code,
                "is_gnss": is_gnss,
                "lat": lat,
                "lon": lon,
                "e_d96": round(e_d96, 3),
                "n_d96": round(n_d96, 3),
                "h_m": round(h_m, 3),
                "a_mm": round(a_mm, 2) if a_mm is not None else None,
                "b_mm": round(b_mm, 2) if b_mm is not None else None,
                "theta_deg": round(theta_deg, 1) if theta_deg is not None else None,
                "mp_mm": round(mp_mm, 2) if mp_mm is not None else None,
                "sigma_e_mm": round(sigma_e, 2) if sigma_e is not None else None,
                "sigma_n_mm": round(sigma_n, 2) if sigma_n is not None else None,
                "svf_pct": round(svf_pct, 1) if svf_pct is not None else None,
                "mean_pdop_24h": round(pdop, 2) if pdop is not None else None,
                "role": role,
            }
        )
    return out


def _normalize_edges(
    edges: Sequence[dict[str, Any]] | None,
    station_map: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize sightline edges from either Qxx network_edges or manual los_pairs."""
    out: list[dict[str, Any]] = []
    for raw in edges or []:
        if not isinstance(raw, dict):
            continue
        f_lbl = str(raw.get("from_label") or raw.get("from_id") or "").strip()
        t_lbl = str(raw.get("to_label") or raw.get("to_id") or "").strip()
        if not f_lbl or not t_lbl:
            pair_lbl = str(raw.get("pair_label") or "")
            for sep in ("↔", "—", "-", "->"):
                if sep in pair_lbl:
                    parts = [p.strip() for p in pair_lbl.split(sep, 1)]
                    if len(parts) == 2:
                        f_lbl, t_lbl = parts[0], parts[1]
                        break
        if f_lbl not in station_map or t_lbl not in station_map:
            continue
        los_state = str(raw.get("los_state") or ("clear" if raw.get("vidno", True) else "blocked")).lower()
        if los_state == "blocked":
            continue
        dist_m = _safe_float(raw.get("dist_m"))
        out.append(
            {
                "from": station_map[f_lbl],
                "to": station_map[t_lbl],
                "from_label": f_lbl,
                "to_label": t_lbl,
                "los_state": "under_canopy" if "canopy" in los_state else "clear",
                "dist_m": round(dist_m, 2) if dist_m is not None else None,
            }
        )
    return out


def _polygon_to_d96(target_polygon_latlon: Sequence[Sequence[float]] | None) -> list[tuple[float, float, float, float]]:
    """Convert polygon [[lat, lon], ...] to list of (E, N, lat, lon) without duplicated closing vertex."""
    pts: list[tuple[float, float, float, float]] = []
    for item in target_polygon_latlon or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        la = _safe_float(item[0])
        lo = _safe_float(item[1])
        if la is None or lo is None:
            continue
        e_v, n_v = _wgs84_to_d96tm(la, lo)
        pts.append((round(e_v, 3), round(n_v, 3), round(la, 7), round(lo, 7)))
    if len(pts) >= 2 and abs(pts[0][0] - pts[-1][0]) < 1e-3 and abs(pts[0][1] - pts[-1][1]) < 1e-3:
        pts = pts[:-1]
    return pts


# ---------------------------------------------------------------------------
# 1. Pure-Python ASCII DXF R12 (AC1009) Exporter in D96/TM (EPSG:3794)
# ---------------------------------------------------------------------------
def build_network_dxf(
    stations: Sequence[dict[str, Any]],
    edges: Sequence[dict[str, Any]] | None = None,
    target_polygon_latlon: Sequence[Sequence[float]] | None = None,
    ellipse_scale: float = 500.0,
    project_name: str = "GeoSat_Plan",
) -> bytes:
    """Generate an ASCII DXF R12 (AC1009) CAD drawing in metric D96/TM (EPSG:3794)."""
    norm_s = _normalize_stations(stations)
    s_map = {s["label"]: s for s in norm_s}
    norm_e = _normalize_edges(edges, s_map)
    poly_pts = _polygon_to_d96(target_polygon_latlon)
    scale_val = max(10.0, float(ellipse_scale))

    lines: list[str] = []

    def _pair(code: int, value: Any) -> None:
        lines.append(f"{code:3d}")
        if isinstance(value, float):
            lines.append(f"{value:.4f}")
        else:
            lines.append(str(value))

    def _add_point(layer: str, x: float, y: float, z: float = 0.0) -> None:
        _pair(0, "POINT")
        _pair(8, layer)
        _pair(10, x)
        _pair(20, y)
        _pair(30, z)

    def _add_line(layer: str, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float) -> None:
        _pair(0, "LINE")
        _pair(8, layer)
        _pair(10, x1)
        _pair(20, y1)
        _pair(30, z1)
        _pair(11, x2)
        _pair(21, y2)
        _pair(31, z2)

    def _add_circle(layer: str, x: float, y: float, z: float, radius: float) -> None:
        _pair(0, "CIRCLE")
        _pair(8, layer)
        _pair(10, x)
        _pair(20, y)
        _pair(30, z)
        _pair(40, radius)

    def _add_polyline(layer: str, vertices: Sequence[tuple[float, float, float]], closed: bool = True) -> None:
        if len(vertices) < 2:
            return
        _pair(0, "POLYLINE")
        _pair(8, layer)
        _pair(66, 1)
        _pair(70, 1 if closed else 0)
        for vx, vy, vz in vertices:
            _pair(0, "VERTEX")
            _pair(8, layer)
            _pair(10, vx)
            _pair(20, vy)
            _pair(30, vz)
        _pair(0, "SEQEND")
        _pair(8, layer)

    def _add_text(layer: str, x: float, y: float, z: float, height: float, text: str) -> None:
        _pair(0, "TEXT")
        _pair(8, layer)
        _pair(10, x)
        _pair(20, y)
        _pair(30, z)
        _pair(40, height)
        _pair(1, _ascii_dxf_text(text))

    # --- HEADER ---
    _pair(0, "SECTION")
    _pair(2, "HEADER")
    _pair(9, "$ACADVER")
    _pair(1, "AC1009")
    _pair(9, "$INSUNITS")
    _pair(70, 6)  # Meters
    _pair(0, "ENDSEC")

    # --- TABLES (LAYER definitions) ---
    layers_spec = [
        ("OBJEKT_TLORIS", 4),     # Cyan
        ("TOCKE_GNSS", 3),        # Green
        ("TOCKE_TAHIMETER", 5),   # Blue
        ("VIZURE_VIDNE", 3),      # Green
        ("VIZURE_KROSNJE", 30),   # Amber
        ("ELIPSE_POGRESKOV", 1),  # Red
        ("NAPISI", 7),            # White/Black
    ]
    _pair(0, "SECTION")
    _pair(2, "TABLES")
    _pair(0, "TABLE")
    _pair(2, "LAYER")
    _pair(70, len(layers_spec))
    for lname, aci_color in layers_spec:
        _pair(0, "LAYER")
        _pair(2, lname)
        _pair(70, 0)
        _pair(62, aci_color)
        _pair(6, "CONTINUOUS")
    _pair(0, "ENDTAB")
    _pair(0, "ENDSEC")

    # --- ENTITIES ---
    _pair(0, "SECTION")
    _pair(2, "ENTITIES")

    all_e: list[float] = []
    all_n: list[float] = []

    # 1. Target object footprint
    if len(poly_pts) >= 3:
        z_obj = norm_s[0]["h_m"] if norm_s else 0.0
        _add_polyline("OBJEKT_TLORIS", [(p[0], p[1], z_obj) for p in poly_pts], closed=True)
        for p in poly_pts:
            _add_circle("OBJEKT_TLORIS", p[0], p[1], z_obj, 0.25)
            all_e.append(p[0])
            all_n.append(p[1])

    # 2. Sightlines (edges)
    for ed in norm_e:
        sf = ed["from"]
        st = ed["to"]
        lyr = "VIZURE_KROSNJE" if ed["los_state"] == "under_canopy" else "VIZURE_VIDNE"
        _add_line(lyr, sf["e_d96"], sf["n_d96"], sf["h_m"], st["e_d96"], st["n_d96"], st["h_m"])

    # 3. Stations, markers, error ellipses, and labels
    has_any_ellipse = False
    for s in norm_s:
        e_v, n_v, h_v = s["e_d96"], s["n_d96"], s["h_m"]
        all_e.append(e_v)
        all_n.append(n_v)

        if s["is_gnss"]:
            lyr = "TOCKE_GNSS"
            _add_point(lyr, e_v, n_v, h_v)
            _add_circle(lyr, e_v, n_v, h_v, 0.60)
            _add_line(lyr, e_v - 0.90, n_v, h_v, e_v + 0.90, n_v, h_v)
            _add_line(lyr, e_v, n_v - 0.90, h_v, e_v, n_v + 0.90, h_v)
        else:
            lyr = "TOCKE_TAHIMETER"
            _add_point(lyr, e_v, n_v, h_v)
            _add_circle(lyr, e_v, n_v, h_v, 0.45)
            r_tri = 0.85
            tri_v = [
                (e_v + r_tri * math.sin(math.radians(a)), n_v + r_tri * math.cos(math.radians(a)), h_v)
                for a in (0.0, 120.0, 240.0)
            ]
            _add_polyline(lyr, tri_v, closed=True)

        # Scaled Qxx error ellipse (36-vertex closed polyline + semi-major/minor axis ticks)
        a_mm = s.get("a_mm")
        b_mm = s.get("b_mm")
        if a_mm is not None and b_mm is not None and a_mm > 0.0 and b_mm > 0.0:
            has_any_ellipse = True
            a_m = (a_mm / 1000.0) * scale_val
            b_m = (b_mm / 1000.0) * scale_val
            th = math.radians(s.get("theta_deg") or 0.0)
            sin_t = math.sin(th)
            cos_t = math.cos(th)
            ell_verts: list[tuple[float, float, float]] = []
            n_seg = 36
            for k in range(n_seg):
                ang = (2.0 * math.pi * k) / n_seg
                u = a_m * math.cos(ang)
                v = b_m * math.sin(ang)
                dx = u * sin_t + v * cos_t
                dy = u * cos_t - v * sin_t
                ell_verts.append((e_v + dx, n_v + dy, h_v))
            _add_polyline("ELIPSE_POGRESKOV", ell_verts, closed=True)
            # Semi-major axis line
            _add_line(
                "ELIPSE_POGRESKOV",
                e_v - a_m * sin_t,
                n_v - a_m * cos_t,
                h_v,
                e_v + a_m * sin_t,
                n_v + a_m * cos_t,
                h_v,
            )
            # Semi-minor axis line
            _add_line(
                "ELIPSE_POGRESKOV",
                e_v - b_m * cos_t,
                n_v + b_m * sin_t,
                h_v,
                e_v + b_m * cos_t,
                n_v - b_m * sin_t,
                h_v,
            )

        # Clean label
        _add_text("NAPISI", e_v + 1.0, n_v + 0.9, h_v, 1.35, s["label"])
        if a_mm is not None:
            _add_text("NAPISI", e_v + 1.0, n_v - 0.8, h_v, 0.85, f"a={a_mm:.1f} mm")

    # Compact title/scale note in lower-left corner of the network bounding box
    if all_e and all_n:
        min_e = min(all_e)
        min_n = min(all_n)
        span = max(25.0, max(max(all_e) - min_e, max(all_n) - min_n))
        txt_h = max(1.2, min(4.0, span * 0.025))
        scale_note = f" | Merilo elips: {int(round(scale_val))}x" if has_any_ellipse else ""
        _add_text(
            "NAPISI",
            min_e,
            min_n - txt_h * 2.5,
            0.0,
            txt_h,
            f"{project_name} | D96/TM (EPSG:3794){scale_note}",
        )

    _pair(0, "ENDSEC")
    _pair(0, "EOF")
    return ("\n".join(lines) + "\n").encode("ascii")


# ---------------------------------------------------------------------------
# 2. Leica Captivate / Trimble Access / Excel CSV Exporter
# ---------------------------------------------------------------------------
def build_controller_csv(
    stations: Sequence[dict[str, Any]],
    target_polygon_latlon: Sequence[Sequence[float]] | None = None,
    delimiter: str = ",",
    include_object_corners: bool = True,
) -> bytes:
    """Build UTF-8-BOM CSV ready for Leica Captivate, Trimble Access, and Excel."""
    norm_s = _normalize_stations(stations)
    poly_pts = _polygon_to_d96(target_polygon_latlon) if include_object_corners else []

    buf = io.StringIO()
    delim = ";" if str(delimiter).strip() == ";" else ","
    writer = csv.writer(buf, delimiter=delim, lineterminator="\r\n")
    writer.writerow(
        [
            "Point_ID",
            "E_D96_m",
            "N_D96_m",
            "H_m",
            "Code",
            "Lat_WGS84",
            "Lon_WGS84",
            "Sigma_E_mm",
            "Sigma_N_mm",
            "Ellipse_a_mm",
            "Ellipse_b_mm",
            "Ellipse_Az_deg",
            "SVF_pct",
            "Notes",
        ]
    )

    def _f(v: float | None, fmt: str) -> str:
        return fmt.format(v) if v is not None else ""

    for s in norm_s:
        writer.writerow(
            [
                s["label"],
                f"{s['e_d96']:.3f}",
                f"{s['n_d96']:.3f}",
                f"{s['h_m']:.3f}",
                s["code"],
                _f(s["lat"], "{:.7f}"),
                _f(s["lon"], "{:.7f}"),
                _f(s["sigma_e_mm"], "{:.2f}"),
                _f(s["sigma_n_mm"], "{:.2f}"),
                _f(s["a_mm"], "{:.2f}"),
                _f(s["b_mm"], "{:.2f}"),
                _f(s["theta_deg"], "{:.1f}"),
                _f(s["svf_pct"], "{:.1f}"),
                s["role"],
            ]
        )

    z_obj = norm_s[0]["h_m"] if norm_s else 0.0
    for idx_c, (ec, nc, lac, loc) in enumerate(poly_pts, start=1):
        writer.writerow(
            [
                f"OBJ_{idx_c}",
                f"{ec:.3f}",
                f"{nc:.3f}",
                f"{z_obj:.3f}",
                "OBJ",
                f"{lac:.7f}",
                f"{loc:.7f}",
                "",
                "",
                "",
                "",
                "",
                "",
                "Oglišče objekta izmere",
            ]
        )

    return buf.getvalue().encode("utf-8-sig")


# ---------------------------------------------------------------------------
# 3. Standard KML 2.2 (WGS84) Exporter
# ---------------------------------------------------------------------------
def build_network_kml(
    stations: Sequence[dict[str, Any]],
    edges: Sequence[dict[str, Any]] | None = None,
    target_polygon_latlon: Sequence[Sequence[float]] | None = None,
    project_name: str = "GeoSat Plan Mreža",
) -> bytes:
    """Generate a valid KML 2.2 document (WGS84) organized into clean Folders."""
    norm_s = _normalize_stations(stations)
    s_map = {s["label"]: s for s in norm_s}
    norm_e = _normalize_edges(edges, s_map)
    poly_pts = _polygon_to_d96(target_polygon_latlon)

    esc = saxutils.escape
    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "<Document>",
        f"  <name>{esc(project_name)}</name>",
        "  <open>1</open>",
        '  <Style id="st_gnss"><IconStyle><color>ff22c55e</color><scale>1.1</scale>'
        "<Icon><href>http://maps.google.com/mapfiles/kml/paddle/grn-circle.png</href></Icon></IconStyle></Style>",
        '  <Style id="st_tah"><IconStyle><color>ffeb6325</color><scale>1.0</scale>'
        "<Icon><href>http://maps.google.com/mapfiles/kml/paddle/blu-circle.png</href></Icon></IconStyle></Style>",
        '  <Style id="st_obj"><LineStyle><color>ffd4b606</color><width>2.5</width></LineStyle>'
        "<PolyStyle><color>55d4b606</color></PolyStyle></Style>",
        '  <Style id="st_los_clear"><LineStyle><color>ff4aa316</color><width>2.5</width></LineStyle></Style>',
        '  <Style id="st_los_canopy"><LineStyle><color>ff0677d9</color><width>2.5</width></LineStyle></Style>',
    ]

    def _station_placemark(s: dict[str, Any], style_id: str) -> str:
        if s["lat"] is None or s["lon"] is None:
            return ""
        svf_s = f"{s['svf_pct']:.1f} %" if s["svf_pct"] is not None else "—"
        pdop_s = f"{s['mean_pdop_24h']:.2f}" if s["mean_pdop_24h"] is not None else "—"
        ell_s = (
            f"a={s['a_mm']:.2f} mm, b={s['b_mm']:.2f} mm, θ={s['theta_deg']:.1f}°"
            if (s["a_mm"] is not None and s["b_mm"] is not None)
            else "—"
        )
        desc_html = (
            f"<b>{esc(s['label'])}</b> ({esc(s['role'])})<br/>"
            f"D96/TM: E = {s['e_d96']:.3f} m, N = {s['n_d96']:.3f} m, H = {s['h_m']:.2f} m<br/>"
            f"SVF: {svf_s} | PDOP (24h): {pdop_s}<br/>"
            f"Elipsa Qxx: {ell_s}"
        )
        return (
            "    <Placemark>\n"
            f"      <name>{esc(s['label'])}</name>\n"
            f"      <description><![CDATA[{desc_html}]]></description>\n"
            f"      <styleUrl>#{style_id}</styleUrl>\n"
            f"      <Point><coordinates>{s['lon']:.7f},{s['lat']:.7f},{s['h_m']:.2f}</coordinates></Point>\n"
            "    </Placemark>"
        )

    # Folder 1: GNSS stations
    gnss_s = [s for s in norm_s if s["is_gnss"]]
    parts.append("  <Folder><name>Stojišča GNSS (G)</name>")
    for s in gnss_s:
        pm = _station_placemark(s, "st_gnss")
        if pm:
            parts.append(pm)
    parts.append("  </Folder>")

    # Folder 2: Tachymeter stations
    tah_s = [s for s in norm_s if not s["is_gnss"]]
    parts.append("  <Folder><name>Stojišča tahimeter (M)</name>")
    for s in tah_s:
        pm = _station_placemark(s, "st_tah")
        if pm:
            parts.append(pm)
    parts.append("  </Folder>")

    # Folder 3: Target object footprint
    parts.append("  <Folder><name>Objekt izmere</name>")
    if len(poly_pts) >= 3:
        ring = poly_pts + [poly_pts[0]]
        coords_str = " ".join(f"{p[3]:.7f},{p[2]:.7f},0" for p in ring)
        parts.append(
            "    <Placemark>\n"
            "      <name>Tloris objekta izmere</name>\n"
            "      <styleUrl>#st_obj</styleUrl>\n"
            "      <Polygon><outerBoundaryIs><LinearRing><coordinates>"
            f"{coords_str}"
            "</coordinates></LinearRing></outerBoundaryIs></Polygon>\n"
            "    </Placemark>"
        )
    parts.append("  </Folder>")

    # Folder 4: Optical sightlines
    parts.append("  <Folder><name>Optične vizure</name>")
    for ed in norm_e:
        sf, st = ed["from"], ed["to"]
        if sf["lat"] is None or sf["lon"] is None or st["lat"] is None or st["lon"] is None:
            continue
        sty = "st_los_canopy" if ed["los_state"] == "under_canopy" else "st_los_clear"
        d_txt = f" ({ed['dist_m']:.1f} m)" if ed.get("dist_m") is not None else ""
        parts.append(
            "    <Placemark>\n"
            f"      <name>{esc(ed['from_label'])} - {esc(ed['to_label'])}{esc(d_txt)}</name>\n"
            f"      <styleUrl>#{sty}</styleUrl>\n"
            "      <LineString><tessellate>1</tessellate><coordinates>"
            f"{sf['lon']:.7f},{sf['lat']:.7f},0 {st['lon']:.7f},{st['lat']:.7f},0"
            "</coordinates></LineString>\n"
            "    </Placemark>"
        )
    parts.append("  </Folder>")

    parts.append("</Document>")
    parts.append("</kml>")
    return ("\n".join(parts) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# 4. 1-Click ZIP Bundle (DXF + CSV + KML + README_IZVOZ.txt)
# ---------------------------------------------------------------------------
def build_network_export_zip(
    stations: Sequence[dict[str, Any]],
    edges: Sequence[dict[str, Any]] | None = None,
    target_polygon_latlon: Sequence[Sequence[float]] | None = None,
    ellipse_scale: float = 500.0,
    delimiter: str = ",",
    project_name: str = "GeoSat_Plan",
) -> bytes:
    """Package DXF (D96/TM), Controller CSV, KML (WGS84), and README_IZVOZ.txt into one ZIP."""
    dxf_bytes = build_network_dxf(
        stations,
        edges=edges,
        target_polygon_latlon=target_polygon_latlon,
        ellipse_scale=ellipse_scale,
        project_name=project_name,
    )
    csv_bytes = build_controller_csv(
        stations,
        target_polygon_latlon=target_polygon_latlon,
        delimiter=delimiter,
        include_object_corners=True,
    )
    kml_bytes = build_network_kml(
        stations,
        edges=edges,
        target_polygon_latlon=target_polygon_latlon,
        project_name=project_name,
    )
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    readme_txt = (
        f"GeoSat Plan — Izvoz geodetske mreže za CAD in terenski kontroler\n"
        f"=================================================================\n"
        f"Projekt:            {project_name}\n"
        f"Ustvarjeno:         {now_str}\n"
        f"Koordinatni sistem: D96/TM (EPSG:3794, metri) + WGS84 (EPSG:4326)\n"
        f"Merilo elips (DXF): {int(round(float(ellipse_scale)))}x (1 mm -> {float(ellipse_scale)/1000.0:.3f} m v CAD)\n"
        f"Ločilo CSV:         '{';' if str(delimiter).strip() == ';' else ','}' (UTF-8 BOM)\n\n"
        f"Vsebina paketa:\n"
        f"1. mreza_D96TM.dxf           — CAD načrt (DXF R12 / AC1009) s sloji OBJEKT_TLORIS, TOCKE_GNSS,\n"
        f"                               TOCKE_TAHIMETER, VIZURE_VIDNE, VIZURE_KROSNJE, ELIPSE_POGRESKOV, NAPISI.\n"
        f"2. tocke_kontroler_D96TM.csv — Koordinate za Leica Captivate / Trimble Access / Excel.\n"
        f"3. mreza_navigacija.kml      — KML 2.2 (WGS84) za Google Earth in terensko navigacijo.\n"
        f"4. README_IZVOZ.txt          — Ta opis metapodatkov.\n"
    ).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mreza_D96TM.dxf", dxf_bytes)
        zf.writestr("tocke_kontroler_D96TM.csv", csv_bytes)
        zf.writestr("mreza_navigacija.kml", kml_bytes)
        zf.writestr("README_IZVOZ.txt", readme_txt)
    return buf.getvalue()
