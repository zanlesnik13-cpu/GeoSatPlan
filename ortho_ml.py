"""
In-Scene Machine Learning (ML) Building & Tree Detection on High-Resolution Orthophoto
(GURS DOF 0.25 m / Esri World Imagery) + Latest Sentinel-2 Temporal Change Fusion.

Designed strictly for Streamlit Cloud (<= 1 GB RAM) using lightweight NumPy + OpenCV
+ scikit-learn (RandomForestClassifier) — ZERO PyTorch / TensorFlow dependencies.
"""
from __future__ import annotations

import base64
import io
import logging
import math
from typing import Any

import cv2
import numpy as np
import requests
from PIL import Image

from geodezija_crs import EPSG_D96TM, EPSG_WGS84, transform_coords
from lidar_gurs import is_inside_slovenia
from map_overlay import GURS_DOF_WMS_LAYER, GURS_DOF_WMS_URL

logger = logging.getLogger(__name__)

_ESRI_EXPORT_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/export"
)
_HTTP_HEADERS = {
    "User-Agent": "GeoSatPlan/2.0 (Geodetic GNSS Planning; +https://github.com/zanlesnik13-cpu/GeoSatPlan)"
}


def fetch_orthophoto_patch(
    lat: float,
    lon: float,
    *,
    radius_m: float = 220.0,
    size_px: int = 512,
    timeout: float = 8.0,
) -> tuple[np.ndarray | None, list[list[float]] | None, str, dict[str, Any]]:
    """Fetch a crisp ``size_px x size_px`` RGB orthophoto cutout around ``(lat, lon)``.

    1. Inside Slovenia: queries official **GURS DOF 0.25 m WMS** (``EPSG:3794``).
    2. Outside Slovenia or if GURS times out: falls back to **Esri World Imagery** (``EPSG:3857``).

    Returns ``(rgb_uint8, bounds_latlon, source_label, geo_meta)`` or ``(None, None, "", {})`` on failure.
    """
    r_m = float(max(40.0, min(350.0, float(radius_m))))
    sz = int(max(256, min(640, int(size_px))))
    in_si = bool(is_inside_slovenia(float(lat), float(lon)))

    # 1. GURS DOF 0.25 m WMS inside Slovenia
    if in_si:
        try:
            e_c, n_c = transform_coords(float(lon), float(lat), EPSG_WGS84, EPSG_D96TM)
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
            resp = requests.get(GURS_DOF_WMS_URL, params=params, headers=_HTTP_HEADERS, timeout=float(timeout))
            if resp.status_code == 200 and resp.content and len(resp.content) > 2000:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "image" in ctype or resp.content[:2] == b"\xff\xd8" or resp.content[:4] == b"\x89PNG":
                    im = Image.open(io.BytesIO(resp.content)).convert("RGB")
                    if im.size != (sz, sz):
                        im = im.resize((sz, sz), Image.Resampling.BILINEAR)
                    arr = np.asarray(im, dtype=np.uint8)
                    if float(np.std(arr)) > 3.5:
                        sw_lon, sw_lat = transform_coords(min_e, min_n, EPSG_D96TM, EPSG_WGS84)
                        ne_lon, ne_lat = transform_coords(max_e, max_n, EPSG_D96TM, EPSG_WGS84)
                        bounds = [[float(sw_lat), float(sw_lon)], [float(ne_lat), float(ne_lon)]]
                        geo_meta = {
                            "crs": EPSG_D96TM,
                            "min_x": float(min_e),
                            "max_x": float(max_e),
                            "min_y": float(min_n),
                            "max_y": float(max_n),
                            "size_px": sz,
                            "pixel_size_m": (2.0 * r_m) / float(sz),
                            "provider": "GURS DOF 0,25 m",
                        }
                        return arr, bounds, "GURS DOF 0,25 m", geo_meta
        except Exception as exc:
            logger.debug("GURS DOF orthophoto fetch skipped: %s", exc)

    # 2. Global fallback: Esri World Imagery MapServer export (EPSG:3857)
    try:
        x_c, y_c = transform_coords(float(lon), float(lat), EPSG_WGS84, "EPSG:3857")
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
        resp = requests.get(_ESRI_EXPORT_URL, params=params, headers=_HTTP_HEADERS, timeout=float(timeout))
        if resp.status_code == 200 and resp.content and len(resp.content) > 2000:
            im = Image.open(io.BytesIO(resp.content)).convert("RGB")
            if im.size != (sz, sz):
                im = im.resize((sz, sz), Image.Resampling.BILINEAR)
            arr = np.asarray(im, dtype=np.uint8)
            if float(np.std(arr)) > 3.5:
                sw_lon, sw_lat = transform_coords(min_x, min_y, "EPSG:3857", EPSG_WGS84)
                ne_lon, ne_lat = transform_coords(max_x, max_y, "EPSG:3857", EPSG_WGS84)
                bounds = [[float(sw_lat), float(sw_lon)], [float(ne_lat), float(ne_lon)]]
                geo_meta = {
                    "crs": "EPSG:3857",
                    "min_x": float(min_x),
                    "max_x": float(max_x),
                    "min_y": float(min_y),
                    "max_y": float(max_y),
                    "size_px": sz,
                    "pixel_size_m": (2.0 * r_m) / float(sz),
                    "provider": "Esri World Imagery",
                }
                return arr, bounds, "Esri World Imagery", geo_meta
    except Exception as exc:
        logger.debug("Esri orthophoto fetch skipped: %s", exc)

    return None, None, "", {}


def _local_std_box(arr: np.ndarray, ksize: int = 5) -> np.ndarray:
    """Fast O(N) local standard deviation via OpenCV boxFilter."""
    f = arr.astype(np.float32, copy=False)
    mu = cv2.boxFilter(f, ddepth=-1, ksize=(ksize, ksize), normalize=True)
    mu2 = cv2.boxFilter(f * f, ddepth=-1, ksize=(ksize, ksize), normalize=True)
    return np.sqrt(np.maximum(mu2 - mu * mu, 0.0))


def detect_orthophoto_trees(rgb: np.ndarray) -> np.ndarray:
    """Detect high-resolution 3D tree crowns vs. flat smooth grass on an RGB orthophoto.

    Combines Excess Green (``ExG``), Visible Atmospherically Resistant Index (``VARI``),
    local luminance texture (``5x5`` std dev), and internal canopy self-shadowing contrast.
    Returns ``tree_prob`` float32 array in ``[0, 1]``.
    """
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    r = arr[:, :, 0]
    g = arr[:, :, 1]
    b = arr[:, :, 2]

    # Vegetation color indices
    exg = 2.0 * g - r - b
    vari = (g - r) / (g + r - b + 1e-4)
    lum = 0.299 * r + 0.587 * g + 0.114 * b

    # Greenness score [0, 1]
    green_score = np.clip((exg - 0.03) / 0.22, 0.0, 1.0) * 0.60 + np.clip((vari - 0.01) / 0.18, 0.0, 1.0) * 0.40
    # Dark canopy foliage (conifers/deep crowns can have lower ExG but still g > r and dark lum)
    dark_foliage = ((g >= r - 0.01) & (g >= b - 0.01) & (lum >= 0.06) & (lum <= 0.36) & (exg > 0.0)).astype(np.float32)
    veg_base = np.maximum(green_score, dark_foliage * 0.72)

    # Local texture & self-shadowing (distinguishes 3D textured tree crowns from flat smooth grass)
    tex_lum = _local_std_box(lum, ksize=7)
    tex_g = _local_std_box(g, ksize=7)
    # Dark shadow pixels within 7x7 canopy neighborhood
    local_min_lum = cv2.erode(lum, np.ones((7, 7), np.uint8))
    local_max_lum = cv2.dilate(lum, np.ones((7, 7), np.uint8))
    shadow_contrast = np.clip((local_max_lum - local_min_lum - 0.10) / 0.28, 0.0, 1.0)
    texture_score = np.clip(((tex_lum + tex_g) * 0.5 - 0.030) / 0.085, 0.0, 1.0)

    # Combine: must be vegetated AND have 3D canopy texture/self-shadowing (smooth lawns stay low!)
    crown_struct = np.clip(0.55 * texture_score + 0.45 * shadow_contrast, 0.0, 1.0)
    raw_prob = veg_base * (0.20 + 0.80 * crown_struct)
    # Suppress smooth bright lawns explicitly (high green, very low texture & shadow contrast)
    flat_grass = (veg_base > 0.30) & (texture_score < 0.22) & (shadow_contrast < 0.22) & (lum > 0.32)
    raw_prob = np.where(flat_grass, raw_prob * 0.20, raw_prob)

    # Gentle spatial smoothing to form coherent crowns
    tree_prob = cv2.GaussianBlur(raw_prob.astype(np.float32), (3, 3), 0.7)
    return np.clip(tree_prob, 0.0, 1.0).astype(np.float32)


def _extract_ortho_features(rgb: np.ndarray) -> np.ndarray:
    """Extract a 12-channel per-pixel feature stack for fast RandomForest building detection.

    Features: ``[R, G, B, L*, a*, b*, S, V, ExG, Sobel_mag, std5_L, std5_chroma]`` (float32).
    """
    rgb_u8 = np.asarray(rgb, dtype=np.uint8)
    # Mild 3x3 smoothing suppresses JPEG grain while keeping crisp roof edges
    sm_u8 = cv2.GaussianBlur(rgb_u8, (3, 3), 0.6)
    sm_f = sm_u8.astype(np.float32) / 255.0

    r = sm_f[:, :, 0]
    g = sm_f[:, :, 1]
    b = sm_f[:, :, 2]

    lab = cv2.cvtColor(sm_u8, cv2.COLOR_RGB2LAB).astype(np.float32) / 255.0
    hsv = cv2.cvtColor(sm_u8, cv2.COLOR_RGB2HSV).astype(np.float32) / 255.0

    exg = (2.0 * g - r - b).astype(np.float32)
    l_ch = lab[:, :, 0]
    gx = cv2.Sobel(l_ch, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(l_ch, cv2.CV_32F, 0, 1, ksize=3)
    sobel_mag = np.sqrt(gx * gx + gy * gy)

    std_l = _local_std_box(l_ch, ksize=5)
    chroma = np.sqrt((lab[:, :, 1] - 0.5) ** 2 + (lab[:, :, 2] - 0.5) ** 2)
    std_c = _local_std_box(chroma, ksize=5)

    return np.stack(
        [r, g, b, lab[:, :, 0], lab[:, :, 1], lab[:, :, 2], hsv[:, :, 1], hsv[:, :, 2], exg, sobel_mag, std_l, std_c],
        axis=-1,
    ).astype(np.float32)


def rasterize_osm_roads_mask(
    osm_roads: list[dict[str, Any]] | None,
    geo_meta: dict[str, Any],
) -> np.ndarray:
    """Rasterize buffered OSM ``highway=*`` roads as a hard negative exclusion mask on the orthophoto grid."""
    sz = int(geo_meta.get("size_px", 512))
    mask = np.zeros((sz, sz), dtype=np.uint8)
    if not osm_roads or not geo_meta:
        return np.zeros((sz, sz), dtype=bool)

    ortho_crs = str(geo_meta.get("crs") or EPSG_D96TM)
    min_x, max_x = float(geo_meta["min_x"]), float(geo_meta["max_x"])
    min_y, max_y = float(geo_meta["min_y"]), float(geo_meta["max_y"])
    px_m = max(0.1, float(geo_meta.get("pixel_size_m") or ((max_x - min_x) / max(1, sz))))
    if abs(max_x - min_x) < 1e-6 or abs(max_y - min_y) < 1e-6:
        return np.zeros((sz, sz), dtype=bool)

    narrow_hw = {"footway", "path", "steps", "bridleway", "cycleway", "pedestrian"}
    track_hw = {"track"}

    for rd in osm_roads:
        if not isinstance(rd, dict):
            continue
        coords = rd.get("coords_4326") or []
        if len(coords) < 2:
            continue
        hw = str(rd.get("highway") or "").strip().lower()
        if hw in narrow_hw:
            buf_m = 2.0
        elif hw in track_hw:
            buf_m = 3.2
        else:
            buf_m = 5.5
        thickness_px = max(2, int(round((2.0 * buf_m) / px_m)))

        pts_px = []
        for lon_v, lat_v in coords:
            try:
                ox, oy = transform_coords(float(lon_v), float(lat_v), EPSG_WGS84, ortho_crs)
                ci = int(round(((ox - min_x) / (max_x - min_x)) * float(sz - 1)))
                ri = int(round(((max_y - oy) / (max_y - min_y)) * float(sz - 1)))
                pts_px.append([ci, ri])
            except Exception:
                continue
        if len(pts_px) >= 2:
            arr_p = np.asarray(pts_px, dtype=np.int32).reshape((-1, 1, 2))
            cv2.polylines(mask, [arr_p], isClosed=False, color=255, thickness=thickness_px)

    return mask > 0


def _compute_vegetation_meadow_mask(rgb_u8: np.ndarray) -> np.ndarray:
    """Strict rejection mask for green grass, yellow-green mowed hay meadows, and foliage."""
    sm_u8 = cv2.GaussianBlur(rgb_u8, (3, 3), 0.6)
    r = sm_u8[:, :, 0].astype(np.float32)
    g = sm_u8[:, :, 1].astype(np.float32)
    b = sm_u8[:, :, 2].astype(np.float32)
    exg_255 = 2.0 * g - r - b

    hsv = cv2.cvtColor(sm_u8, cv2.COLOR_RGB2HSV)
    # OpenCV Hue is [0..179] = degrees / 2 -> [35°..170°] == [17.5..85.0]; S > 0.14 == S > 36
    h_deg = hsv[:, :, 0].astype(np.float32) * 2.0
    s_norm = hsv[:, :, 1].astype(np.float32) / 255.0

    is_green_exg = exg_255 > 10.0
    is_green_dom = (g > r) & (g > b)
    is_hay_or_meadow = (h_deg >= 35.0) & (h_deg <= 170.0) & (s_norm > 0.14)
    return (is_green_exg | is_green_dom | is_hay_or_meadow)


def _detect_dual_roof_candidates(
    rgb_u8: np.ndarray,
    excl_mask: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """High-precision Dual Roof Detector (works even with ZERO OSM buildings!).

    Returns ``(terra_mask, gray_mask, L_star_100)`` where:
    - ``terra_mask``: Terracotta / red-orange / brown-red pitched roofs (CIE Lab + RGB)
    - ``gray_mask``: Compact low-chroma smooth slate/anthracite/metal/bright-gray roof candidates
    - ``L_star_100``: CIE L* luminance in ``[0, 100]`` for cast-shadow & contrast gating
    """
    sm_u8 = cv2.GaussianBlur(rgb_u8, (3, 3), 0.6)
    r = sm_u8[:, :, 0].astype(np.float32)
    g = sm_u8[:, :, 1].astype(np.float32)
    b = sm_u8[:, :, 2].astype(np.float32)
    exg_255 = 2.0 * g - r - b

    lab = cv2.cvtColor(sm_u8, cv2.COLOR_RGB2LAB).astype(np.float32)
    L_100 = lab[:, :, 0] * (100.0 / 255.0)
    a_ch = lab[:, :, 1] - 128.0
    b_ch = lab[:, :, 2] - 128.0

    hsv = cv2.cvtColor(sm_u8, cv2.COLOR_RGB2HSV)
    s_norm = hsv[:, :, 1].astype(np.float32) / 255.0

    std_l = _local_std_box(L_100 / 100.0, ksize=3)
    smooth_ok = std_l < 0.085

    # Detector A: Terracotta / Red-Orange / Brown-Red Pitched Roofs
    terra_mask = (
        (~excl_mask)
        & (a_ch > 10.0)
        & (b_ch > 8.0)
        & (r > g + 14.0)
        & (r > b + 20.0)
        & (L_100 >= 22.0)
        & (L_100 <= 82.0)
        & (exg_255 < 0.0)
    )

    # Detector B: Dark Slate / Anthracite / Metal / Bright-Gray Roofs (low chroma, smooth interior)
    gray_mask = (
        (~excl_mask)
        & (~terra_mask)
        & (s_norm < 0.22)
        & (L_100 >= 16.0)
        & (L_100 <= 92.0)
        & (exg_255 < 2.0)
        & smooth_ok
    )
    return terra_mask, gray_mask, L_100


def detect_orthophoto_buildings_ml(
    rgb: np.ndarray,
    osm_building_mask: np.ndarray | None = None,
    tree_mask: np.ndarray | None = None,
    *,
    road_exclusion_mask: np.ndarray | None = None,
    worldcover_built_mask: np.ndarray | None = None,
    osm_buildings_count: int | None = None,
    pixel_size_m: float = 0.86,
    median_osm_h_m: float = 8.0,
    prob_threshold: float = 0.62,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """High-precision Dual Roof + In-Scene ML building detector with hard road & meadow exclusion.

    1. Hard-excludes OSM roads (``road_exclusion_mask``), green/yellow-green meadows, and tree crowns.
    2. Runs Detector A (Terracotta pitched roofs) + Detector B (shadow/contrast-gated gray/slate roofs).
    3. When ``>= 3`` OSM buildings exist in the tile, additionally trains a lightweight
       ``RandomForestClassifier(n_estimators=25, max_depth=8)`` (threshold ``>= 0.62``) with roads,
       meadows, trees, and shadows explicitly included in the negative class.
    4. Applies strict metric building shape filtering (``cv2.minAreaRect``):
       ``35–1800 m²``, ``width >= 4.5 m``, ``aspect <= 3.8``, ``solidity >= 0.62``, ``rectangularity >= 0.48``.
    """
    rgb_u8 = np.asarray(rgb, dtype=np.uint8)
    h, w = rgb_u8.shape[:2]
    px_m = max(0.10, float(pixel_size_m))
    px_area_m2 = px_m * px_m

    osm_mask = (
        np.asarray(osm_building_mask, dtype=bool)
        if osm_building_mask is not None and osm_building_mask.shape[:2] == (h, w)
        else np.zeros((h, w), dtype=bool)
    )
    t_mask = (
        np.asarray(tree_mask, dtype=bool)
        if tree_mask is not None and tree_mask.shape[:2] == (h, w)
        else np.zeros((h, w), dtype=bool)
    )
    rd_mask = (
        np.asarray(road_exclusion_mask, dtype=bool)
        if road_exclusion_mask is not None and road_exclusion_mask.shape[:2] == (h, w)
        else np.zeros((h, w), dtype=bool)
    )
    wc_built = (
        np.asarray(worldcover_built_mask, dtype=bool)
        if worldcover_built_mask is not None and worldcover_built_mask.shape[:2] == (h, w)
        else None
    )

    veg_meadow_mask = _compute_vegetation_meadow_mask(rgb_u8)
    hard_excl = rd_mask | t_mask | veg_meadow_mask

    # Dual high-precision roof detectors (work even with ZERO OSM buildings!)
    terra_cand, gray_cand, L_100 = _detect_dual_roof_candidates(rgb_u8, hard_excl)

    k3 = np.ones((3, 3), np.uint8)
    osm_eroded = cv2.erode(osm_mask.astype(np.uint8), k3, iterations=1).astype(bool)
    n_pos_avail = int(np.count_nonzero(osm_eroded))

    # Count distinct OSM building components in tile if count wasn't explicitly passed
    if osm_buildings_count is None:
        n_osm_cc, _, _, _ = cv2.connectedComponentsWithStats(osm_mask.astype(np.uint8), connectivity=8)
        eff_osm_cnt = max(0, int(n_osm_cc) - 1)
    else:
        eff_osm_cnt = int(osm_buildings_count)

    method_used = "dual_roof_geometry"
    rf_cand = np.zeros((h, w), dtype=bool)
    bldg_prob = np.where(terra_cand, 0.90, np.where(gray_cand, 0.65, 0.0)).astype(np.float32)

    # Train in-scene RandomForest ONLY when >= 3 OSM buildings exist (prevents single-roof bias!)
    if eff_osm_cnt >= 3 and n_pos_avail >= 40:
        try:
            from sklearn.ensemble import RandomForestClassifier

            feats = _extract_ortho_features(rgb_u8)
            osm_dil = cv2.dilate(osm_mask.astype(np.uint8), np.ones((5, 5), np.uint8), iterations=1).astype(bool)
            flat_f = feats.reshape(-1, feats.shape[-1])
            pos_idx = np.flatnonzero(osm_eroded)

            # Negative samples strictly drawn from roads, grass/meadows, trees, and dark shadows
            dark_shadow = L_100 < 24.0
            reliable_neg = (~osm_dil) & (rd_mask | veg_meadow_mask | t_mask | dark_shadow)
            neg_idx = np.flatnonzero(reliable_neg)
            if neg_idx.size < 80:
                neg_idx = np.flatnonzero((~osm_dil) & (~terra_cand))

            if pos_idx.size >= 40 and neg_idx.size >= 80:
                rng = np.random.default_rng(42)
                n_pos = min(1200, pos_idx.size)
                n_neg = min(2000, neg_idx.size)
                sel_pos = rng.choice(pos_idx, size=n_pos, replace=False) if pos_idx.size > n_pos else pos_idx
                sel_neg = rng.choice(neg_idx, size=n_neg, replace=False) if neg_idx.size > n_neg else neg_idx

                X_tr = np.vstack([flat_f[sel_pos], flat_f[sel_neg]])
                y_tr = np.concatenate([np.ones(sel_pos.size, dtype=np.int32), np.zeros(sel_neg.size, dtype=np.int32)])

                clf = RandomForestClassifier(
                    n_estimators=25,
                    max_depth=8,
                    min_samples_leaf=8,
                    n_jobs=1,
                    random_state=42,
                )
                clf.fit(X_tr, y_tr)

                if max(h, w) > 320:
                    hs, ws = h // 2, w // 2
                    feats_ds = cv2.resize(feats, (ws, hs), interpolation=cv2.INTER_AREA)
                    probs_ds = clf.predict_proba(feats_ds.reshape(-1, feats.shape[-1]))[:, 1].reshape(hs, ws)
                    rf_prob = cv2.resize(probs_ds.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
                else:
                    rf_prob = clf.predict_proba(flat_f)[:, 1].reshape(h, w).astype(np.float32)

                rf_prob = np.where(hard_excl, 0.0, rf_prob)
                rf_cand = rf_prob >= float(prob_threshold)
                bldg_prob = np.maximum(bldg_prob, rf_prob)
                method_used = "random_forest_dual_roof"
        except Exception as exc:
            logger.debug("In-scene RandomForest skipped: %s", exc)

    # Exclude already-mapped OSM buildings (dilated by 2 px so roof-edge jitter isn't flagged as new)
    osm_excl = cv2.dilate(osm_mask.astype(np.uint8), np.ones((5, 5), np.uint8), iterations=1) > 0
    terra_clean = terra_cand & (~osm_excl) & (~hard_excl)
    gray_rf_clean = (gray_cand | rf_cand) & (~terra_clean) & (~osm_excl) & (~hard_excl)

    # Precompute cast-shadow mask (L* < 28) for gray roof verification
    shadow_px = L_100 < 28.0
    k_ring_in = np.ones((5, 5), np.uint8)
    k_ring_out = np.ones((13, 13), np.uint8)

    ml_new_mask = np.zeros((h, w), dtype=bool)
    kept_count = 0
    kept_area_m2 = 0.0

    def _filter_components(bin_mask: np.ndarray, *, require_shadow_or_contrast: bool) -> None:
        nonlocal kept_count, kept_area_m2
        if not np.any(bin_mask):
            return
        work = cv2.morphologyEx(bin_mask.astype(np.uint8), cv2.MORPH_OPEN, k3, iterations=1)
        work = cv2.morphologyEx(work, cv2.MORPH_CLOSE, k3, iterations=1)
        work[hard_excl | osm_excl] = 0

        n_lbl, labels, stats_cc, _ = cv2.connectedComponentsWithStats(work, connectivity=8)
        for lbl_i in range(1, n_lbl):
            area_px = int(stats_cc[lbl_i, cv2.CC_STAT_AREA])
            area_m2 = area_px * px_area_m2
            # Strict building area gate: 35 m² <= area <= 1800 m²
            if area_m2 < 35.0 or area_m2 > 1800.0:
                continue

            comp = (labels == lbl_i).astype(np.uint8)
            cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not cnts:
                continue
            cnt = max(cnts, key=cv2.contourArea)
            cnt_area = float(cv2.contourArea(cnt))
            if cnt_area <= 1e-6:
                continue

            hull = cv2.convexHull(cnt)
            hull_area = float(cv2.contourArea(hull))
            if hull_area <= 1e-6:
                continue
            solidity = cnt_area / hull_area
            if solidity < 0.62:
                continue

            # True metric oriented bounding box (kills all straight & diagonal road/field ribbons!)
            (_, _), (rw_px, rh_px), _ = cv2.minAreaRect(cnt)
            length_m = max(float(rw_px), float(rh_px)) * px_m
            width_m = min(float(rw_px), float(rh_px)) * px_m
            if width_m < 4.5:
                continue
            aspect_ratio = length_m / max(width_m, 0.1)
            if aspect_ratio > 3.8:
                continue
            rect_area_m2 = max(1e-6, length_m * width_m)
            rectangularity = area_m2 / rect_area_m2
            if rectangularity < 0.48:
                continue

            # For gray/slate roofs: require adjacent cast shadow (L* < 28) OR strong contrast against ground (delta_L > 14)
            if require_shadow_or_contrast:
                x0_b = max(0, int(stats_cc[lbl_i, cv2.CC_STAT_LEFT]) - 8)
                y0_b = max(0, int(stats_cc[lbl_i, cv2.CC_STAT_TOP]) - 8)
                x1_b = min(w, int(stats_cc[lbl_i, cv2.CC_STAT_LEFT]) + int(stats_cc[lbl_i, cv2.CC_STAT_WIDTH]) + 8)
                y1_b = min(h, int(stats_cc[lbl_i, cv2.CC_STAT_TOP]) + int(stats_cc[lbl_i, cv2.CC_STAT_HEIGHT]) + 8)

                sub_c = comp[y0_b:y1_b, x0_b:x1_b]
                sub_l = L_100[y0_b:y1_b, x0_b:x1_b]
                sub_sh = shadow_px[y0_b:y1_b, x0_b:x1_b]

                ring_out = cv2.dilate(sub_c, k_ring_out, iterations=1) > 0
                ring_in = cv2.dilate(sub_c, k_ring_in, iterations=1) > 0
                ring_shadow = ring_out & (~(sub_c > 0))
                ring_bg = ring_out & (~ring_in)

                sh_frac = float(np.mean(sub_sh[ring_shadow])) if np.any(ring_shadow) else 0.0
                has_shadow = sh_frac >= 0.06
                med_in = float(np.median(sub_l[sub_c > 0]))
                med_bg = float(np.median(sub_l[ring_bg])) if np.any(ring_bg) else med_in
                delta_l = abs(med_in - med_bg)
                wc_boost = bool(wc_built is not None and float(np.mean(wc_built[y0_b:y1_b, x0_b:x1_b][sub_c > 0])) >= 0.35)

                if not (has_shadow or delta_l > 14.0 or (wc_boost and delta_l > 8.0)):
                    continue

            ml_new_mask[labels == lbl_i] = True
            kept_count += 1
            kept_area_m2 += area_m2

    # 1. Terracotta roofs (distinct spectral signature + strict shape filter)
    _filter_components(terra_clean, require_shadow_or_contrast=False)
    # 2. Gray/slate/RF roofs (strict shape filter + shadow/edge-contrast gate)
    _filter_components(gray_rf_clean, require_shadow_or_contrast=True)

    est_h = float(np.clip(float(median_osm_h_m), 5.0, 14.0))
    return (
        np.clip(bldg_prob, 0.0, 1.0).astype(np.float32),
        ml_new_mask,
        {
            "method": method_used,
            "ml_extra_building_count": int(kept_count),
            "ml_extra_building_m2": round(float(kept_area_m2), 1),
            "estimated_building_h_m": round(est_h, 1),
        },
    )


def apply_sentinel2_change_updates(
    building_h_grid: np.ndarray,
    tree_h_grid: np.ndarray,
    s2_ndvi_latest: np.ndarray | None,
    s2_ndbi_latest: np.ndarray | None,
    s2_delta_ndvi: np.ndarray | None = None,
    s2_delta_ndbi: np.ndarray | None = None,
    *,
    newbuild_h_m: float = 8.5,
    cell_area_m2: float = 25.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """Reconcile obstacle height grids against the latest cloud-free Sentinel-2 (10 m) scene.

    - **Cleared trees / logging (`Posek`):** where ``tree_h_grid > 2.5 m`` AND
      ``s2_ndvi_latest < 0.26`` AND (``s2_delta_ndvi < -0.22`` if delta is supplied, else
      ``s2_ndvi_latest < 0.20``), sets ``tree_h_grid = 0.0`` and marks ``s2_cleared_mask``.
    - **New construction (`Novogradnja`):** where ``building_h_grid <= 0.5 m`` AND
      ``s2_ndbi_latest > 0.02`` AND (``s2_delta_ndvi < -0.22`` AND ``s2_delta_ndbi > 0.12`` if
      deltas are supplied, else ``s2_ndvi_latest < 0.14`` AND ``s2_ndbi_latest > 0.14``), inserts
      a ``newbuild_h_m`` (default ``8.5 m``) obstacle and marks ``s2_newbuild_mask``.
    """
    b_h = np.asarray(building_h_grid, dtype=np.float32).copy()
    t_h = np.asarray(tree_h_grid, dtype=np.float32).copy()
    shape = b_h.shape
    s2_newbuild_mask = np.zeros(shape, dtype=bool)
    s2_cleared_mask = np.zeros(shape, dtype=bool)

    if s2_ndvi_latest is None or s2_ndbi_latest is None:
        return b_h, t_h, s2_newbuild_mask, s2_cleared_mask, {
            "s2_newbuild_m2": 0.0,
            "s2_cleared_tree_m2": 0.0,
            "s2_newbuild_px": 0,
            "s2_cleared_tree_px": 0,
        }

    ndvi = np.asarray(s2_ndvi_latest, dtype=np.float32)
    ndbi = np.asarray(s2_ndbi_latest, dtype=np.float32)
    if ndvi.shape != shape:
        ndvi = cv2.resize(ndvi, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)
    if ndbi.shape != shape:
        ndbi = cv2.resize(ndbi, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)

    valid = np.isfinite(ndvi) & np.isfinite(ndbi)

    has_delta = s2_delta_ndvi is not None and s2_delta_ndbi is not None
    if has_delta:
        d_ndvi = np.asarray(s2_delta_ndvi, dtype=np.float32)
        d_ndbi = np.asarray(s2_delta_ndbi, dtype=np.float32)
        if d_ndvi.shape != shape:
            d_ndvi = cv2.resize(d_ndvi, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)
        if d_ndbi.shape != shape:
            d_ndbi = cv2.resize(d_ndbi, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)
        valid &= np.isfinite(d_ndvi) & np.isfinite(d_ndbi)

        cleared = valid & (t_h > 2.5) & (ndvi < 0.26) & (d_ndvi < -0.22)
        newbuild = valid & (b_h <= 0.5) & (d_ndvi < -0.22) & (d_ndbi > 0.12) & (ndbi > 0.02)
    else:
        cleared = valid & (t_h > 2.5) & (ndvi < 0.20)
        newbuild = valid & (b_h <= 0.5) & (ndvi < 0.14) & (ndbi > 0.14)

    if np.count_nonzero(cleared) > 0:
        s2_cleared_mask = cleared
        t_h[s2_cleared_mask] = 0.0

    if np.count_nonzero(newbuild) > 0:
        s2_newbuild_mask = newbuild
        b_h[s2_newbuild_mask] = np.maximum(b_h[s2_newbuild_mask], float(newbuild_h_m))

    c_px = int(np.count_nonzero(s2_cleared_mask))
    n_px = int(np.count_nonzero(s2_newbuild_mask))
    return b_h, t_h, s2_newbuild_mask, s2_cleared_mask, {
        "s2_newbuild_m2": round(float(n_px * cell_area_m2), 1),
        "s2_cleared_tree_m2": round(float(c_px * cell_area_m2), 1),
        "s2_newbuild_px": n_px,
        "s2_cleared_tree_px": c_px,
    }


def build_ortho_ml_overlay_png(
    ml_new_bldg_mask: np.ndarray | None,
    s2_newbuild_mask: np.ndarray | None = None,
    s2_cleared_mask: np.ndarray | None = None,
    *,
    y_coords: np.ndarray | None = None,
) -> str | None:
    """Render a transparent PNG data URI showing ML-detected unmapped buildings & S2 changes."""
    ref = ml_new_bldg_mask if ml_new_bldg_mask is not None else (
        s2_newbuild_mask if s2_newbuild_mask is not None else s2_cleared_mask
    )
    if ref is None:
        return None
    h, w = ref.shape[:2]
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    any_px = False

    if s2_cleared_mask is not None and np.any(s2_cleared_mask):
        m = np.asarray(s2_cleared_mask, dtype=bool)
        rgba[m] = (6, 182, 212, 185)  # Cyan
        any_px = True
    if s2_newbuild_mask is not None and np.any(s2_newbuild_mask):
        m = np.asarray(s2_newbuild_mask, dtype=bool)
        rgba[m] = (245, 158, 11, 210)  # Amber
        any_px = True
    if ml_new_bldg_mask is not None and np.any(ml_new_bldg_mask):
        m = np.asarray(ml_new_bldg_mask, dtype=bool)
        rgba[m] = (225, 29, 72, 215)  # Vivid Magenta-Crimson
        any_px = True

    if not any_px:
        return None

    if y_coords is not None and y_coords.size >= 2 and float(y_coords[0]) < float(y_coords[-1]):
        rgba = rgba[::-1, :, :]

    buf = io.BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _project_grid_mask_to_ortho(
    grid_arr: np.ndarray,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    grid_epsg: str,
    geo_meta: dict[str, Any],
) -> np.ndarray:
    """Warp a metric obstacle grid mask onto the orthophoto's pixel canvas."""
    sz = int(geo_meta.get("size_px", 512))
    out = np.zeros((sz, sz), dtype=np.float32)
    if grid_arr is None or x_coords.size < 2 or y_coords.size < 2:
        return out

    ortho_crs = str(geo_meta.get("crs") or grid_epsg)
    min_x, max_x = float(geo_meta["min_x"]), float(geo_meta["max_x"])
    min_y, max_y = float(geo_meta["min_y"]), float(geo_meta["max_y"])

    if ortho_crs != grid_epsg:
        gx0, gy0 = transform_coords(min_x, min_y, ortho_crs, grid_epsg)
        gx1, gy1 = transform_coords(max_x, max_y, ortho_crs, grid_epsg)
    else:
        gx0, gy0, gx1, gy1 = min_x, min_y, max_x, max_y

    x_min_g, x_max_g = float(x_coords[0]), float(x_coords[-1])
    y_min_g, y_max_g = float(y_coords[0]), float(y_coords[-1])
    if abs(x_max_g - x_min_g) < 1e-6 or abs(y_max_g - y_min_g) < 1e-6:
        return out

    xs_o = np.linspace(gx0, gx1, sz, dtype=np.float32)
    ys_o = np.linspace(gy1, gy0, sz, dtype=np.float32)

    col_f = ((xs_o - x_min_g) / (x_max_g - x_min_g)) * float(grid_arr.shape[1] - 1)
    row_f = ((ys_o - y_min_g) / (y_max_g - y_min_g)) * float(grid_arr.shape[0] - 1)

    map_x = np.broadcast_to(col_f[None, :], (sz, sz)).astype(np.float32)
    map_y = np.broadcast_to(row_f[:, None], (sz, sz)).astype(np.float32)
    return cv2.remap(
        np.asarray(grid_arr, dtype=np.float32),
        map_x,
        map_y,
        interpolation=cv2.INTER_NEAREST,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0.0,
    )


def _project_ortho_to_grid(
    ortho_arr: np.ndarray,
    geo_meta: dict[str, Any],
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    grid_epsg: str,
) -> np.ndarray:
    """Resample an orthophoto probability/mask array onto the metric obstacle grid ``(len(y), len(x))``."""
    gh, gw = int(y_coords.size), int(x_coords.size)
    out = np.zeros((gh, gw), dtype=np.float32)
    if ortho_arr is None or gh < 2 or gw < 2:
        return out

    ortho_crs = str(geo_meta.get("crs") or grid_epsg)
    min_x, max_x = float(geo_meta["min_x"]), float(geo_meta["max_x"])
    min_y, max_y = float(geo_meta["min_y"]), float(geo_meta["max_y"])
    sz_h, sz_w = ortho_arr.shape[:2]

    if ortho_crs != grid_epsg:
        gx0, gy0 = transform_coords(min_x, min_y, ortho_crs, grid_epsg)
        gx1, gy1 = transform_coords(max_x, max_y, ortho_crs, grid_epsg)
    else:
        gx0, gy0, gx1, gy1 = min_x, min_y, max_x, max_y

    if abs(gx1 - gx0) < 1e-6 or abs(gy1 - gy0) < 1e-6:
        return out

    col_f = ((x_coords.astype(np.float32) - gx0) / (gx1 - gx0)) * float(sz_w - 1)
    row_f = ((gy1 - y_coords.astype(np.float32)) / (gy1 - gy0)) * float(sz_h - 1)

    map_x = np.broadcast_to(col_f[None, :], (gh, gw)).astype(np.float32)
    map_y = np.broadcast_to(row_f[:, None], (gh, gw)).astype(np.float32)

    blur_k = 5 if sz_w >= 256 else 3
    src_f = cv2.boxFilter(np.asarray(ortho_arr, dtype=np.float32), ddepth=-1, ksize=(blur_k, blur_k), normalize=True)
    return cv2.remap(
        src_f,
        map_x,
        map_y,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0.0,
    )


def run_ortho_ml_fusion(
    lat: float,
    lon: float,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    target_epsg: str,
    *,
    osm_bldg_h_arr: np.ndarray | None = None,
    tree_h_arr: np.ndarray | None = None,
    s2_ndvi_latest: np.ndarray | None = None,
    s2_ndbi_latest: np.ndarray | None = None,
    s2_delta_ndvi: np.ndarray | None = None,
    s2_delta_ndbi: np.ndarray | None = None,
    worldcover_arr: np.ndarray | None = None,
    osm_roads: list[dict[str, Any]] | None = None,
    osm_buildings_count: int | None = None,
    radius_m: float = 220.0,
    size_px: int = 512,
    timeout: float = 8.0,
    prefetched_rgb: np.ndarray | None = None,
    prefetched_geo_meta: dict[str, Any] | None = None,
    prefetched_bounds: list[list[float]] | None = None,
    prefetched_source: str = "",
) -> dict[str, Any]:
    """Run full in-scene Orthophoto ML (buildings + trees) + OSM road exclusion + Sentinel-2 change fusion."""
    gh, gw = int(y_coords.size), int(x_coords.size)
    cell_dx = float(abs(x_coords[1] - x_coords[0])) if gw >= 2 else 5.0
    cell_dy = float(abs(y_coords[1] - y_coords[0])) if gh >= 2 else 5.0
    cell_area_m2 = max(1.0, cell_dx * cell_dy)

    b_base = (
        np.asarray(osm_bldg_h_arr, dtype=np.float32).copy()
        if osm_bldg_h_arr is not None and osm_bldg_h_arr.shape == (gh, gw)
        else np.zeros((gh, gw), dtype=np.float32)
    )
    t_base = (
        np.asarray(tree_h_arr, dtype=np.float32).copy()
        if tree_h_arr is not None and tree_h_arr.shape == (gh, gw)
        else np.zeros((gh, gw), dtype=np.float32)
    )

    if prefetched_rgb is not None and prefetched_geo_meta:
        rgb = prefetched_rgb
        geo_meta = prefetched_geo_meta
        ortho_bounds = prefetched_bounds
        ortho_src = prefetched_source or str(geo_meta.get("provider") or "Ortofoto")
    else:
        rgb, ortho_bounds, ortho_src, geo_meta = fetch_orthophoto_patch(
            lat, lon, radius_m=radius_m, size_px=size_px, timeout=timeout
        )

    if rgb is None or not geo_meta:
        b_upd, t_upd, s2_nb_m, s2_cl_m, s2_st = apply_sentinel2_change_updates(
            b_base, t_base, s2_ndvi_latest, s2_ndbi_latest, s2_delta_ndvi, s2_delta_ndbi, cell_area_m2=cell_area_m2
        )
        return {
            "ok": False,
            "ortho_source": "",
            "ml_extra_bldg_h_grid": np.maximum(b_upd - b_base, 0.0),
            "ml_extra_tree_h_grid": np.zeros((gh, gw), dtype=np.float32),
            "s2_newbuild_mask": s2_nb_m,
            "s2_cleared_mask": s2_cl_m,
            "ml_new_bldg_grid_mask": np.zeros((gh, gw), dtype=bool),
            "ml_overlay_uri": build_ortho_ml_overlay_png(None, s2_nb_m, s2_cl_m, y_coords=y_coords),
            "ml_extra_building_m2": 0.0,
            "ml_extra_building_count": 0,
            "ml_refined_tree_m2": 0.0,
            "s2_newbuild_m2": s2_st["s2_newbuild_m2"],
            "s2_cleared_tree_m2": s2_st["s2_cleared_tree_m2"],
            "ml_method": "none",
        }

    # 1. Project OSM buildings, OSM roads, and optional WorldCover built-up onto orthophoto pixels
    osm_on_ortho = _project_grid_mask_to_ortho(b_base, x_coords, y_coords, target_epsg, geo_meta) > 1.5
    road_mask_o = rasterize_osm_roads_mask(osm_roads, geo_meta)
    wc_built_o = None
    if worldcover_arr is not None and worldcover_arr.shape == (gh, gw):
        wc_built_grid = (np.asarray(worldcover_arr) == 50).astype(np.float32)
        wc_built_o = _project_grid_mask_to_ortho(wc_built_grid, x_coords, y_coords, target_epsg, geo_meta) > 0.5

    pos_b = b_base[b_base > 2.0]
    median_osm_h = float(np.median(pos_b)) if pos_b.size >= 4 else 8.0

    # 2. High-res tree crown probability
    tree_prob_o = detect_orthophoto_trees(rgb)
    tree_mask_o = tree_prob_o >= 0.56

    # 3. High-precision Dual Roof + In-Scene ML building detection (hard-excluding OSM roads & meadows!)
    px_m = float(geo_meta.get("pixel_size_m") or ((2.0 * radius_m) / float(rgb.shape[0])))
    _, ml_new_bldg_o, bldg_st = detect_orthophoto_buildings_ml(
        rgb,
        osm_building_mask=osm_on_ortho,
        tree_mask=tree_mask_o,
        road_exclusion_mask=road_mask_o,
        worldcover_built_mask=wc_built_o,
        osm_buildings_count=osm_buildings_count,
        pixel_size_m=px_m,
        median_osm_h_m=median_osm_h,
    )

    # 4. Resample ML new buildings & refined tree crowns back onto metric obstacle grid
    ml_bldg_grid_frac = _project_ortho_to_grid(ml_new_bldg_o.astype(np.float32), geo_meta, x_coords, y_coords, target_epsg)
    ml_tree_grid_prob = _project_ortho_to_grid(tree_prob_o, geo_meta, x_coords, y_coords, target_epsg)
    road_grid_frac = _project_ortho_to_grid(road_mask_o.astype(np.float32), geo_meta, x_coords, y_coords, target_epsg)

    ml_new_bldg_grid_mask = (ml_bldg_grid_frac >= 0.35) & (b_base <= 0.5) & (road_grid_frac < 0.30)
    est_b_h = float(bldg_st["estimated_building_h_m"])
    ml_extra_bldg_h = np.where(ml_new_bldg_grid_mask, est_b_h, 0.0).astype(np.float32)

    ml_isolated_tree_mask = (ml_tree_grid_prob >= 0.62) & (t_base < 2.0) & (b_base <= 0.5) & (~ml_new_bldg_grid_mask) & (road_grid_frac < 0.30)
    ml_extra_tree_h = np.where(ml_isolated_tree_mask, 8.0, 0.0).astype(np.float32)

    b_merged = np.maximum(b_base, ml_extra_bldg_h)
    t_merged = np.maximum(t_base, ml_extra_tree_h)

    # 5. Reconcile against latest Sentinel-2 temporal changes
    b_final, t_final, s2_nb_m, s2_cl_m, s2_st = apply_sentinel2_change_updates(
        b_merged, t_merged, s2_ndvi_latest, s2_ndbi_latest, s2_delta_ndvi, s2_delta_ndbi, cell_area_m2=cell_area_m2
    )
    # Never place S2 newbuild directly on mapped OSM roads
    if np.any(road_grid_frac >= 0.30):
        s2_nb_m = s2_nb_m & (road_grid_frac < 0.30)
        b_final = np.where(road_grid_frac >= 0.30, b_base, b_final)

    extra_b_final = np.where(b_base <= 0.5, b_final, 0.0).astype(np.float32)
    extra_t_final = np.where(s2_cl_m, 0.0, ml_extra_tree_h).astype(np.float32)
    ml_refined_tree_m2 = round(float(np.count_nonzero(extra_t_final > 0.5) * cell_area_m2), 1)

    ov_uri = build_ortho_ml_overlay_png(ml_new_bldg_grid_mask, s2_nb_m, s2_cl_m, y_coords=y_coords)

    return {
        "ok": True,
        "ortho_source": ortho_src,
        "ortho_bounds_4326": ortho_bounds,
        "ml_method": bldg_st["method"],
        "ml_extra_bldg_h_grid": extra_b_final,
        "ml_extra_tree_h_grid": extra_t_final,
        "ml_new_bldg_grid_mask": ml_new_bldg_grid_mask,
        "s2_newbuild_mask": s2_nb_m,
        "s2_cleared_mask": s2_cl_m,
        "ml_overlay_uri": ov_uri,
        "ml_extra_building_m2": float(bldg_st["ml_extra_building_m2"]),
        "ml_extra_building_count": int(bldg_st["ml_extra_building_count"]),
        "ml_refined_tree_m2": float(ml_refined_tree_m2),
        "s2_newbuild_m2": float(s2_st["s2_newbuild_m2"]),
        "s2_cleared_tree_m2": float(s2_st["s2_cleared_tree_m2"]),
    }
