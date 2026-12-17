"""Automatic Object-Centric Geodetic Network Design & 2D Least-Squares (Qxx) Optimizer.

Provides four modular, memory-safe components (NumPy + SciPy + OpenCV headless, zero PyTorch/TF):
1. ``detect_object_footprint`` — Hybrid OSM vector + GURS DOF 0.25 m / Esri GrabCut orthophoto segmentation
   (with manual polygon fallback) returning the detected object outline and perimeter corners.
2. ``build_candidate_pool`` — Terrain/obstacle-filtered metric candidate grid around the target object
   with precomputed local GNSS SVF and 3-state 3D tachymetry Line-of-Sight (clear / under_canopy / blocked).
3. ``adjust_geodetic_network_qxx`` — Exact 2D Gauss-Markov hybrid GNSS + tachymetry least-squares
   adjustment (distances + horizontal directions + weighted GNSS datum) computing Qxx, error ellipses
   (a, b, theta at 1-sigma and 95% confidence), positional error mp, and degrees of freedom.
4. ``optimize_network_around_object`` — 2-stage greedy + simulated-annealing coordinate-swap optimizer
   maximizing 2-ray object corner coverage & network connectivity while minimizing max(mp) and mean(mp).
"""

from __future__ import annotations

import base64
import io
import math
import time
from typing import Any, Callable, Sequence

import numpy as np
import requests
from PIL import Image, ImageDraw
from shapely.geometry import Point, Polygon

from geodezija_crs import EPSG_D96TM as EPSG_D96_TM, EPSG_WGS84, get_best_metric_crs, transform_coords
from lidar_gurs import is_inside_slovenia
from map_overlay import GURS_DOF_WMS_LAYER, GURS_DOF_WMS_URL

# 95% confidence scaling factor for 2D standard error ellipses: sqrt(chi2_2(0.95)) = sqrt(5.9914645)
CHI2_95_SCALE_2D: float = 2.447746830680816
ARCSEC_TO_RAD: float = math.pi / (180.0 * 3600.0)

_ESRI_EXPORT_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export"
)

_HTTP_HEADERS = {
    "User-Agent": "GeoSatPlan/1.0 (+https://github.com/zanlesnik13-cpu/GeoSatPlan)",
}

# Total-station accuracy presets: label -> (sigma_dir_arcsec, sigma_dist_mm, sigma_dist_ppm)
TACHYMETER_PRESETS: dict[str, tuple[float, float, float]] = {
    '1"': (1.0, 1.0, 1.5),
    '3"': (3.0, 2.0, 2.0),
    '5"': (5.0, 3.0, 2.5),
}


def _extract_corner_points(poly_xy: Polygon, max_corners: int = 16) -> list[tuple[float, float]]:
    """Extract corners plus midpoints of all facades > 10 m from a metric Polygon."""
    if poly_xy is None or poly_xy.is_empty:
        return []
    ring = list(poly_xy.exterior.coords)
    if len(ring) >= 2 and ring[0] == ring[-1]:
        ring = ring[:-1]
    if not ring:
        return []

    simp = poly_xy.simplify(1.0, preserve_topology=True)
    if isinstance(simp, Polygon) and not simp.is_empty:
        s_ring = list(simp.exterior.coords)
        if len(s_ring) >= 2 and s_ring[0] == s_ring[-1]:
            s_ring = s_ring[:-1]
        if len(s_ring) >= 3:
            ring = s_ring

    pts: list[tuple[float, float]] = [(float(x), float(y)) for x, y in ring]

    # Insert midpoints on all facades > 10 m so every side of the building is explicitly covered
    enriched: list[tuple[float, float]] = []
    n = len(pts)
    for i in range(n):
        p0 = pts[i]
        p1 = pts[(i + 1) % n]
        enriched.append(p0)
        seg_len = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if seg_len > 10.0 and len(enriched) < max_corners:
            enriched.append(((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5))

    if len(enriched) <= max_corners:
        return enriched

    idxs = np.linspace(0, len(enriched) - 1, max_corners, dtype=int)
    seen: set[int] = set()
    out: list[tuple[float, float]] = []
    for idx in idxs:
        ii = int(idx)
        if ii not in seen:
            seen.add(ii)
            out.append(enriched[ii])
    return out


def _object_principal_axis_deg(poly_xy: Polygon) -> float:
    """Compute the object's principal facade orientation in degrees [0, 180) from North."""
    try:
        mrr = poly_xy.minimum_rotated_rectangle
        coords = list(mrr.exterior.coords)
        if len(coords) >= 4:
            best_len = -1.0
            best_az = 0.0
            for i in range(4):
                dx = float(coords[i + 1][0] - coords[i][0])
                dy = float(coords[i + 1][1] - coords[i][1])
                seg = math.hypot(dx, dy)
                if seg > best_len:
                    best_len = seg
                    best_az = (math.degrees(math.atan2(dx, dy)) + 180.0) % 180.0
            return best_az
    except Exception:
        pass
    return 0.0


def _fetch_orthophoto_patch(
    lat: float,
    lon: float,
    *,
    patch_radius_m: float = 60.0,
    size_px: int = 512,
    timeout: float = 8.0,
) -> tuple[np.ndarray | None, dict[str, Any]]:
    """Fetch a crisp ``size_px x size_px`` RGB orthophoto patch around ``(lat, lon)``.

    Uses official GURS DOF 0.25 m WMS inside Slovenia (``EPSG:3794``) and Esri World Imagery
    REST export globally (``EPSG:3857``). Returns ``(rgb_uint8_or_None, geo_meta)``.
    """
    r_m = max(25.0, min(180.0, float(patch_radius_m)))
    sz = int(max(256, min(640, size_px)))
    in_si = bool(is_inside_slovenia(lat, lon))

    # 1. Try GURS DOF 0.25 m WMS when inside Slovenia
    if in_si:
        try:
            e_c, n_c = transform_coords(float(lon), float(lat), EPSG_WGS84, EPSG_D96_TM)
            min_e, max_e = e_c - r_m, e_c + r_m
            min_n, max_n = n_c - r_m, n_c + r_m
            params = {
                "SERVICE": "WMS",
                "VERSION": "1.1.1",
                "REQUEST": "GetMap",
                "LAYERS": GURS_DOF_WMS_LAYER,
                "STYLES": "",
                "SRS": "EPSG:3794",
                "BBOX": f"{min_e:.2f},{min_n:.2f},{max_e:.2f},{max_n:.2f}",
                "WIDTH": str(sz),
                "HEIGHT": str(sz),
                "FORMAT": "image/jpeg",
            }
            resp = requests.get(GURS_DOF_WMS_URL, params=params, headers=_HTTP_HEADERS, timeout=timeout)
            if resp.status_code == 200 and resp.content and len(resp.content) > 2000:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "image" in ctype or resp.content[:2] == b"\xff\xd8" or resp.content[:4] == b"\x89PNG":
                    im = Image.open(io.BytesIO(resp.content)).convert("RGB")
                    if im.size != (sz, sz):
                        im = im.resize((sz, sz), Image.Resampling.BILINEAR)
                    arr = np.asarray(im, dtype=np.uint8)
                    if float(np.std(arr)) > 3.0:
                        return arr, {
                            "crs": EPSG_D96_TM,
                            "min_x": min_e,
                            "max_x": max_e,
                            "min_y": min_n,
                            "max_y": max_n,
                            "size_px": sz,
                            "provider": "GURS DOF 0,25 m",
                        }
        except Exception:
            pass

    # 2. Global fallback: Esri World Imagery MapServer export (EPSG:3857)
    try:
        x_c, y_c = transform_coords(float(lon), float(lat), EPSG_WGS84, "EPSG:3857")
        # Account for Web Mercator cos(lat) scale factor
        cos_lat = max(0.2, math.cos(math.radians(float(lat))))
        r_wm = r_m / cos_lat
        min_x, max_x = x_c - r_wm, x_c + r_wm
        min_y, max_y = y_c - r_wm, y_c + r_wm
        params = {
            "bbox": f"{min_x:.2f},{min_y:.2f},{max_x:.2f},{max_y:.2f}",
            "bboxSR": "3857",
            "imageSR": "3857",
            "size": f"{sz},{sz}",
            "format": "jpg",
            "f": "image",
        }
        resp = requests.get(_ESRI_EXPORT_URL, params=params, headers=_HTTP_HEADERS, timeout=timeout)
        if resp.status_code == 200 and resp.content and len(resp.content) > 2000:
            im = Image.open(io.BytesIO(resp.content)).convert("RGB")
            if im.size != (sz, sz):
                im = im.resize((sz, sz), Image.Resampling.BILINEAR)
            arr = np.asarray(im, dtype=np.uint8)
            if float(np.std(arr)) > 3.0:
                return arr, {
                    "crs": "EPSG:3857",
                    "min_x": min_x,
                    "max_x": max_x,
                    "min_y": min_y,
                    "max_y": max_y,
                    "size_px": sz,
                    "provider": "Esri World Imagery",
                }
    except Exception:
        pass

    return None, {}


def _render_footprint_thumbnail(
    patch_rgb: np.ndarray | None,
    geo_meta: dict[str, Any],
    polygon_latlon: Sequence[tuple[float, float]],
    click_lat: float,
    click_lon: float,
) -> np.ndarray | None:
    """Render a crisp RGB verification thumbnail with bright cyan polygon overlay over the orthophoto."""
    if patch_rgb is None or not geo_meta:
        return None
    try:
        crs = str(geo_meta["crs"])
        min_x, max_x = float(geo_meta["min_x"]), float(geo_meta["max_x"])
        min_y, max_y = float(geo_meta["min_y"]), float(geo_meta["max_y"])
        sz = int(geo_meta["size_px"])

        def _ll_to_px(la: float, lo: float) -> tuple[float, float]:
            px_x, px_y = transform_coords(float(lo), float(la), EPSG_WGS84, crs)
            u = (px_x - min_x) / max(1e-6, max_x - min_x) * (sz - 1)
            v = (max_y - px_y) / max(1e-6, max_y - min_y) * (sz - 1)
            return float(u), float(v)

        base_im = Image.fromarray(patch_rgb.copy(), mode="RGB").convert("RGBA")
        ov = Image.new("RGBA", base_im.size, (0, 0, 0, 0))
        dr = ImageDraw.Draw(ov)

        if len(polygon_latlon) >= 3:
            pts_px = [_ll_to_px(la, lo) for la, lo in polygon_latlon]
            dr.polygon(pts_px, fill=(0, 212, 255, 58), outline=(0, 240, 255, 255))
            # Thicker crisp cyan perimeter + corner markers
            ring_closed = pts_px + [pts_px[0]]
            dr.line(ring_closed, fill=(0, 240, 255, 255), width=3)
            for ux, vy in pts_px:
                dr.ellipse((ux - 4, vy - 4, ux + 4, vy + 4), fill=(255, 255, 255, 255), outline=(0, 160, 210, 255), width=2)

        # Click crosshair
        cx, cy = _ll_to_px(click_lat, click_lon)
        dr.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=(239, 68, 68, 230), outline=(255, 255, 255, 255), width=2)

        comp = Image.alpha_composite(base_im, ov).convert("RGB")
        return np.asarray(comp, dtype=np.uint8)
    except Exception:
        return patch_rgb.copy()


def _segment_object_grabcut(
    patch_rgb: np.ndarray,
    geo_meta: dict[str, Any],
    target_epsg: str,
) -> tuple[Polygon | None, list[tuple[float, float]]]:
    """Segment the clicked object at the center of ``patch_rgb`` using OpenCV GrabCut + LAB seed."""
    import cv2

    h, w = patch_rgb.shape[:2]
    cx, cy = w // 2, h // 2

    # Compute ExG (2G - R - B) to detect grass/vegetation around roofs
    r_f = patch_rgb[:, :, 0].astype(np.float32)
    g_f = patch_rgb[:, :, 1].astype(np.float32)
    b_f = patch_rgb[:, :, 2].astype(np.float32)
    exg = 2.0 * g_f - r_f - b_f
    center_exg = float(np.median(exg[max(0, cy - 4) : min(h, cy + 5), max(0, cx - 4) : min(w, cx + 5)]))
    clicked_non_veg = center_exg < 15.0
    strong_green = (exg > 18.0) & (g_f > r_f + 6.0)

    # Compute LAB distance to central 11x11 seed patch for smart probable-foreground initialization
    lab = cv2.cvtColor(patch_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    seed_patch = lab[max(0, cy - 5) : min(h, cy + 6), max(0, cx - 5) : min(w, cx + 6)]
    seed_med = np.median(seed_patch.reshape(-1, 3), axis=0)
    lab_dist = np.linalg.norm(lab - seed_med[None, None, :], axis=2)

    yy, xx = np.ogrid[:h, :w]
    rad_sq = (xx - cx) ** 2 + (yy - cy) ** 2
    border_px = max(16, int(0.12 * min(h, w)))

    mask = np.full((h, w), cv2.GC_PR_BGD, dtype=np.uint8)
    # Outer ring = definite background
    mask[:border_px, :] = cv2.GC_BGD
    mask[-border_px:, :] = cv2.GC_BGD
    mask[:, :border_px] = cv2.GC_BGD
    mask[:, -border_px:] = cv2.GC_BGD

    # Adaptive LAB similarity threshold inside the inner 38% radius
    inner_r = int(0.38 * min(h, w))
    inner_vals = lab_dist[rad_sq <= inner_r * inner_r]
    thr = float(np.clip(np.percentile(inner_vals, 30), 14.0, 34.0))
    prob_fg = (lab_dist <= thr) & (rad_sq <= inner_r * inner_r)
    if clicked_non_veg:
        prob_fg &= ~strong_green
    mask[prob_fg] = cv2.GC_PR_FGD

    # Mark all strong green grass/tree pixels as definite background BEFORE GrabCut!
    if clicked_non_veg:
        mask[strong_green & (rad_sq > 16)] = cv2.GC_BGD

    # Tight 9x9 center circle = definite foreground
    mask[rad_sq <= 25] = cv2.GC_FGD

    bgd_model = np.zeros((1, 65), np.float64)
    fgd_model = np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(patch_rgb, mask, None, bgd_model, fgd_model, 4, cv2.GC_INIT_WITH_MASK)
    except Exception:
        return None, []

    fg = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    if clicked_non_veg:
        fg[strong_green] = 0
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, kernel, iterations=2)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel, iterations=1)

    contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None, []

    # Prefer contour containing the center click point; else largest nearby contour
    chosen = None
    for cnt in sorted(contours, key=cv2.contourArea, reverse=True):
        if cv2.pointPolygonTest(cnt, (float(cx), float(cy)), False) >= 0:
            chosen = cnt
            break
    if chosen is None:
        chosen = max(contours, key=cv2.contourArea)

    area_px = float(cv2.contourArea(chosen))
    if area_px < 40.0 or area_px > 0.72 * float(h * w):
        return None, []

    peri = float(cv2.arcLength(chosen, True))
    approx = cv2.approxPolyDP(chosen, max(1.5, 0.016 * peri), True)
    if len(approx) < 3:
        return None, []

    crs = str(geo_meta["crs"])
    min_x, max_x = float(geo_meta["min_x"]), float(geo_meta["max_x"])
    min_y, max_y = float(geo_meta["min_y"]), float(geo_meta["max_y"])

    pts_metric: list[tuple[float, float]] = []
    pts_ll: list[tuple[float, float]] = []
    for pt in approx.reshape(-1, 2):
        u, v = float(pt[0]), float(pt[1])
        gx = min_x + (u / max(1.0, w - 1)) * (max_x - min_x)
        gy = max_y - (v / max(1.0, h - 1)) * (max_y - min_y)
        lo, la = transform_coords(gx, gy, crs, EPSG_WGS84)
        mx, my = transform_coords(lo, la, EPSG_WGS84, target_epsg)
        pts_ll.append((float(la), float(lo)))
        pts_metric.append((float(mx), float(my)))

    poly_m = Polygon(pts_metric)
    if not poly_m.is_valid:
        poly_m = poly_m.buffer(0)
    if not isinstance(poly_m, Polygon) or poly_m.is_empty or poly_m.area < 12.0:
        return None, []

    return poly_m, pts_ll


def detect_object_footprint(
    lat: float,
    lon: float,
    *,
    osm_buildings: list[dict[str, Any]] | None = None,
    patch_radius_m: float = 60.0,
    manual_polygon_latlon: Sequence[tuple[float, float]] | None = None,
    target_epsg: str | None = None,
    fetch_preview: bool = True,
) -> dict[str, Any]:
    """Detect or construct the target survey object's footprint around ``(lat, lon)``.

    Tier 3 (Manual): If ``manual_polygon_latlon`` is supplied, uses it directly.
    Tier 1 (OSM): Checks if ``(lat, lon)`` lies inside or within 4 m of an OSM building polygon.
    Tier 2 (Orthophoto GrabCut): Fetches a 512x512 GURS DOF 0.25 m (Slovenia) or Esri (global) patch
    and segments the clicked object via OpenCV GrabCut + LAB seed + Douglas-Peucker simplification.
    """
    eff_epsg = target_epsg or get_best_metric_crs(float(lat), float(lon), mode="auto")[0]
    cx_m, cy_m = transform_coords(float(lon), float(lat), EPSG_WGS84, eff_epsg)
    click_pt = Point(cx_m, cy_m)

    # Fetch orthophoto patch once if needed for Tier 2 or preview thumbnail
    patch_rgb: np.ndarray | None = None
    geo_meta: dict[str, Any] = {}

    def _ensure_patch() -> None:
        nonlocal patch_rgb, geo_meta
        if patch_rgb is None and fetch_preview:
            patch_rgb, geo_meta = _fetch_orthophoto_patch(float(lat), float(lon), patch_radius_m=patch_radius_m)

    poly_m: Polygon | None = None
    poly_ll: list[tuple[float, float]] = []
    source_sl = ""
    source_en = ""

    # --- Tier 3: Explicit Manual Polygon ---
    if manual_polygon_latlon and len(manual_polygon_latlon) >= 3:
        m_pts = [transform_coords(float(lo), float(la), EPSG_WGS84, eff_epsg) for la, lo in manual_polygon_latlon]
        cand_p = Polygon(m_pts)
        if not cand_p.is_valid:
            cand_p = cand_p.buffer(0)
        if isinstance(cand_p, Polygon) and not cand_p.is_empty and cand_p.area >= 4.0:
            poly_m = cand_p
            poly_ll = [(float(la), float(lo)) for la, lo in manual_polygon_latlon]
            source_sl = "Ročno narisan tloris objekta"
            source_en = "Manually drawn object footprint"

    # --- Tier 1: Exact Vector OSM Building Footprint ---
    if poly_m is None:
        bldgs = osm_buildings
        if bldgs is None:
            try:
                from gnss_plan import _fetch_osm_buildings

                osm_res = _fetch_osm_buildings(float(lat), float(lon), radius_m=150.0)
                bldgs = list(osm_res.get("buildings") or []) if isinstance(osm_res, dict) else []
            except Exception:
                bldgs = []

        best_b_poly: Polygon | None = None
        best_b_ll: list[tuple[float, float]] = []
        best_dist = 4.01
        for b in bldgs or []:
            c4326 = b.get("coords_4326") or []
            if len(c4326) < 3:
                continue
            try:
                m_ring = [transform_coords(float(lo), float(la), EPSG_WGS84, eff_epsg) for lo, la in c4326]
                bp = Polygon(m_ring)
                if not bp.is_valid:
                    bp = bp.buffer(0)
                if not isinstance(bp, Polygon) or bp.is_empty or bp.area < 8.0:
                    continue
                d_pt = 0.0 if bp.contains(click_pt) else float(bp.distance(click_pt))
                if d_pt < best_dist:
                    best_dist = d_pt
                    best_b_poly = bp
                    best_b_ll = [(float(la), float(lo)) for lo, la in c4326]
                    if d_pt == 0.0:
                        break
            except Exception:
                continue

        if best_b_poly is not None:
            poly_m = best_b_poly
            poly_ll = best_b_ll
            source_sl = "OSM vektorski tloris"
            source_en = "OSM vector building footprint"

    # --- Tier 2: High-Res Orthophoto GrabCut Segmentation ---
    if poly_m is None:
        patch_rgb, geo_meta = _fetch_orthophoto_patch(float(lat), float(lon), patch_radius_m=patch_radius_m)
        if patch_rgb is not None and geo_meta:
            seg_poly, seg_ll = _segment_object_grabcut(patch_rgb, geo_meta, eff_epsg)
            if seg_poly is not None and len(seg_ll) >= 3:
                poly_m = seg_poly
                poly_ll = seg_ll
                prov = str(geo_meta.get("provider") or "satelitskega posnetka")
                source_sl = f"Segmentacija ortofota ({prov})"
                source_en = f"Orthophoto segmentation ({prov})"

    # --- Clean Fallback: 16 x 12 m nominal object box around click ---
    if poly_m is None:
        hx, hy = 8.0, 6.0
        box_m = [
            (cx_m - hx, cy_m - hy),
            (cx_m + hx, cy_m - hy),
            (cx_m + hx, cy_m + hy),
            (cx_m - hx, cy_m + hy),
        ]
        poly_m = Polygon(box_m)
        poly_ll = []
        for mx, my in box_m:
            lo, la = transform_coords(mx, my, eff_epsg, EPSG_WGS84)
            poly_ll.append((float(la), float(lo)))
        source_sl = "Privzeti okvir objekta (16 × 12 m)"
        source_en = "Default object box (16 × 12 m)"

    # Ensure preview thumbnail is rendered when requested
    _ensure_patch()
    preview_rgb = _render_footprint_thumbnail(patch_rgb, geo_meta, poly_ll, float(lat), float(lon))

    ext_xy = [(float(x), float(y)) for x, y in list(poly_m.exterior.coords)[:-1]]
    corners_xy = _extract_corner_points(poly_m, max_corners=12)
    corners_ll = []
    for mx, my in corners_xy:
        lo, la = transform_coords(mx, my, eff_epsg, EPSG_WGS84)
        corners_ll.append((float(la), float(lo)))

    cent = poly_m.centroid
    c_lon, c_lat = transform_coords(float(cent.x), float(cent.y), eff_epsg, EPSG_WGS84)

    return {
        "ok": True,
        "target_epsg": eff_epsg,
        "center_lat": float(c_lat),
        "center_lon": float(c_lon),
        "center_xy": (float(cent.x), float(cent.y)),
        "polygon_latlon": poly_ll,
        "polygon_local_xy": ext_xy,
        "area_m2": round(float(poly_m.area), 1),
        "perimeter_m": round(float(poly_m.length), 1),
        "corner_points_xy": corners_xy,
        "corner_points_latlon": corners_ll,
        "source": source_sl,
        "source_sl": source_sl,
        "source_en": source_en,
        "preview_overlay_rgb": preview_rgb,
    }


def _sample_grid_scalar(
    grid: np.ndarray,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    e: float,
    n: float,
    default: float = 0.0,
) -> float:
    """Fast O(1) nearest-cell sample from a 2D metric raster."""
    if grid is None or grid.size == 0 or x_coords.size < 2 or y_coords.size < 2:
        return float(default)
    x0, x1 = float(x_coords[0]), float(x_coords[-1])
    y0, y1 = float(y_coords[0]), float(y_coords[-1])
    ix = int(np.clip(round((e - x0) / (x1 - x0) * (x_coords.size - 1)), 0, x_coords.size - 1)) if x1 != x0 else 0
    iy = int(np.clip(round((n - y0) / (y1 - y0) * (y_coords.size - 1)), 0, y_coords.size - 1)) if y1 != y0 else 0
    v = float(grid[iy, ix])
    return v if math.isfinite(v) else float(default)


def _estimate_local_svf_grid(
    obs_h_grid: np.ndarray,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    *,
    ant_height_m: float = 1.60,
    max_search_m: float = 120.0,
) -> np.ndarray:
    """Fast approximate SVF [%] grid (0..100) from local obstacle height grid when no precomputed SVF is provided."""
    gh, gw = obs_h_grid.shape
    dx = abs(float(x_coords[1] - x_coords[0])) if x_coords.size >= 2 else 5.0
    oh = np.nan_to_num(obs_h_grid.astype(np.float32), nan=0.0)
    # Sample 16 azimuth directions at 5 radii for instant vectorized sky-view approximation
    radii_m = np.array([8.0, 16.0, 30.0, 55.0, min(95.0, max_search_m)], dtype=np.float32)
    azs = np.linspace(0.0, 2.0 * math.pi, 16, endpoint=False)
    cos_sq_sum = np.zeros((gh, gw), dtype=np.float32)
    yy, xx = np.meshgrid(np.arange(gh, dtype=np.float32), np.arange(gw, dtype=np.float32), indexing="ij")
    y_desc = bool(y_coords.size >= 2 and y_coords[-1] < y_coords[0])

    for az in azs:
        max_tan = np.zeros((gh, gw), dtype=np.float32)
        ux = math.sin(az)
        uy = -math.cos(az) if y_desc else math.cos(az)
        for r_m in radii_m:
            sx = np.clip(np.rint(xx + (ux * r_m / dx)).astype(np.int32), 0, gw - 1)
            sy = np.clip(np.rint(yy + (uy * r_m / dx)).astype(np.int32), 0, gh - 1)
            dh = np.maximum(oh[sy, sx] - float(ant_height_m), 0.0)
            max_tan = np.maximum(max_tan, dh / float(r_m))
        # cos^2(el) = 1 / (1 + tan^2(el)) -> SVF contribution = 1 - sin^2(el) = cos^2(el)
        cos_sq_sum += 1.0 / (1.0 + max_tan * max_tan)

    svf = np.clip((cos_sq_sum / float(len(azs))) * 100.0, 0.0, 100.0)
    # Inside obstacles (oh >= 2.5 m), SVF is heavily degraded
    svf = np.where(oh >= 2.5, np.minimum(svf, 25.0), svf)
    return svf.astype(np.float32)


def build_candidate_pool(
    object_footprint: dict[str, Any],
    ground_h_grid: np.ndarray,
    obs_h_grid: np.ndarray,
    obs_cls_grid: np.ndarray | None,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    *,
    svf_grid: np.ndarray | None = None,
    survey_area_polygon_xy: Sequence[tuple[float, float]] | None = None,
    search_radius_m: float = 120.0,
    min_dist_from_object_m: float = 6.0,
    max_candidates: int = 84,
    h_inst_m: float = 1.60,
    h_target_m: float = 1.40,
) -> dict[str, Any]:
    """Build a terrain/obstacle-filtered pool of candidate network stations with precomputed LoS matrices."""
    from gnss_plan import compute_3d_tachymetry_los

    obj_xy = object_footprint.get("polygon_local_xy") or []
    obj_poly = Polygon(obj_xy) if len(obj_xy) >= 3 else Point(object_footprint["center_xy"]).buffer(8.0)
    if not obj_poly.is_valid:
        obj_poly = obj_poly.buffer(0)
    excl_poly = obj_poly.buffer(max(2.0, float(min_dist_from_object_m)))

    cx, cy = float(obj_poly.centroid.x), float(obj_poly.centroid.y)
    corners_xy: list[tuple[float, float]] = list(object_footprint.get("corner_points_xy") or _extract_corner_points(obj_poly, 12))

    # Optional outer survey polygon
    area_poly = None
    if survey_area_polygon_xy and len(survey_area_polygon_xy) >= 3:
        ap = Polygon(survey_area_polygon_xy)
        if not ap.is_valid:
            ap = ap.buffer(0)
        if isinstance(ap, Polygon) and not ap.is_empty:
            area_poly = ap

    eff_r = max(35.0, min(260.0, float(search_radius_m)))
    min_x_g, max_x_g = float(np.min(x_coords)), float(np.max(x_coords))
    min_y_g, max_y_g = float(np.min(y_coords)), float(np.max(y_coords))

    # Compute terrain slope grid (degrees) from ground_h_grid
    dx_g = abs(float(x_coords[1] - x_coords[0])) if x_coords.size >= 2 else 5.0
    dy_g = abs(float(y_coords[1] - y_coords[0])) if y_coords.size >= 2 else 5.0
    gh_clean = np.nan_to_num(ground_h_grid.astype(np.float32), nan=float(np.nanmedian(ground_h_grid) if np.isfinite(ground_h_grid).any() else 300.0))
    gy_grad, gx_grad = np.gradient(gh_clean, max(0.5, dy_g), max(0.5, dx_g))
    slope_deg_grid = np.degrees(np.arctan(np.hypot(gx_grad, gy_grad))).astype(np.float32)

    eff_svf_grid = (
        np.asarray(svf_grid, dtype=np.float32)
        if (svf_grid is not None and np.asarray(svf_grid).shape == obs_h_grid.shape)
        else _estimate_local_svf_grid(obs_h_grid, x_coords, y_coords, ant_height_m=h_inst_m)
    )

    oc_arr = (
        np.asarray(obs_cls_grid, dtype=np.uint8)
        if obs_cls_grid is not None
        else np.zeros_like(obs_h_grid, dtype=np.uint8)
    )

    # Strict >= 2.5 m roof exclusion buffer around ALL buildings (target + neighboring roofs!)
    import cv2

    oh_clean = np.nan_to_num(obs_h_grid.astype(np.float32), nan=0.0)
    is_solid_bldg = ((oh_clean >= 2.5) & (oc_arr != 1) & (oc_arr != 3)).astype(np.uint8)
    buf_cells = max(1, int(math.ceil(2.5 / max(1.0, min(dx_g, dy_g)))))
    struct_k = np.ones((2 * buf_cells + 1, 2 * buf_cells + 1), dtype=np.uint8)
    bldg_excl_mask = cv2.dilate(is_solid_bldg, struct_k, iterations=1) > 0

    # Dense 5 m candidate sampling around the object (prioritizing 6..65 m ring)
    spacing = 5.0 if eff_r <= 140.0 else max(6.0, min(10.0, eff_r / 20.0))
    xs = np.arange(max(min_x_g + 4.0, cx - eff_r), min(max_x_g - 4.0, cx + eff_r) + 1e-6, spacing)
    ys = np.arange(max(min_y_g + 4.0, cy - eff_r), min(max_y_g - 4.0, cy + eff_r) + 1e-6, spacing)

    raw_cands: list[dict[str, Any]] = []
    for y_v in ys:
        for x_v in xs:
            xf, yf = float(x_v), float(y_v)
            if math.hypot(xf - cx, yf - cy) > eff_r:
                continue
            pt = Point(xf, yf)
            if excl_poly.contains(pt):
                continue
            if area_poly is not None and not area_poly.contains(pt):
                continue

            # Strictly forbid any cell on or within 2.5 m of ANY building roof or water
            if _sample_grid_scalar(bldg_excl_mask.astype(np.uint8), x_coords, y_coords, xf, yf, default=0.0) >= 0.5:
                continue
            obs_h = _sample_grid_scalar(oh_clean, x_coords, y_coords, xf, yf, default=0.0)
            obs_c = int(round(_sample_grid_scalar(oc_arr, x_coords, y_coords, xf, yf, default=0.0)))
            is_veg = obs_c in (1, 3)
            if (not is_veg and obs_h >= 2.5) or obs_c == 4:
                continue

            slp = _sample_grid_scalar(slope_deg_grid, x_coords, y_coords, xf, yf, default=0.0)
            if slp > 28.0:
                continue

            svf_val = _sample_grid_scalar(eff_svf_grid, x_coords, y_coords, xf, yf, default=75.0)
            h_g = _sample_grid_scalar(gh_clean, x_coords, y_coords, xf, yf, default=300.0)
            dist_obj = float(obj_poly.distance(pt))
            az_deg = (math.degrees(math.atan2(xf - cx, yf - cy)) + 360.0) % 360.0

            # Priority score for thinning: strong preference for compact 6..65 m ring around object + high SVF
            if 6.0 <= dist_obj <= 45.0:
                prox_bonus = 30.0
            elif 45.0 < dist_obj <= 65.0:
                prox_bonus = 20.0
            else:
                prox_bonus = max(-20.0, 10.0 - (dist_obj - 65.0) * 0.4)
            veg_pen = -18.0 if (is_veg and obs_h >= 2.5) else 0.0
            raw_cands.append(
                {
                    "e": xf,
                    "n": yf,
                    "h_ground": h_g,
                    "svf_pct": round(float(np.clip(svf_val, 0.0, 100.0)), 1),
                    "slope_deg": round(slp, 1),
                    "dist_obj_m": round(dist_obj, 1),
                    "az_deg": round(az_deg, 1),
                    "priority": svf_val + prox_bonus + veg_pen - 0.5 * slp,
                }
            )

    # Spatially & angularly stratified selection up to max_candidates (12 azimuth sectors of 30 deg)
    eff_max_cands = min(int(max_candidates), 72)
    if len(raw_cands) > eff_max_cands:
        selected: list[dict[str, Any]] = []
        per_sector = max(4, eff_max_cands // 12)
        buckets: dict[int, list[dict[str, Any]]] = {k: [] for k in range(12)}
        for c in raw_cands:
            sec = int(c["az_deg"] // 30.0) % 12
            buckets[sec].append(c)
        for sec in range(12):
            b_sorted = sorted(buckets[sec], key=lambda item: item["priority"], reverse=True)
            picked: list[dict[str, Any]] = []
            for item in b_sorted:
                if len(picked) >= per_sector:
                    break
                if all(math.hypot(item["e"] - p["e"], item["n"] - p["n"]) >= max(6.5, spacing * 1.1) for p in picked):
                    picked.append(item)
            selected.extend(picked)
        if len(selected) < eff_max_cands:
            used_xy = {(c["e"], c["n"]) for c in selected}
            rem = [c for c in sorted(raw_cands, key=lambda item: item["priority"], reverse=True) if (c["e"], c["n"]) not in used_xy]
            selected.extend(rem[: eff_max_cands - len(selected)])
        cands = selected[:eff_max_cands]
    else:
        cands = raw_cands

    n_c = len(cands)
    n_k = len(corners_xy)

    # Precompute 3-state LoS from each candidate to each object corner/facade midpoint (0=blocked, 1=under_canopy, 2=clear)
    corner_los = np.zeros((n_c, n_k), dtype=np.uint8)
    corner_az = np.zeros((n_c, n_k), dtype=np.float32)
    corner_dist = np.zeros((n_c, n_k), dtype=np.float32)

    outward_corners: list[tuple[float, float]] = []
    for kx, ky in corners_xy:
        vx, vy = kx - cx, ky - cy
        vl = math.hypot(vx, vy)
        if vl > 1e-3:
            outward_corners.append((kx + 0.75 * vx / vl, ky + 0.75 * vy / vl))
        else:
            outward_corners.append((kx, ky))

    for i, c in enumerate(cands):
        ce, cn = c["e"], c["n"]
        for k, (kx, ky) in enumerate(outward_corners):
            d_ck = math.hypot(kx - ce, ky - cn)
            corner_dist[i, k] = d_ck
            corner_az[i, k] = (math.degrees(math.atan2(kx - ce, ky - cn)) + 360.0) % 360.0
            if d_ck > 220.0:
                continue
            los_r = compute_3d_tachymetry_los(
                ce, cn, h_inst_m,
                kx, ky, h_target_m,
                gh_clean, obs_h_grid, oc_arr, x_coords, y_coords,
                step_m=3.0,
            )
            st_s = str(los_r.get("los_state") or ("clear" if los_r.get("vidno") else "blocked"))
            corner_los[i, k] = 2 if st_s == "clear" else (1 if st_s == "under_canopy" else 0)

    # Precompute pairwise 3-state LoS between candidates (0=blocked, 1=under_canopy, 2=clear)
    pair_los = np.zeros((n_c, n_c), dtype=np.uint8)
    pair_dist = np.zeros((n_c, n_c), dtype=np.float32)
    for i in range(n_c):
        ei, ni = cands[i]["e"], cands[i]["n"]
        for j in range(i + 1, n_c):
            ej, nj = cands[j]["e"], cands[j]["n"]
            dij = math.hypot(ej - ei, nj - ni)
            pair_dist[i, j] = pair_dist[j, i] = dij
            if dij < 10.0 or dij > 280.0:
                continue
            los_ij = compute_3d_tachymetry_los(
                ei, ni, h_inst_m,
                ej, nj, h_inst_m,
                gh_clean, obs_h_grid, oc_arr, x_coords, y_coords,
                step_m=3.5,
            )
            st_ij = str(los_ij.get("los_state") or ("clear" if los_ij.get("vidno") else "blocked"))
            code_ij = 2 if st_ij == "clear" else (1 if st_ij == "under_canopy" else 0)
            pair_los[i, j] = pair_los[j, i] = code_ij

    return {
        "candidates": cands,
        "corners_xy": corners_xy,
        "corner_los": corner_los,
        "corner_az": corner_az,
        "corner_dist": corner_dist,
        "pair_los": pair_los,
        "pair_dist": pair_dist,
        "svf_grid": eff_svf_grid,
        "ground_h_grid": gh_clean,
        "obj_axis_deg": _object_principal_axis_deg(obj_poly),
    }


def _check_graph_connected(n_nodes: int, edges: Sequence[tuple[int, int, str]]) -> bool:
    """Return True if all ``n_nodes`` form a single connected component."""
    if n_nodes <= 1:
        return True
    adj: list[list[int]] = [[] for _ in range(n_nodes)]
    for u, v, _st in edges:
        adj[u].append(v)
        adj[v].append(u)
    visited = [False] * n_nodes
    stack = [0]
    visited[0] = True
    while stack:
        cur = stack.pop()
        for nb in adj[cur]:
            if not visited[nb]:
                visited[nb] = True
                stack.append(nb)
    return all(visited)


def adjust_geodetic_network_qxx(
    stations_xy: Sequence[tuple[float, float]],
    edges: Sequence[tuple[int, int, str]],
    gnss_indices: Sequence[int],
    *,
    sigma_dist_mm: float = 2.0,
    sigma_dist_ppm: float = 2.0,
    sigma_dir_arcsec: float = 3.0,
    gnss_svf_pcts: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Perform exact 2D Gauss-Markov hybrid GNSS + tachymetry least-squares adjustment (Qxx).

    Parameters
    ----------
    stations_xy : sequence of (E, N) in meters
    edges : sequence of (i, j, los_state) with ``los_state`` in ``{"clear", "under_canopy"}``
    gnss_indices : indices of stations acting as weighted GNSS datum points (at least 2 recommended)
    sigma_dist_mm, sigma_dist_ppm : total-station EDM accuracy (default 2 mm + 2 ppm)
    sigma_dir_arcsec : horizontal direction standard deviation in arcseconds (default 3")
    gnss_svf_pcts : optional per-station Sky-View Factor [%] to scale GNSS datum precision
    """
    n_sta = len(stations_xy)
    if n_sta < 2:
        return {
            "ok": False,
            "is_connected": False,
            "stations": [],
            "mean_mp_mm": 999.0,
            "max_mp_mm": 999.0,
            "mean_a_mm": 999.0,
            "degrees_of_freedom": 0,
            "n_obs": 0,
            "n_unknowns": 0,
            "gnss_datum_count": len(gnss_indices),
        }

    # Filter unique undirected edges (i < j)
    clean_edges: list[tuple[int, int, str]] = []
    seen_e: set[tuple[int, int]] = set()
    dir_stations: set[int] = set()
    for u_raw, v_raw, st_raw in edges:
        u, v = (int(u_raw), int(v_raw)) if int(u_raw) < int(v_raw) else (int(v_raw), int(u_raw))
        if u == v or u < 0 or v >= n_sta or (u, v) in seen_e:
            continue
        st_s = str(st_raw)
        if st_s not in ("clear", "under_canopy"):
            continue
        seen_e.add((u, v))
        clean_edges.append((u, v, st_s))
        dir_stations.add(u)
        dir_stations.add(v)

    is_conn = _check_graph_connected(n_sta, clean_edges)

    # Unknown layout: [dE_0, dN_0, ..., dE_{N-1}, dN_{N-1}, dz_{k0}, dz_{k1}, ...]
    dir_sta_list = sorted(dir_stations)
    dir_col_map = {sta_i: 2 * n_sta + idx for idx, sta_i in enumerate(dir_sta_list)}
    n_unk = 2 * n_sta + len(dir_sta_list)

    # Build normal equations N_eq = A^T P A directly (fast, O(n_obs), tiny memory)
    n_eq = np.zeros((n_unk, n_unk), dtype=np.float64)
    n_obs = 0

    sig_dir_rad_base = max(0.2, float(sigma_dir_arcsec)) * ARCSEC_TO_RAD
    sig_d0_m = max(0.1, float(sigma_dist_mm)) * 1e-3
    sig_ppm = max(0.0, float(sigma_dist_ppm)) * 1e-6

    def _add_obs(cols: Sequence[int], vals: Sequence[float], sigma: float) -> None:
        nonlocal n_obs
        w = 1.0 / max(1e-18, float(sigma) * float(sigma))
        m = len(cols)
        for a_i in range(m):
            ca, va = cols[a_i], vals[a_i]
            n_eq[ca, ca] += w * va * va
            for b_i in range(a_i + 1, m):
                cb, vb = cols[b_i], vals[b_i]
                wv = w * va * vb
                n_eq[ca, cb] += wv
                n_eq[cb, ca] += wv
        n_obs += 1

    # 1. Terrestrial distance & reciprocal horizontal direction observations
    for u, v, st_s in clean_edges:
        eu, nu = float(stations_xy[u][0]), float(stations_xy[u][1])
        ev, nv = float(stations_xy[v][0]), float(stations_xy[v][1])
        de = ev - eu
        dn = nv - nu
        dist = math.hypot(de, dn)
        if dist < 1.0:
            continue
        w_canopy = 1.5 if st_s == "under_canopy" else 1.0

        # Distance observation d_uv
        sig_d = (sig_d0_m + sig_ppm * dist) * w_canopy
        _add_obs(
            (2 * u, 2 * u + 1, 2 * v, 2 * v + 1),
            (-de / dist, -dn / dist, de / dist, dn / dist),
            sig_d,
        )

        # Horizontal direction u -> v (azimuth = atan2(dE, dN), obs = az - z_u)
        d2 = dist * dist
        sig_a = sig_dir_rad_base * w_canopy
        _add_obs(
            (2 * u, 2 * u + 1, 2 * v, 2 * v + 1, dir_col_map[u]),
            (-dn / d2, de / d2, dn / d2, -de / d2, -1.0),
            sig_a,
        )

        # Reciprocal horizontal direction v -> u (dE_vu = -de, dN_vu = -dn)
        _add_obs(
            (2 * v, 2 * v + 1, 2 * u, 2 * u + 1, dir_col_map[v]),
            (dn / d2, -de / d2, -dn / d2, de / d2, -1.0),
            sig_a,
        )

    # 2. Weighted GNSS datum observations (E_k, N_k) on selected open-sky stations
    gnss_set = sorted({int(i) for i in gnss_indices if 0 <= int(i) < n_sta})
    for gi in gnss_set:
        svf_g = float(gnss_svf_pcts[gi]) if (gnss_svf_pcts is not None and gi < len(gnss_svf_pcts)) else 85.0
        if svf_g >= 85.0:
            sig_g_m = 0.015  # 15 mm RTK/static open sky
        elif svf_g >= 75.0:
            sig_g_m = 0.020  # 20 mm good sky
        elif svf_g >= 65.0:
            sig_g_m = 0.025  # 25 mm moderate sky
        else:
            sig_g_m = 0.035  # 35 mm degraded sky
        _add_obs((2 * gi,), (1.0,), sig_g_m)
        _add_obs((2 * gi + 1,), (1.0,), sig_g_m)

    # Solve Qxx = N_eq^{-1} with rank/conditioning safeguard
    well_cond = True
    try:
        cond_val = float(np.linalg.cond(n_eq))
        if not math.isfinite(cond_val) or cond_val > 1e13:
            well_cond = False
            qxx = np.linalg.pinv(n_eq, rcond=1e-11)
        else:
            qxx = np.linalg.inv(n_eq)
    except np.linalg.LinAlgError:
        well_cond = False
        qxx = np.linalg.pinv(n_eq, rcond=1e-11)

    sta_stats: list[dict[str, Any]] = []
    mp_vals: list[float] = []
    a_vals: list[float] = []
    for i in range(n_sta):
        q_ee = max(0.0, float(qxx[2 * i, 2 * i]))
        q_nn = max(0.0, float(qxx[2 * i + 1, 2 * i + 1]))
        q_en = float(qxx[2 * i, 2 * i + 1])

        # Exact closed-form 2x2 error ellipse eigenvalues & geodetic azimuth from North
        tr_half = 0.5 * (q_ee + q_nn)
        disc = math.hypot(0.5 * (q_nn - q_ee), q_en)
        lam1 = max(0.0, tr_half + disc)
        lam2 = max(0.0, tr_half - disc)

        a_1s_mm = math.sqrt(lam1) * 1000.0
        b_1s_mm = math.sqrt(lam2) * 1000.0
        a_95_mm = a_1s_mm * CHI2_95_SCALE_2D
        b_95_mm = b_1s_mm * CHI2_95_SCALE_2D
        mp_mm = math.sqrt(q_ee + q_nn) * 1000.0
        # Geodetic azimuth of semi-major axis clockwise from North: 0.5 * atan2(2*q_EN, q_NN - q_EE) mod 180°
        if disc < 1e-18:
            theta_deg = 0.0
        else:
            theta_deg = (0.5 * math.degrees(math.atan2(2.0 * q_en, q_nn - q_ee)) + 180.0) % 180.0

        # Cap numerical blow-up for disconnected nodes
        if not is_conn and mp_mm > 500.0:
            mp_mm = min(mp_mm, 999.9)
            a_1s_mm = min(a_1s_mm, 999.9)
            b_1s_mm = min(b_1s_mm, 999.9)
            a_95_mm = min(a_95_mm, 999.9)
            b_95_mm = min(b_95_mm, 999.9)

        mp_vals.append(mp_mm)
        a_vals.append(a_1s_mm)
        sta_stats.append(
            {
                "index": i,
                "is_gnss_datum": i in gnss_set,
                "a_mm": round(a_1s_mm, 2),
                "b_mm": round(b_1s_mm, 2),
                "a95_mm": round(a_95_mm, 2),
                "b95_mm": round(b_95_mm, 2),
                "theta_deg": round(theta_deg, 1),
                "mp_mm": round(mp_mm, 2),
                "q_ee_m2": q_ee,
                "q_nn_m2": q_nn,
                "q_en_m2": q_en,
            }
        )

    dof = max(0, int(n_obs - n_unk))
    return {
        "ok": True,
        "is_connected": bool(is_conn),
        "well_conditioned": bool(well_cond),
        "stations": sta_stats,
        "mean_mp_mm": round(float(np.mean(mp_vals)), 2),
        "max_mp_mm": round(float(np.max(mp_vals)), 2),
        "mean_a_mm": round(float(np.mean(a_vals)), 2),
        "degrees_of_freedom": dof,
        "n_obs": int(n_obs),
        "n_unknowns": int(n_unk),
        "n_edges": len(clean_edges),
        "gnss_datum_count": len(gnss_set),
    }


def _evaluate_object_corner_coverage(
    cand_indices: Sequence[int],
    corner_los: np.ndarray,
    corner_az: np.ndarray,
) -> tuple[float, list[int], int]:
    """Compute % of object corners seen by >= 2 stations with good intersection angle (30..150 deg).

    Returns ``(coverage_pct, visible_corners_per_station, n_corners_covered_2ray)``.
    """
    n_k = int(corner_los.shape[1]) if corner_los.ndim == 2 else 0
    if n_k == 0 or not cand_indices:
        return 0.0, [0] * len(cand_indices), 0

    per_sta_vis = [int(np.sum(corner_los[ci] > 0)) for ci in cand_indices]
    covered_2ray = 0
    for k in range(n_k):
        vis_azs = [float(corner_az[ci, k]) for ci in cand_indices if corner_los[ci, k] > 0]
        if len(vis_azs) < 2:
            continue
        good_angle = False
        for a_i in range(len(vis_azs)):
            for b_i in range(a_i + 1, len(vis_azs)):
                diff = abs(vis_azs[a_i] - vis_azs[b_i]) % 360.0
                if diff > 180.0:
                    diff = 360.0 - diff
                if 28.0 <= diff <= 152.0:
                    good_angle = True
                    break
            if good_angle:
                break
        if good_angle:
            covered_2ray += 1

    cov_pct = 100.0 * float(covered_2ray) / float(n_k)
    return round(cov_pct, 1), per_sta_vis, covered_2ray


def _angular_encirclement_score(az_degs: Sequence[float]) -> float:
    """Measure how evenly stations encircle the object (0..100, 100 = perfect 360° spread)."""
    if len(az_degs) < 2:
        return 0.0
    s_az = sorted(float(a) % 360.0 for a in az_degs)
    gaps = [s_az[i + 1] - s_az[i] for i in range(len(s_az) - 1)]
    gaps.append((360.0 - s_az[-1]) + s_az[0])
    max_gap = max(gaps)
    ideal_gap = 360.0 / float(len(s_az))
    return float(np.clip(100.0 * (1.0 - max(0.0, max_gap - ideal_gap) / 240.0), 0.0, 100.0))


def build_error_ellipse_polygon_latlon(
    e_m: float,
    n_m: float,
    a_mm: float,
    b_mm: float,
    theta_deg: float,
    target_epsg: str,
    *,
    visual_scale: float = 250.0,
    n_pts: int = 36,
) -> list[tuple[float, float]]:
    """Build a rotated WGS84 polygon representing a station's scaled error ellipse for Leaflet."""
    a_m = max(0.35, (float(a_mm) * 1e-3) * float(visual_scale))
    b_m = max(0.20, (float(b_mm) * 1e-3) * float(visual_scale))
    # Cap huge visual ellipses on pathological networks so map stays crisp & readable
    a_m = min(a_m, 32.0)
    b_m = min(b_m, 32.0)
    th_rad = math.radians(float(theta_deg))
    sin_t = math.sin(th_rad)
    cos_t = math.cos(th_rad)

    pts_ll: list[tuple[float, float]] = []
    for k in range(n_pts):
        ang = 2.0 * math.pi * k / float(n_pts)
        u = a_m * math.cos(ang)  # along semi-major axis (azimuth theta_deg from North)
        v = b_m * math.sin(ang)  # along semi-minor axis (azimuth theta_deg + 90°)
        de = u * sin_t + v * cos_t
        dn = u * cos_t - v * sin_t
        lo, la = transform_coords(e_m + de, n_m + dn, target_epsg, EPSG_WGS84)
        pts_ll.append((float(la), float(lo)))
    return pts_ll


def _choose_default_ellipse_scale(stations_qxx: Sequence[dict[str, Any]]) -> int:
    """Choose a clean default ellipse visual scale (100..500, default 250) so 95% ellipses have ~6-10 m radius."""
    ref_a95 = max((float(s.get("a95_mm", 30.0)) for s in stations_qxx), default=30.0)
    if ref_a95 <= 0.1:
        return 250
    target_r_m = 8.0
    raw = target_r_m / (ref_a95 * 1e-3)
    snapped = int(round(raw / 50.0) * 50)
    return int(max(100, min(500, snapped)))


def _make_edge_record(su: dict[str, Any], sv: dict[str, Any], los_state: str) -> dict[str, Any]:
    """Build a complete network sightline record including distance, geodetic azimuth, and 3-state status."""
    de = float(sv["e_m"]) - float(su["e_m"])
    dn = float(sv["n_m"]) - float(su["n_m"])
    d_m = round(math.hypot(de, dn), 1)
    az_d = round((math.degrees(math.atan2(de, dn)) + 360.0) % 360.0, 1)
    is_clr = los_state == "clear"
    return {
        "from_label": str(su["label"]),
        "to_label": str(sv["label"]),
        "from_latlon": (float(su["lat"]), float(su["lon"])),
        "to_latlon": (float(sv["lat"]), float(sv["lon"])),
        "dist_m": d_m,
        "distance_m": d_m,
        "azimuth_deg": az_d,
        "los_state": los_state,
        "los_status": "Vidno" if is_clr else "Pod krošnjami",
        "los_status_en": "Clear" if is_clr else "Under canopy",
    }


def _burn_target_object_into_obstacle_grid(
    object_footprint: dict[str, Any],
    obs_h_grid: np.ndarray,
    obs_cls_grid: np.ndarray,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    target_epsg: str,
    default_height_m: float = 9.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Rasterize the detected or manually drawn target object polygon into ``obs_h_grid`` & ``obs_cls_grid``.

    Guarantees that even when the target building is NOT mapped in OSM, it acts as a solid 3D
    building obstacle (``cls = 2``, ``h >= 9.0 m``) for SVF, candidate exclusion, and 3D LoS!
    """
    h_out = np.asarray(obs_h_grid, dtype=np.float32).copy()
    c_out = np.asarray(obs_cls_grid, dtype=np.uint8).copy()
    gh, gw = h_out.shape[:2]
    if gh < 2 or gw < 2 or x_coords.size != gw or y_coords.size != gh:
        return h_out, c_out

    poly_xy = object_footprint.get("polygon_xy")
    if not poly_xy and object_footprint.get("polygon_latlon"):
        poly_xy = [
            transform_coords(float(lo), float(la), EPSG_WGS84, target_epsg)
            for la, lo in object_footprint["polygon_latlon"]
        ]
    if not poly_xy or len(poly_xy) < 3:
        return h_out, c_out

    x0, x1 = float(x_coords[0]), float(x_coords[-1])
    y0, y1 = float(y_coords[0]), float(y_coords[-1])
    if abs(x1 - x0) < 1e-6 or abs(y1 - y0) < 1e-6:
        return h_out, c_out

    pts_px = []
    for px_e, px_n in poly_xy:
        ci = int(round(((float(px_e) - x0) / (x1 - x0)) * float(gw - 1)))
        ri = int(round(((float(px_n) - y0) / (y1 - y0)) * float(gh - 1)))
        pts_px.append([ci, ri])
    poly_i32 = np.asarray(pts_px, dtype=np.int32).reshape((-1, 1, 2))

    import cv2

    obj_mask = np.zeros((gh, gw), dtype=np.uint8)
    cv2.fillPoly(obj_mask, [poly_i32], 255)
    cent = object_footprint.get("center_xy")
    if cent is not None:
        cc = int(round(((float(cent[0]) - x0) / (x1 - x0)) * float(gw - 1)))
        rc = int(round(((float(cent[1]) - y0) / (y1 - y0)) * float(gh - 1)))
        if 0 <= rc < gh and 0 <= cc < gw:
            obj_mask[rc, cc] = 255

    m_bool = obj_mask > 0
    if not np.any(m_bool):
        return h_out, c_out

    nearby_b = h_out[(c_out == 2) & (h_out >= 3.0) & (~m_bool)]
    est_h = float(np.clip(float(np.median(nearby_b)), 6.0, 16.0)) if nearby_b.size >= 4 else float(default_height_m)
    h_out[m_bool] = np.maximum(h_out[m_bool], est_h)
    c_out[m_bool] = 2
    return h_out, c_out


def optimize_network_around_object(
    object_footprint: dict[str, Any],
    *,
    n_stations: int = 5,
    search_radius_m: float = 120.0,
    min_dist_from_object_m: float = 6.0,
    tachymeter_preset: str = '3"',
    h_inst_m: float = 1.60,
    auto_lidar: bool = True,
    survey_area_polygon_xy: Sequence[tuple[float, float]] | None = None,
    prebuilt_grid: dict[str, Any] | None = None,
    max_iterations: int = 160,
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Design and optimize an object-centric hybrid GNSS + tachymetry geodetic network via Qxx."""
    t_start = time.perf_counter()
    n_sta = max(3, min(10, int(n_stations)))
    sig_dir, sig_d0, sig_ppm = TACHYMETER_PRESETS.get(str(tachymeter_preset), TACHYMETER_PRESETS['3"'])
    target_epsg = str(object_footprint.get("target_epsg") or EPSG_D96_TM)
    c_lat = float(object_footprint["center_lat"])
    c_lon = float(object_footprint["center_lon"])
    cent_e, cent_n = float(object_footprint["center_xy"][0]), float(object_footprint["center_xy"][1])

    def _prog(frac: float, msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(float(frac), str(msg))
            except Exception:
                pass

    # --- 1. Build or reuse unified 3D terrain + obstacle grid ---
    open_sky_overlay_uri: str | None = None
    open_sky_bounds_4326: list[list[float]] | None = None
    model_source_sl = "OSM stavbe & drevesa (5 m) + Copernicus DEM"
    os_info_cached: dict[str, Any] | None = None
    s2_info_cached: dict[str, Any] = {}
    terrain_mask_cached = np.zeros(72, dtype=np.float64)

    if isinstance(prebuilt_grid, dict):
        x_coords = np.asarray(prebuilt_grid["x_coords"], dtype=np.float64)
        y_coords = np.asarray(prebuilt_grid["y_coords"], dtype=np.float64)
        ground_h_grid = np.asarray(prebuilt_grid["ground_h_grid"], dtype=np.float32)
        obs_h_grid = np.asarray(prebuilt_grid["obs_h_grid"], dtype=np.float32)
        obs_cls_grid = np.asarray(
            prebuilt_grid.get("obs_cls_grid", np.zeros_like(obs_h_grid, dtype=np.uint8)),
            dtype=np.uint8,
        )
        obs_h_grid, obs_cls_grid = _burn_target_object_into_obstacle_grid(
            object_footprint, obs_h_grid, obs_cls_grid, x_coords, y_coords, target_epsg
        )
        svf_grid_pre = prebuilt_grid.get("svf_grid")
        model_source_sl = str(prebuilt_grid.get("source_label") or "Sintetični 3D model (test)")
        s2_info_cached = {"landcover_source": model_source_sl}
    else:
        from gnss_plan import (
            classify_surface_obstruction_heights,
            compute_open_sky_suitability_grid,
            fetch_copernicus_dem_mask_and_overlay,
            fetch_sentinel2_obstacle_mask,
        )

        _prog(0.12, "Gradim 3D model terena in ovir okoli objekta...")
        grid_r = max(180.0, min(320.0, float(search_radius_m) + 100.0))

        eff_lidar = None
        if auto_lidar and is_inside_slovenia(c_lat, c_lon):
            try:
                from lidar_gurs import fetch_arso_lidar_tiles

                auto_l = fetch_arso_lidar_tiles(c_lat, c_lon, radius_m=min(320.0, grid_r), res_m=2.0)
                if isinstance(auto_l, dict) and auto_l.get("ok"):
                    eff_lidar = auto_l
            except Exception:
                eff_lidar = None

        terrain_mask_c, dem_h_c, dem_ok, _ = fetch_copernicus_dem_mask_and_overlay(
            c_lat, c_lon, ant_height_m=h_inst_m, radius_m=3000.0, overlay_radius_m=900.0
        )

        _prog(0.32, "Združujem stavbe, krošnje in relief za 3D vidnost (LoS)...")
        s2_u = fetch_sentinel2_obstacle_mask(
            c_lat,
            c_lon,
            ant_height_m=h_inst_m,
            radius_m=grid_r,
            target_epsg=target_epsg,
            lidar_data=eff_lidar,
            lidar_dynamic_update=True,
            use_ortho_ml=True,
        )
        if isinstance(s2_u, dict) and s2_u.get("ok") and s2_u.get("x_coords") is not None:
            x_coords = np.asarray(s2_u["x_coords"], dtype=np.float64)
            y_coords = np.asarray(s2_u["y_coords"], dtype=np.float64)
            if s2_u.get("prebuilt_obs_h") is not None:
                obs_h_grid = np.asarray(s2_u["prebuilt_obs_h"], dtype=np.float32)
                obs_cls_grid = np.asarray(s2_u.get("obs_cls", np.zeros_like(obs_h_grid, dtype=np.uint8)), dtype=np.uint8)
            else:
                obs_h_grid, obs_cls_grid, _ = classify_surface_obstruction_heights(
                    np.asarray(s2_u["ndvi_arr"], dtype=np.float32),
                    np.asarray(s2_u["ndbi_arr"], dtype=np.float32),
                    worldcover_arr=s2_u.get("worldcover_arr"),
                    green_refl=s2_u.get("green_refl"),
                    swir1_refl=s2_u.get("swir1_refl"),
                    osm_bldg_h_arr=s2_u.get("osm_bldg_h_arr"),
                    osm_available=bool(s2_u.get("osm_available", False)),
                    osm_tree_h_arr=s2_u.get("osm_tree_h_arr"),
                    meta_canopy_h_arr=s2_u.get("meta_canopy_h_arr"),
                    cleared_canopy_mask=s2_u.get("cleared_canopy_mask"),
                )
            model_source_sl = f"{s2_u.get('landcover_source') or 'OSM + WorldCover 10 m'} + Copernicus DEM"
            if isinstance(eff_lidar, dict) and eff_lidar.get("ok") and eff_lidar.get("dmr_grid") is not None:
                ground_h_grid = np.asarray(eff_lidar["dmr_grid"], dtype=np.float32)
                if ground_h_grid.shape != obs_h_grid.shape:
                    im_g = Image.fromarray(ground_h_grid, mode="F").resize(
                        (obs_h_grid.shape[1], obs_h_grid.shape[0]), resample=Image.Resampling.BILINEAR
                    )
                    ground_h_grid = np.asarray(im_g, dtype=np.float32)
            else:
                ground_h_grid = np.full(obs_h_grid.shape, float(dem_h_c if dem_ok else 300.0), dtype=np.float32)
        else:
            x_coords = np.arange(cent_e - grid_r, cent_e + grid_r + 1e-6, 5.0, dtype=np.float64)
            y_coords = np.arange(cent_n + grid_r, cent_n - grid_r - 1e-6, -5.0, dtype=np.float64)
            obs_h_grid = np.zeros((y_coords.size, x_coords.size), dtype=np.float32)
            obs_cls_grid = np.zeros((y_coords.size, x_coords.size), dtype=np.uint8)
            ground_h_grid = np.full((y_coords.size, x_coords.size), float(dem_h_c if dem_ok else 300.0), dtype=np.float32)

        # Always burn detected/drawn target object into 3D building grid BEFORE SVF, candidate pool & 3D LoS!
        obs_h_grid, obs_cls_grid = _burn_target_object_into_obstacle_grid(
            object_footprint, obs_h_grid, obs_cls_grid, x_coords, y_coords, target_epsg
        )

        svf_grid_pre = None
        os_info_cached: dict[str, Any] | None = None
        s2_info_cached: dict[str, Any] = dict(s2_u) if isinstance(s2_u, dict) else {}
        terrain_mask_cached = np.asarray(terrain_mask_c, dtype=np.float64)
        try:
            ndvi_dummy = s2_u.get("ndvi_arr") if isinstance(s2_u, dict) and s2_u.get("ndvi_arr") is not None else np.zeros_like(obs_h_grid, dtype=np.float32)
            ndbi_dummy = s2_u.get("ndbi_arr") if isinstance(s2_u, dict) and s2_u.get("ndbi_arr") is not None else np.zeros_like(obs_h_grid, dtype=np.float32)
            os_info = compute_open_sky_suitability_grid(
                ndvi_arr=ndvi_dummy,
                ndbi_arr=ndbi_dummy,
                x_coords=x_coords,
                y_coords=y_coords,
                station_e=cent_e,
                station_n=cent_n,
                terrain_mask_deg=terrain_mask_c,
                cutoff_deg=10.0,
                ant_height_m=h_inst_m,
                target_epsg=target_epsg,
                prebuilt_obs_h=obs_h_grid,
                prebuilt_obs_cls=obs_cls_grid,
                prebuilt_lc_source=model_source_sl,
            )
            if isinstance(os_info, dict):
                os_info_cached = dict(os_info)
                open_sky_overlay_uri = os_info.get("open_sky_overlay_uri")
                open_sky_bounds_4326 = os_info.get("open_sky_bounds_4326") or os_info.get("overlay_bounds_4326")
                if os_info.get("svf_pct_grid") is not None:
                    svf_grid_pre = np.asarray(os_info["svf_pct_grid"], dtype=np.float32)
                elif os_info.get("svf_grid") is not None:
                    svf_grid_pre = np.asarray(os_info["svf_grid"], dtype=np.float32)
        except Exception:
            pass

    # --- 2. Build candidate pool with strict >= 2.5 m roof exclusion & precomputed LoS ---
    _prog(0.55, "Iščem primerna stojišča okoli vseh strani objekta in računam 3D vidnost...")
    pool = build_candidate_pool(
        object_footprint,
        ground_h_grid,
        obs_h_grid,
        obs_cls_grid,
        x_coords,
        y_coords,
        svf_grid=svf_grid_pre,
        survey_area_polygon_xy=survey_area_polygon_xy,
        search_radius_m=search_radius_m,
        min_dist_from_object_m=min_dist_from_object_m,
        max_candidates=72,
        h_inst_m=h_inst_m,
    )
    cands: list[dict[str, Any]] = pool["candidates"]
    n_c = len(cands)
    if n_c < n_sta:
        return {
            "ok": False,
            "error": (
                f"Najdenih je le {n_c} primernih prostih stojišč (zahtevanih {n_sta}). "
                f"Povečajte radij iskanja ali zmanjšajte minimalni odmik od objekta."
            ),
            "object_footprint": object_footprint,
        }

    pair_los: np.ndarray = pool["pair_los"]
    pair_dist: np.ndarray = pool["pair_dist"]
    corner_los: np.ndarray = pool["corner_los"]
    corner_az: np.ndarray = pool["corner_az"]
    svf_grid_eff: np.ndarray = pool["svf_grid"]
    gh_eff: np.ndarray = pool["ground_h_grid"]
    obj_axis_deg: float = float(pool.get("obj_axis_deg", 0.0))

    # Helper to evaluate any candidate subset: 360° encirclement + closed ring + 2-ray facade coverage + Qxx
    def _eval_subset(
        idxs: Sequence[int],
    ) -> tuple[float, dict[str, Any], float, list[int], list[tuple[int, int, str]], list[int], dict[str, Any]]:
        sub = list(idxs)
        m = len(sub)
        pts_xy = [(cands[ci]["e"], cands[ci]["n"]) for ci in sub]
        svfs = [float(cands[ci]["svf_pct"]) for ci in sub]
        dists_obj = [float(cands[ci]["dist_obj_m"]) for ci in sub]
        azs = [float(cands[ci]["az_deg"]) % 360.0 for ci in sub]

        # Build visible edges between selected stations
        sub_edges: list[tuple[int, int, str]] = []
        n_clear = 0
        n_canopy = 0
        for a_i in range(m):
            for b_i in range(a_i + 1, m):
                code = int(pair_los[sub[a_i], sub[b_i]])
                if code == 2:
                    sub_edges.append((a_i, b_i, "clear"))
                    n_clear += 1
                elif code == 1:
                    sub_edges.append((a_i, b_i, "under_canopy"))
                    n_canopy += 1

        # Evaluate 360° angular encirclement & consecutive perimeter ring loop (S_0 - S_1 - ... - S_{m-1} - S_0)
        ring_order = sorted(range(m), key=lambda k_i: azs[k_i])
        ring_gaps: list[float] = []
        ring_clear = 0
        ring_canopy = 0
        for r_i in range(m):
            u_r = ring_order[r_i]
            v_r = ring_order[(r_i + 1) % m]
            gap_d = (azs[v_r] - azs[u_r]) % 360.0
            if gap_d <= 1e-6 and m > 1:
                gap_d = 0.0
            ring_gaps.append(gap_d)
            code_r = int(pair_los[sub[u_r], sub[v_r]])
            if code_r == 2:
                ring_clear += 1
            elif code_r == 1:
                ring_canopy += 1

        ideal_gap = 360.0 / float(max(1, m))
        max_gap = max(ring_gaps) if ring_gaps else 360.0
        encirclement_pct = round(
            float(np.clip(100.0 * (1.0 - max(0.0, max_gap - ideal_gap) / max(1.0, 360.0 - ideal_gap)), 0.0, 100.0)),
            1,
        )
        ring_vis_links = ring_clear + ring_canopy
        is_closed_ring = bool(ring_vis_links == m and m >= 3)

        # Pick 2 well-separated high-SVF GNSS datum stations (strictly prefer baseline >= 25 m & opposite sides!)
        best_gnss_pair = sorted(range(m), key=lambda k_i: svfs[k_i], reverse=True)[:2]
        best_g_score = -1e9
        for a_i in range(m):
            for b_i in range(a_i + 1, m):
                d_ab = float(pair_dist[sub[a_i], sub[b_i]])
                vis_ab = int(pair_los[sub[a_i], sub[b_i]])
                az_sep = abs(azs[a_i] - azs[b_i]) % 360.0
                if az_sep > 180.0:
                    az_sep = 360.0 - az_sep
                g_sc = (svfs[a_i] + svfs[b_i]) + (22.0 if vis_ab == 2 else (8.0 if vis_ab == 1 else 0.0))
                if az_sep >= 110.0:
                    g_sc += 55.0
                elif az_sep >= 70.0:
                    g_sc += 35.0
                else:
                    g_sc -= (70.0 - az_sep) * 0.8
                if 25.0 <= d_ab <= 240.0:
                    g_sc += 140.0
                elif d_ab < 25.0:
                    g_sc -= (25.0 - d_ab) * 14.0
                if g_sc > best_g_score:
                    best_g_score = g_sc
                    best_gnss_pair = [a_i, b_i]

        qxx_res = adjust_geodetic_network_qxx(
            pts_xy,
            sub_edges,
            best_gnss_pair,
            sigma_dist_mm=sig_d0,
            sigma_dist_ppm=sig_ppm,
            sigma_dir_arcsec=sig_dir,
            gnss_svf_pcts=svfs,
        )
        cov_pct, per_sta_vis, _ = _evaluate_object_corner_coverage(sub, corner_los, corner_az)

        # Composite geodetic objective (higher is better)
        score = 0.0
        # 1. Hard preference for connected & well-conditioned network
        if qxx_res["is_connected"]:
            score += 550.0
        else:
            score -= 500.0
        if qxx_res.get("well_conditioned"):
            score += 65.0

        # 2. Enforce 360° angular encirclement around ALL free sides of the object
        score += 5.5 * encirclement_pct
        gap_thr = ideal_gap + 30.0
        for g_v in ring_gaps:
            if g_v > gap_thr:
                score -= (g_v - gap_thr) * 16.0

        # 3. Strongly reward closed encircling perimeter traverse (S_0 - S_1 - ... - S_{m-1} - S_0)
        if is_closed_ring:
            score += 300.0
        score += 45.0 * ring_clear + 18.0 * ring_canopy

        # 4. Maximize 2-ray coverage across ALL corners & facade midpoints (target: 100%)
        score += 9.0 * cov_pct

        # 5. Minimize max(mp) & mean(mp) from exact Qxx adjustment
        max_mp = min(200.0, float(qxx_res["max_mp_mm"]))
        mean_mp = min(200.0, float(qxx_res["mean_mp_mm"]))
        score -= 5.0 * max_mp + 2.8 * mean_mp

        # 6. Reward clear cross-diagonals & redundancy (f >= 6)
        score += 18.0 * n_clear + 6.0 * n_canopy
        dof_val = int(qxx_res.get("degrees_of_freedom", 0))
        score += min(18, dof_val) * 4.0
        if dof_val >= 6:
            score += 30.0

        # 7. Compact encircling ring (8..60 m around object) + high SVF on GNSS datum
        gnss_s = set(best_gnss_pair)
        for k_i in range(m):
            d_o = dists_obj[k_i]
            if 8.0 <= d_o <= 55.0:
                score += 16.0
            elif d_o > 75.0 and k_i not in gnss_s:
                score -= (d_o - 75.0) * 1.6
        score += 0.9 * (svfs[best_gnss_pair[0]] + svfs[best_gnss_pair[1]])
        if svfs[best_gnss_pair[0]] >= 70.0 and svfs[best_gnss_pair[1]] >= 70.0:
            score += 40.0

        # 8. Enforce clean minimum inter-station spacing (>= 16 m)
        for a_i in range(m):
            for b_i in range(a_i + 1, m):
                d_ab = float(pair_dist[sub[a_i], sub[b_i]])
                if d_ab < 16.0:
                    score -= (16.0 - d_ab) * 14.0

        ring_meta = {
            "encirclement_pct": encirclement_pct,
            "max_angular_gap_deg": round(float(max_gap), 1),
            "is_closed_ring": is_closed_ring,
            "ring_visible_links": int(ring_vis_links),
        }
        return score, qxx_res, cov_pct, per_sta_vis, sub_edges, best_gnss_pair, ring_meta

    # --- 3. Stage 1: 360° Angular Sector-Balanced Closed-Ring Initialization ---
    _prog(0.72, "Začetna 360° obročna postavitev mreže okoli objekta...")
    sector_width = 360.0 / float(n_sta)
    sector_buckets: list[list[int]] = [[] for _ in range(n_sta)]
    for ci in range(n_c):
        rel_az = (float(cands[ci]["az_deg"]) - obj_axis_deg + 360.0) % 360.0
        s_idx = int(rel_az // sector_width) % n_sta
        sector_buckets[s_idx].append(ci)

    chosen: list[int] = []
    used_init: set[int] = set()
    for s_idx in range(n_sta):
        # Prefer compact candidates (<= 55 m) inside sector; expand to full sector or nearest boundary if blocked
        sec_all = [ci for ci in sector_buckets[s_idx] if ci not in used_init]
        sec_compact = [ci for ci in sec_all if cands[ci]["dist_obj_m"] <= 55.0]
        pool_sec = sec_compact if sec_compact else sec_all
        if not pool_sec:
            # Expand to nearest available candidate to this sector's center azimuth
            target_az = (obj_axis_deg + (s_idx + 0.5) * sector_width) % 360.0
            rem_all = [ci for ci in range(n_c) if ci not in used_init]
            rem_all.sort(
                key=lambda ci: min(abs(cands[ci]["az_deg"] - target_az), 360.0 - abs(cands[ci]["az_deg"] - target_az))
            )
            pool_sec = rem_all[:6]

        best_ci = pool_sec[0]
        best_sc = -1e9
        prev_ci = chosen[-1] if chosen else None
        for ci in pool_sec:
            if any(pair_dist[ci, ex] < 14.0 for ex in chosen):
                continue
            vis_obj = float(np.sum(corner_los[ci] > 0))
            sc_i = 5.0 * vis_obj + 0.45 * cands[ci]["svf_pct"]
            if 8.0 <= cands[ci]["dist_obj_m"] <= 48.0:
                sc_i += 22.0
            if prev_ci is not None:
                c_prev = int(pair_los[ci, prev_ci])
                sc_i += 38.0 if c_prev == 2 else (14.0 if c_prev == 1 else -25.0)
            if s_idx == n_sta - 1 and chosen:
                c_first = int(pair_los[ci, chosen[0]])
                sc_i += 38.0 if c_first == 2 else (14.0 if c_first == 1 else -25.0)
            if sc_i > best_sc:
                best_sc = sc_i
                best_ci = ci
        chosen.append(best_ci)
        used_init.add(best_ci)

    cur_score, cur_qxx, cur_cov, cur_vis, cur_edges, cur_gnss, cur_ring = _eval_subset(chosen)
    init_max_mp = float(cur_qxx["max_mp_mm"])
    init_cov_pct = float(cur_cov)

    best_chosen = list(chosen)
    best_score = cur_score
    best_qxx = cur_qxx
    best_cov = cur_cov
    best_vis = cur_vis
    best_edges = cur_edges
    best_gnss = cur_gnss
    best_ring = cur_ring

    # --- 4. Stage 2: Coordinate Swap / Simulated Annealing Refinement ---
    _prog(0.84, "Optimizacija 360° obroča, pokritosti fasad in Qxx izravnave...")
    rng = np.random.default_rng(42)
    n_iters = max(60, min(240, int(max_iterations)))
    t_init = 32.0
    t_end = 0.8

    for it in range(n_iters):
        if time.perf_counter() - t_start > 5.5 and it >= 65:
            break
        pos_swap = int(rng.integers(0, n_sta))
        cur_set = set(chosen)
        # Anchor each station to its own angular sector whenever valid ground candidates exist there,
        # preventing one-sided clustering even when a neighboring house pushes a station 20–45 m out!
        own_sec = [ci for ci in sector_buckets[pos_swap] if ci not in cur_set]
        if own_sec and float(rng.random()) < 0.85:
            avail = own_sec
        elif sector_buckets[pos_swap]:
            adj_pool = (
                sector_buckets[pos_swap]
                + sector_buckets[(pos_swap - 1) % n_sta]
                + sector_buckets[(pos_swap + 1) % n_sta]
            )
            avail = [ci for ci in adj_pool if ci not in cur_set]
        else:
            avail = []
        if not avail:
            avail = [ci for ci in range(n_c) if ci not in cur_set]
        if not avail:
            break
        new_ci = int(avail[int(rng.integers(0, len(avail)))])
        if any(pair_dist[new_ci, chosen[k]] < 14.0 for k in range(n_sta) if k != pos_swap):
            continue

        trial = list(chosen)
        trial[pos_swap] = new_ci
        tr_score, tr_qxx, tr_cov, tr_vis, tr_edges, tr_gnss, tr_ring = _eval_subset(trial)

        delta = tr_score - cur_score
        temp = t_init * ((t_end / t_init) ** (it / max(1.0, float(n_iters - 1))))
        if delta >= 0.0 or float(rng.random()) < math.exp(max(-30.0, delta / max(1e-6, temp))):
            chosen = trial
            cur_score, cur_qxx, cur_cov, cur_vis, cur_edges, cur_gnss, cur_ring = (
                tr_score, tr_qxx, tr_cov, tr_vis, tr_edges, tr_gnss, tr_ring
            )
            if tr_score > best_score:
                best_chosen = list(trial)
                best_score = tr_score
                best_qxx = tr_qxx
                best_cov = tr_cov
                best_vis = tr_vis
                best_edges = tr_edges
                best_gnss = tr_gnss
                best_ring = tr_ring

    # --- 5. Assemble Final Labeled Network (G1, G2 for GNSS datum + M3..Mn for network) ---
    _prog(0.95, "Pripravljam končne elipse pogreškov (95 %) in seznam vizur...")
    gnss_set_final = set(best_gnss)
    non_gnss = [i for i in range(n_sta) if i not in gnss_set_final]
    non_gnss.sort(key=lambda idx_local: cands[best_chosen[idx_local]]["az_deg"])
    ordered_local = list(best_gnss) + non_gnss
    old_to_new = {old_i: new_i for new_i, old_i in enumerate(ordered_local)}

    vis_scale = _choose_default_ellipse_scale(best_qxx["stations"])

    stations_out: list[dict[str, Any]] = []
    for new_i, old_i in enumerate(ordered_local):
        ci = best_chosen[old_i]
        c_obj = cands[ci]
        q_s = best_qxx["stations"][old_i]
        is_g = old_i in gnss_set_final
        lbl = f"G{new_i + 1}" if is_g else f"M{new_i + 1}"
        lo_s, la_s = transform_coords(c_obj["e"], c_obj["n"], target_epsg, EPSG_WGS84)
        e_d96, n_d96 = (
            (c_obj["e"], c_obj["n"])
            if target_epsg == EPSG_D96_TM
            else transform_coords(lo_s, la_s, EPSG_WGS84, EPSG_D96_TM)
        )
        ell_95_ll = build_error_ellipse_polygon_latlon(
            c_obj["e"],
            c_obj["n"],
            q_s["a95_mm"],
            q_s["b95_mm"],
            q_s["theta_deg"],
            target_epsg,
            visual_scale=float(vis_scale),
        )
        stations_out.append(
            {
                "label": lbl,
                "role": "GNSS datum" if is_g else "Mreža",
                "role_en": "GNSS datum" if is_g else "Network",
                "is_gnss_datum": is_g,
                "lat": round(float(la_s), 6),
                "lon": round(float(lo_s), 6),
                "e_m": round(float(c_obj["e"]), 2),
                "n_m": round(float(c_obj["n"]), 2),
                "e_d96": round(float(e_d96), 2),
                "n_d96": round(float(n_d96), 2),
                "h_ground_m": round(float(c_obj["h_ground"]), 2),
                "h_inst_m": round(float(h_inst_m), 2),
                "svf_pct": float(c_obj["svf_pct"]),
                "a_mm": float(q_s["a_mm"]),
                "b_mm": float(q_s["b_mm"]),
                "a95_mm": float(q_s["a95_mm"]),
                "b95_mm": float(q_s["b95_mm"]),
                "theta_deg": float(q_s["theta_deg"]),
                "mp_mm": float(q_s["mp_mm"]),
                "visible_object_corners": int(best_vis[old_i]),
                "total_object_corners": int(corner_los.shape[1]),
                "ellipse_95_latlon": ell_95_ll,
                "_cand_idx": ci,
            }
        )

    edges_out: list[dict[str, Any]] = []
    for u_old, v_old, st_s in best_edges:
        u_n, v_n = old_to_new[u_old], old_to_new[v_old]
        edges_out.append(_make_edge_record(stations_out[u_n], stations_out[v_n], st_s))

    corners_ll = object_footprint.get("corner_points_latlon") or []
    obj_sightlines: list[dict[str, Any]] = []
    for st_obj in stations_out:
        ci = int(st_obj["_cand_idx"])
        for k_i in range(min(len(corners_ll), int(corner_los.shape[1]))):
            code = int(corner_los[ci, k_i])
            if code > 0:
                obj_sightlines.append(
                    {
                        "from_label": st_obj["label"],
                        "corner_idx": k_i + 1,
                        "from_latlon": (st_obj["lat"], st_obj["lon"]),
                        "to_latlon": corners_ll[k_i],
                        "los_state": "clear" if code == 2 else "under_canopy",
                    }
                )

    for st_obj in stations_out:
        st_obj.pop("_cand_idx", None)

    qxx_summary = {
        "mean_mp_mm": float(best_qxx["mean_mp_mm"]),
        "max_mp_mm": float(best_qxx["max_mp_mm"]),
        "mean_a_mm": float(best_qxx["mean_a_mm"]),
        "degrees_of_freedom": int(best_qxx["degrees_of_freedom"]),
        "n_obs": int(best_qxx["n_obs"]),
        "n_unknowns": int(best_qxx["n_unknowns"]),
        "n_edges": int(best_qxx["n_edges"]),
        "is_connected": bool(best_qxx["is_connected"]),
        "well_conditioned": bool(best_qxx["well_conditioned"]),
        "object_coverage_pct": float(best_cov),
        "encirclement_pct": float(best_ring["encirclement_pct"]),
        "max_angular_gap_deg": float(best_ring["max_angular_gap_deg"]),
        "is_closed_ring": bool(best_ring["is_closed_ring"]),
        "ring_visible_links": int(best_ring["ring_visible_links"]),
        "gnss_datum_count": len(best_gnss),
        "gnss_datum_labels": [s["label"] for s in stations_out if s["is_gnss_datum"]],
        "ellipse_visual_scale": int(vis_scale),
        "tachymeter_preset": str(tachymeter_preset),
        "sigma_dir_arcsec": sig_dir,
        "sigma_dist_mm": sig_d0,
        "sigma_dist_ppm": sig_ppm,
    }

    return {
        "ok": True,
        "object_footprint": object_footprint,
        "stations": stations_out,
        "network_edges": edges_out,
        "object_sightlines": obj_sightlines,
        "qxx_summary": qxx_summary,
        "convergence_improvement": {
            "initial_max_mp_mm": round(init_max_mp, 2),
            "optimized_max_mp_mm": float(best_qxx["max_mp_mm"]),
            "mp_reduction_mm": round(max(0.0, init_max_mp - float(best_qxx["max_mp_mm"])), 2),
            "initial_coverage_pct": round(init_cov_pct, 1),
            "optimized_coverage_pct": float(best_cov),
            "elapsed_s": round(time.perf_counter() - t_start, 2),
        },
        "model_source_sl": model_source_sl,
        "open_sky_overlay_uri": open_sky_overlay_uri,
        "open_sky_bounds_4326": open_sky_bounds_4326,
        "candidate_count": n_c,
        "_grid_cache": {
            "x_coords": x_coords,
            "y_coords": y_coords,
            "ground_h_grid": gh_eff,
            "obs_h_grid": obs_h_grid,
            "obs_cls_grid": obs_cls_grid,
            "svf_grid": svf_grid_eff,
            "open_sky_info": os_info_cached,
            "s2_info": s2_info_cached,
            "terrain_mask_deg": terrain_mask_cached,
            "target_epsg": target_epsg,
            "h_inst_m": float(h_inst_m),
        },
    }


def re_adjust_network_from_edited_stations(
    net_res: dict[str, Any],
    edited_stations: Sequence[dict[str, Any]],
    *,
    ellipse_scale: float | None = None,
) -> dict[str, Any]:
    """Instantly (< 0.3 s) re-run 3D LoS & 2D Qxx adjustment after the user edits station D96/TM coordinates."""
    from gnss_plan import compute_3d_tachymetry_los

    gc_d = net_res.get("_grid_cache") or {}
    fp = net_res["object_footprint"]
    qs_old = net_res["qxx_summary"]
    target_epsg = str(gc_d.get("target_epsg") or fp.get("target_epsg") or EPSG_D96_TM)
    h_inst_m = float(gc_d.get("h_inst_m", 1.60))

    x_coords = gc_d.get("x_coords")
    y_coords = gc_d.get("y_coords")
    gh = gc_d.get("ground_h_grid")
    oh = gc_d.get("obs_h_grid")
    oc = gc_d.get("obs_cls_grid")
    svf_g = gc_d.get("svf_grid")
    has_grid = all(v is not None for v in (x_coords, y_coords, gh, oh, oc))

    old_by_lbl = {str(s["label"]): s for s in (net_res.get("stations") or [])}
    sta_xy: list[tuple[float, float]] = []
    sta_meta: list[dict[str, Any]] = []
    gnss_idxs: list[int] = []
    svfs: list[float] = []

    for idx, ed_s in enumerate(edited_stations):
        lbl = str(ed_s.get("label") or f"M{idx + 1}")
        old_s = old_by_lbl.get(lbl, {})
        e_d96 = float(ed_s["e_d96"])
        n_d96 = float(ed_s["n_d96"])
        lo_s, la_s = transform_coords(e_d96, n_d96, EPSG_D96_TM, EPSG_WGS84)
        e_m, n_m = (e_d96, n_d96) if target_epsg == EPSG_D96_TM else transform_coords(lo_s, la_s, EPSG_WGS84, target_epsg)
        svf_v = (
            _sample_grid_scalar(svf_g, x_coords, y_coords, e_m, n_m, default=float(old_s.get("svf_pct", 80.0)))
            if (has_grid and svf_g is not None)
            else float(old_s.get("svf_pct", 80.0))
        )
        h_g = (
            _sample_grid_scalar(gh, x_coords, y_coords, e_m, n_m, default=float(old_s.get("h_ground_m", 300.0)))
            if has_grid
            else float(old_s.get("h_ground_m", 300.0))
        )
        is_g = bool(old_s.get("is_gnss_datum", lbl.startswith("G")))
        if is_g:
            gnss_idxs.append(idx)
        svfs.append(round(float(np.clip(svf_v, 0.0, 100.0)), 1))
        sta_xy.append((float(e_m), float(n_m)))
        sta_meta.append(
            {
                "label": lbl,
                "role": "GNSS datum" if is_g else "Mreža",
                "role_en": "GNSS datum" if is_g else "Network",
                "is_gnss_datum": is_g,
                "lat": round(float(la_s), 6),
                "lon": round(float(lo_s), 6),
                "e_m": round(float(e_m), 2),
                "n_m": round(float(n_m), 2),
                "e_d96": round(float(e_d96), 2),
                "n_d96": round(float(n_d96), 2),
                "h_ground_m": round(float(h_g), 2),
                "h_inst_m": float(old_s.get("h_inst_m", h_inst_m)),
                "svf_pct": svfs[-1],
                "mean_pdop": old_s.get("mean_pdop"),
                "mean_sats": old_s.get("mean_sats"),
                "gnss_score": old_s.get("gnss_score"),
            }
        )

    if len(gnss_idxs) < 2 and len(sta_meta) >= 2:
        gnss_idxs = sorted(range(len(sta_meta)), key=lambda i: svfs[i], reverse=True)[:2]

    # Recompute pairwise 3D LoS edges
    n_s = len(sta_meta)
    raw_edges: list[tuple[int, int, str]] = []
    for i in range(n_s):
        for j in range(i + 1, n_s):
            ei, ni = sta_xy[i]
            ej, nj = sta_xy[j]
            dij = math.hypot(ej - ei, nj - ni)
            if dij < 4.0 or dij > 320.0:
                continue
            if has_grid:
                los_ij = compute_3d_tachymetry_los(
                    ei, ni, h_inst_m, ej, nj, h_inst_m, gh, oh, oc, x_coords, y_coords, step_m=2.5
                )
                st_ij = str(los_ij.get("los_state") or ("clear" if los_ij.get("vidno") else "blocked"))
            else:
                st_ij = "clear"
            if st_ij in ("clear", "under_canopy"):
                raw_edges.append((i, j, st_ij))

    # Recompute 2D Qxx adjustment
    qxx_new = adjust_geodetic_network_qxx(
        sta_xy,
        raw_edges,
        gnss_idxs,
        sigma_dist_mm=float(qs_old.get("sigma_dist_mm", 2.0)),
        sigma_dist_ppm=float(qs_old.get("sigma_dist_ppm", 2.0)),
        sigma_dir_arcsec=float(qs_old.get("sigma_dir_arcsec", 3.0)),
        gnss_svf_pcts=svfs,
    )

    # Recompute object-corner LoS & 2-ray coverage
    corners_xy = list(fp.get("corner_points_xy") or [])
    corners_ll = list(fp.get("corner_points_latlon") or [])
    cx_f, cy_f = float(fp["center_xy"][0]), float(fp["center_xy"][1])
    n_k = len(corners_xy)
    c_los = np.zeros((n_s, n_k), dtype=np.uint8)
    c_az = np.zeros((n_s, n_k), dtype=np.float32)
    for i, (ei, ni) in enumerate(sta_xy):
        for k, (kx, ky) in enumerate(corners_xy):
            vx, vy = kx - cx_f, ky - cy_f
            vl = math.hypot(vx, vy)
            tx, ty = (kx + 0.6 * vx / vl, ky + 0.6 * vy / vl) if vl > 1e-3 else (kx, ky)
            c_az[i, k] = (math.degrees(math.atan2(tx - ei, ty - ni)) + 360.0) % 360.0
            if has_grid:
                lr = compute_3d_tachymetry_los(ei, ni, h_inst_m, tx, ty, 1.4, gh, oh, oc, x_coords, y_coords, step_m=2.5)
                st_k = str(lr.get("los_state") or ("clear" if lr.get("vidno") else "blocked"))
                c_los[i, k] = 2 if st_k == "clear" else (1 if st_k == "under_canopy" else 0)
            else:
                c_los[i, k] = 2

    cov_pct, per_sta_vis, _ = _evaluate_object_corner_coverage(list(range(n_s)), c_los, c_az)
    vis_scale = float(ellipse_scale) if ellipse_scale is not None else float(qs_old.get("ellipse_visual_scale", 250))

    stations_updated: list[dict[str, Any]] = []
    for i, sm in enumerate(sta_meta):
        qs_i = qxx_new["stations"][i]
        ell_ll = build_error_ellipse_polygon_latlon(
            sm["e_m"], sm["n_m"], qs_i["a95_mm"], qs_i["b95_mm"], qs_i["theta_deg"], target_epsg, visual_scale=vis_scale
        )
        sm.update(
            {
                "a_mm": float(qs_i["a_mm"]),
                "b_mm": float(qs_i["b_mm"]),
                "a95_mm": float(qs_i["a95_mm"]),
                "b95_mm": float(qs_i["b95_mm"]),
                "theta_deg": float(qs_i["theta_deg"]),
                "mp_mm": float(qs_i["mp_mm"]),
                "visible_object_corners": int(per_sta_vis[i]),
                "total_object_corners": int(n_k),
                "ellipse_95_latlon": ell_ll,
            }
        )
        stations_updated.append(sm)

    edges_updated = [_make_edge_record(stations_updated[u], stations_updated[v], st_s) for u, v, st_s in raw_edges]
    obj_sl_updated: list[dict[str, Any]] = []
    for i, sm in enumerate(stations_updated):
        for k_i in range(min(len(corners_ll), n_k)):
            if c_los[i, k_i] > 0:
                obj_sl_updated.append(
                    {
                        "from_label": sm["label"],
                        "corner_idx": k_i + 1,
                        "from_latlon": (sm["lat"], sm["lon"]),
                        "to_latlon": corners_ll[k_i],
                        "los_state": "clear" if c_los[i, k_i] == 2 else "under_canopy",
                    }
                )

    updated_res = dict(net_res)
    updated_res["stations"] = stations_updated
    updated_res["network_edges"] = edges_updated
    updated_res["object_sightlines"] = obj_sl_updated
    updated_res["qxx_summary"] = {
        **qs_old,
        "mean_mp_mm": float(qxx_new["mean_mp_mm"]),
        "max_mp_mm": float(qxx_new["max_mp_mm"]),
        "mean_a_mm": float(qxx_new["mean_a_mm"]),
        "degrees_of_freedom": int(qxx_new["degrees_of_freedom"]),
        "n_obs": int(qxx_new["n_obs"]),
        "n_unknowns": int(qxx_new["n_unknowns"]),
        "n_edges": int(qxx_new["n_edges"]),
        "is_connected": bool(qxx_new["is_connected"]),
        "well_conditioned": bool(qxx_new["well_conditioned"]),
        "object_coverage_pct": float(cov_pct),
        "ellipse_visual_scale": int(vis_scale),
    }
    return updated_res


def compute_network_per_station_gnss(
    net_res: dict[str, Any],
    *,
    dt_utc: Any = None,
    elev_mask_deg: float = 10.0,
    constellations: Sequence[str] | None = None,
    use_live_tle: bool = True,
) -> dict[str, Any]:
    """Compute per-station 360° obstacle mask, animated Skyplot & 24h DOP payload reusing the cached 3D grid."""
    from datetime import datetime as _dt_gn, timezone as _tz_gn
    from gnss_plan import CONSTELLATIONS, analyze_multipoint_gnss_and_los

    gc_d = net_res.get("_grid_cache") or {}
    sta_list = net_res.get("stations") or []
    if not sta_list or gc_d.get("x_coords") is None:
        return net_res

    mp_pts = [
        {
            "id": str(s["label"]),
            "lat": float(s["lat"]),
            "lon": float(s["lon"]),
            "h_inst_m": float(s.get("h_inst_m", 1.60)),
        }
        for s in sta_list
    ]
    eff_dt = dt_utc if dt_utc is not None else _dt_gn.now(_tz_gn.utc)
    eff_consts = list(constellations) if constellations else list(CONSTELLATIONS)

    mp_gnss = analyze_multipoint_gnss_and_los(
        mp_pts,
        dt_utc=eff_dt,
        elev_mask_deg=float(elev_mask_deg),
        constellations=eff_consts,
        auto_lidar=False,
        prebuilt_grid={
            "x_coords": gc_d["x_coords"],
            "y_coords": gc_d["y_coords"],
            "ground_h_grid": gc_d["ground_h_grid"],
            "obs_h_grid": gc_d["obs_h_grid"],
            "obs_cls_grid": gc_d["obs_cls_grid"],
            "open_sky_info": gc_d.get("open_sky_info"),
            "s2_info": gc_d.get("s2_info"),
            "terrain_mask_deg": gc_d.get("terrain_mask_deg"),
            "source_label": net_res.get("model_source_sl") or "3D model ovir",
            "use_live_tle": bool(use_live_tle),
        },
    )

    if isinstance(mp_gnss, dict) and mp_gnss.get("ok"):
        per_pt_map = mp_gnss.get("per_point_results") or {}
        # Guarantee real 3D open_sky_info & landcover_source on every station result
        cached_osi = gc_d.get("open_sky_info") if isinstance(gc_d.get("open_sky_info"), dict) else None
        real_src = str(net_res.get("model_source_sl") or "3D model ovir")
        for _pid, _pres in per_pt_map.items():
            if not isinstance(_pres, dict):
                continue
            osi = _pres.get("open_sky_info")
            if isinstance(cached_osi, dict) and cached_osi.get("open_sky_overlay_uri"):
                merged_osi = {**cached_osi, **(osi if isinstance(osi, dict) else {})}
                merged_osi["open_sky_overlay_uri"] = cached_osi["open_sky_overlay_uri"]
                merged_osi["open_sky_bounds_4326"] = cached_osi.get("open_sky_bounds_4326") or cached_osi.get("overlay_bounds_4326")
                merged_osi["svf_pct_grid"] = cached_osi.get("svf_pct_grid")
                merged_osi["open_sky_pct"] = cached_osi.get("open_sky_pct")
                merged_osi["landcover_source"] = real_src
                _pres["open_sky_info"] = merged_osi
            elif isinstance(osi, dict):
                if net_res.get("open_sky_overlay_uri") and not osi.get("open_sky_overlay_uri"):
                    osi["open_sky_overlay_uri"] = net_res["open_sky_overlay_uri"]
                    osi["open_sky_bounds_4326"] = net_res.get("open_sky_bounds_4326")
                if not osi.get("landcover_source"):
                    osi["landcover_source"] = real_src
            s2_p = _pres.get("s2_info")
            if not isinstance(s2_p, dict) or not s2_p.get("landcover_source"):
                _pres["s2_info"] = {**(s2_p if isinstance(s2_p, dict) else {}), "landcover_source": real_src}

        by_id = {str(st_r["id"]): st_r for st_r in (mp_gnss.get("stations") or [])}
        for s in sta_list:
            m_r = by_id.get(str(s["label"]))
            if isinstance(m_r, dict):
                s["mean_pdop"] = (
                    m_r.get("mean_pdop_24h")
                    if m_r.get("mean_pdop_24h") is not None
                    else m_r.get("pdop_now")
                )
                s["mean_sats"] = (
                    m_r.get("mean_sats_24h")
                    if m_r.get("mean_sats_24h") is not None
                    else m_r.get("n_sats_now")
                )
                s["gnss_score"] = int(m_r.get("score", 0))
                if m_r.get("svf_pct") is not None:
                    s["svf_pct"] = float(m_r["svf_pct"])

        net_res["per_point_results"] = per_pt_map
        net_res["kp_info"] = mp_gnss.get("kp_info")

    return net_res

