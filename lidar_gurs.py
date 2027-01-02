"""GURS / ARSO LiDAR (.las / .laz / GeoTIFF nDSM) 2 m processor for high-precision 3D GNSS obstruction modeling.

Provides:
- Official Slovenian D96/TM (EPSG:3794) 1x1 km GURS LiDAR sheet locator (`TM_{E//1000}_{N//1000}`).
- Fast non-blocking ARSO LiDAR public tile probe (graceful fallback, strict timeout).
- Vectorized `.las` / `.laz` point-cloud clipping (±350 m) and `2 m` DMR, DMP, nDSM,
  `lidar_building_grid` (ASPRS Class 6), and `lidar_veg_grid` (ASPRS Classes 3, 4, 5) rasterizer.
- Pre-computed GeoTIFF `.tif` nDSM/DMP loader aligned to the same `2 m` local grid.
- Transparent RGBA Leaflet overlay renderer for dynamic change detection (new buildings & cleared trees).
"""

from __future__ import annotations

import base64
import concurrent.futures
import gc
import gzip
import io
import json
import logging
import math
import pathlib
import tempfile
import threading
import time
from typing import Any, Callable, Sequence

import numpy as np
import requests

from geodezija_crs import CRS_D96TM, EPSG_D96TM, EPSG_WGS84, transform_coords

logger = logging.getLogger(__name__)

ARSO_LIDAR_PORTAL_URL: str = "https://gis.arso.gov.si/evode/profile.aspx?id=atlas_voda_Lidar@Arso"
EPROSTOR_PORTAL_URL: str = "https://ipi.eprostor.gov.si/jgp/data"
CLSS_PORTAL_URL: str = "https://clss.si/"
ARSO_GKOT_BASE_URL: str = "https://gis.arso.gov.si/lidar/gkot/laz"
EVODE_LIDAR_CYCLE2_BASES: tuple[str, ...] = (
    "https://evode.gov.si/lidar/cikel2/gkot/laz",
    "https://www.evode.gov.si/lidar/cikel2/gkot/laz",
)
EVODE_LIDAR_CYCLE1_BASES: tuple[str, ...] = (
    "https://evode.gov.si/lidar/gkot/laz",
    "https://www.evode.gov.si/lidar/gkot/laz",
)
GURS_WCS_ENDPOINTS: tuple[str, ...] = (
    "https://ipi.eprostor.gov.si/wcs-si-gurs-dts/wcs",
    "https://prostor4.gov.si/ows2-m-pub/wcs",
)
_ARSO_BLOCK_MAP_PATH: pathlib.Path = pathlib.Path(__file__).resolve().parent / "arso_lidar_blocks_d96.json.gz"
_RESOLVED_BLOCK_CACHE_FILE: pathlib.Path = pathlib.Path(tempfile.gettempdir()) / "geosat_arso_block_cache.json"
_ARSO_BLOCK_MAP_CACHE: dict[str, str] | None = None
_RESOLVED_TILE_BLOCK_CACHE: dict[str, str] = {}
_RESOLVED_CACHE_LOADED: bool = False
_RESOLVED_CACHE_LOCK = threading.Lock()
_DEAD_ENDPOINT_UNTIL: dict[str, float] = {}
_DEAD_ENDPOINT_LOCK = threading.Lock()
_ALL_ARSO_BLOCKS: tuple[str, ...] = tuple(f"b_{i}" for i in range(11, 39))


def _is_endpoint_in_cooldown(key: str) -> bool:
    with _DEAD_ENDPOINT_LOCK:
        return time.monotonic() < float(_DEAD_ENDPOINT_UNTIL.get(key, 0.0))


def _mark_endpoint_dead(key: str, cooldown_s: float = 900.0) -> None:
    with _DEAD_ENDPOINT_LOCK:
        _DEAD_ENDPOINT_UNTIL[key] = time.monotonic() + float(cooldown_s)


def _load_persistent_block_cache() -> None:
    global _RESOLVED_CACHE_LOADED
    with _RESOLVED_CACHE_LOCK:
        if _RESOLVED_CACHE_LOADED:
            return
        _RESOLVED_CACHE_LOADED = True
        try:
            if _RESOLVED_BLOCK_CACHE_FILE.exists():
                raw = json.loads(_RESOLVED_BLOCK_CACHE_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if isinstance(k, str) and isinstance(v, str) and v.startswith("b_"):
                            _RESOLVED_TILE_BLOCK_CACHE[k] = v
        except Exception:
            pass


def _save_resolved_tile_block(tk: str, blok: str) -> None:
    if not (tk and blok):
        return
    with _RESOLVED_CACHE_LOCK:
        _RESOLVED_TILE_BLOCK_CACHE[tk] = str(blok)
        snap = dict(_RESOLVED_TILE_BLOCK_CACHE)
    try:
        _RESOLVED_BLOCK_CACHE_FILE.write_text(json.dumps(snap, ensure_ascii=True), encoding="utf-8")
    except Exception:
        pass


# ASPRS LAS standard classification codes used by GURS / ARSO LiDAR
ASPRS_GROUND: int = 2
ASPRS_VEG_CLASSES: tuple[int, ...] = (3, 4, 5)
ASPRS_BUILDING: int = 6
ASPRS_NOISE_CLASSES: tuple[int, ...] = (7, 18)


def _deduplicate_tile_status(
    required_tiles: Sequence[str],
    downloaded_codes: Sequence[str],
) -> tuple[list[str], list[str]]:
    """Return strictly disjoint, deduplicated ``(loaded_tiles, missing_tiles)`` preserving order."""
    req_unique = list(dict.fromkeys(str(t) for t in required_tiles if t))
    loaded_set = {str(t) for t in downloaded_codes if t}
    loaded_tiles = [t for t in req_unique if t in loaded_set]
    for t in downloaded_codes:
        ts = str(t)
        if ts and ts not in loaded_tiles:
            loaded_tiles.append(ts)
    loaded_final_set = set(loaded_tiles)
    missing_tiles = [t for t in req_unique if t not in loaded_final_set]
    return loaded_tiles, missing_tiles


def _load_arso_block_map() -> dict[str, str]:
    """Load bundled official ARSO D96/TM 1x1 km tile -> block (``b_XX``) lookup map (~21,268 tiles)."""
    global _ARSO_BLOCK_MAP_CACHE
    _load_persistent_block_cache()
    if _ARSO_BLOCK_MAP_CACHE is not None:
        return _ARSO_BLOCK_MAP_CACHE
    mapping: dict[str, str] = {}
    try:
        if _ARSO_BLOCK_MAP_PATH.exists():
            with gzip.open(_ARSO_BLOCK_MAP_PATH, "rt", encoding="utf-8") as gz:
                by_blok = json.load(gz)
            if isinstance(by_blok, dict):
                for blok, tiles in by_blok.items():
                    if isinstance(tiles, list):
                        for t_key in tiles:
                            mapping[str(t_key)] = str(blok)
    except Exception as exc:
        logger.debug("Failed to load bundled ARSO block map: %s", exc)
    _ARSO_BLOCK_MAP_CACHE = mapping
    return mapping


# ~50-vertex (lon, lat) polygon tracing Slovenia's actual international border so points in
# Austria (Klagenfurt, Villach, Graz), Italy (Trieste, Gorizia), Croatia (Zagreb), and Hungary
# immediately skip GURS/ARSO/evode LiDAR with zero network delay or warning.
_SLOVENIA_BORDER_POLY: tuple[tuple[float, float], ...] = (
    # Tripoint IT-AT-SI (Peč / Tromeja) -> east along Karavanke & Koroška (AT-SI)
    (13.714, 46.523),
    (13.860, 46.505),
    (14.020, 46.465),
    (14.170, 46.435),
    (14.320, 46.440),
    (14.520, 46.415),
    (14.680, 46.435),
    (14.800, 46.515),
    (14.950, 46.630),
    (15.100, 46.645),
    (15.320, 46.655),
    (15.520, 46.670),
    (15.720, 46.705),
    (15.960, 46.695),
    (16.030, 46.815),
    (16.120, 46.878),  # Goričko / Kuzma / Šalovci north tip
    (16.280, 46.860),
    # HU-SI border -> Prekmurje east tip (Lendava)
    (16.370, 46.760),
    (16.450, 46.620),
    (16.610, 46.475),  # Benica / Mura east tip
    # HR-SI border -> Prlekija, Haloze, Obsotelje, Posavje, Gorjanci, Bela krajina, Kolpa
    (16.410, 46.480),
    (16.220, 46.425),
    (16.050, 46.340),
    (15.860, 46.235),
    (15.690, 46.155),
    (15.710, 45.980),
    (15.650, 45.845),
    (15.460, 45.775),
    (15.340, 45.675),
    (15.320, 45.555),
    (15.180, 45.445),  # Bela krajina / Vinica south tip
    (14.920, 45.465),
    (14.680, 45.515),
    (14.480, 45.555),
    (14.220, 45.465),
    (13.920, 45.445),
    (13.680, 45.465),
    (13.550, 45.510),  # Sečovlje / Piran bay
    (13.535, 45.545),  # Piran cape
    (13.705, 45.595),  # Ankaran / Debeli rtič
    # IT-SI border -> Kras, Nova Gorica (east of Gorizia), Brda, Posočje, Kanin, Mangart
    (13.860, 45.605),
    (13.880, 45.705),
    (13.730, 45.785),
    (13.650, 45.885),
    (13.648, 45.955),  # Nova Gorica (keeps Gorizia IT at 13.622 outside)
    (13.505, 45.995),  # Goriška Brda
    (13.580, 46.120),
    (13.450, 46.245),  # Breginjski kot / Robič
    (13.420, 46.335),  # Kanin
    (13.620, 46.445),  # Predel / Mangart
)


def is_inside_slovenia(lat_deg: float, lon_deg: float) -> bool:
    """Fast pure-Python ray-casting check against Slovenia's ~50-vertex international border polygon."""
    try:
        lat_f = float(lat_deg)
        lon_f = float(lon_deg)
        if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
            return False
    except Exception:
        return False
    # Fast bbox reject
    if not (45.42 <= lat_f <= 46.89 and 13.38 <= lon_f <= 16.62):
        return False
    inside = False
    n = len(_SLOVENIA_BORDER_POLY)
    j = n - 1
    for i in range(n):
        xi, yi = _SLOVENIA_BORDER_POLY[i]
        xj, yj = _SLOVENIA_BORDER_POLY[j]
        if ((yi > lat_f) != (yj > lat_f)) and (
            lon_f < (xj - xi) * (lat_f - yi) / ((yj - yi) + 1e-12) + xi
        ):
            inside = not inside
        j = i
    return inside


def get_gurs_lidar_tile_info(lat_deg: float, lon_deg: float, radius_m: float = 350.0) -> dict[str, Any]:
    """Compute official Slovenian D96/TM (EPSG:3794) 1x1 km GURS LiDAR sheet codes genuinely intersecting ``±radius_m``."""
    lat_f = float(lat_deg)
    lon_f = float(lon_deg)
    in_slo = is_inside_slovenia(lat_f, lon_f)
    e_m, n_m = transform_coords(lon_f, lat_f, EPSG_WGS84, EPSG_D96TM)
    e_km = int(math.floor(e_m / 1000.0))
    n_km = int(math.floor(n_m / 1000.0))
    tile_code = f"TM_{e_km}_{n_km}"

    r_f = max(50.0, float(radius_m))
    box_e0, box_e1 = e_m - r_f, e_m + r_f
    box_n0, box_n1 = n_m - r_f, n_m + r_f
    e_km_min = int(math.floor((box_e0 + 1e-6) / 1000.0))
    e_km_max = int(math.floor((box_e1 - 1e-6) / 1000.0))
    n_km_min = int(math.floor((box_n0 + 1e-6) / 1000.0))
    n_km_max = int(math.floor((box_n1 - 1e-6) / 1000.0))

    # Keep ONLY tiles with genuine >= 5 m linear overlap with [E - r, E + r] x [N - r, N + r]
    # Primary tile always comes first, followed by neighboring tiles sorted by overlap area descending (max 4 for <=500 m)
    others: list[tuple[float, int, int]] = []
    for ek in range(e_km_min, e_km_max + 1):
        for nk in range(n_km_min, n_km_max + 1):
            if (ek, nk) == (e_km, n_km):
                continue
            ov_e = min(box_e1, (ek + 1) * 1000.0) - max(box_e0, ek * 1000.0)
            ov_n = min(box_n1, (nk + 1) * 1000.0) - max(box_n0, nk * 1000.0)
            if ov_e >= 5.0 and ov_n >= 5.0:
                others.append((ov_e * ov_n, ek, nk))
    others.sort(key=lambda item: -item[0])
    max_tiles = 4 if r_f <= 500.0 else 6
    tile_coords: list[tuple[int, int]] = [(e_km, n_km)] + [(ek, nk) for _, ek, nk in others[: max_tiles - 1]]

    bmap = _load_arso_block_map()
    tile_blocks: dict[str, str | None] = {}
    with _RESOLVED_CACHE_LOCK:
        for ek, nk in tile_coords:
            tk = f"{ek}_{nk}"
            tc = f"TM_{ek}_{nk}"
            tile_blocks[tc] = _RESOLVED_TILE_BLOCK_CACHE.get(tk) or bmap.get(tk)

    primary_blok = tile_blocks.get(tile_code)
    required_tiles = [f"TM_{ek}_{nk}" for ek, nk in tile_coords]
    adjacent = required_tiles[1:]
    direct_url = (
        f"{ARSO_GKOT_BASE_URL}/{primary_blok}/D96TM/{tile_code}.laz"
        if primary_blok
        else None
    )

    return {
        "in_slovenia": in_slo,
        "e_3794": round(float(e_m), 1),
        "n_3794": round(float(n_m), 1),
        "e_km": e_km,
        "n_km": n_km,
        "tile_code": tile_code,
        "blok": primary_blok,
        "tile_blocks": tile_blocks,
        "required_tiles": required_tiles,
        "direct_laz_url": direct_url,
        "intersecting_tiles": tile_coords,
        "adjacent_tiles": adjacent,
        "arso_url": ARSO_LIDAR_PORTAL_URL,
        "eprostor_url": EPROSTOR_PORTAL_URL,
    }


_ARSO_BROWSER_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}


def _candidate_blocks_for_tile(
    e_km: int,
    n_km: int,
    max_candidates: int = 4,
    *,
    exclude_blocks: set[str] | None = None,
) -> list[str]:
    """Return up to ``max_candidates`` nearest distinct ARSO ``b_XX`` blocks for ``(e_km, n_km)``."""
    bmap = _load_arso_block_map()
    if not bmap:
        return []
    ek, nk = int(e_km), int(n_km)
    excl = exclude_blocks or set()
    ordered_out: list[str] = []

    with _RESOLVED_CACHE_LOCK:
        cached_blk = _RESOLVED_TILE_BLOCK_CACHE.get(f"{ek}_{nk}")
    if cached_blk and cached_blk not in excl:
        ordered_out.append(cached_blk)

    exact = bmap.get(f"{ek}_{nk}")
    if exact and exact not in excl and exact not in ordered_out:
        ordered_out.append(exact)

    if len(ordered_out) >= max(1, int(max_candidates)):
        return ordered_out[: max(1, int(max_candidates))]

    # Collect distinct blocks of closest neighboring tiles
    scored: dict[str, int] = {}
    for k, blk in bmap.items():
        if blk in excl or blk in ordered_out:
            continue
        try:
            ke_s, kn_s = k.split("_")
            d2 = (int(ke_s) - ek) ** 2 + (int(kn_s) - nk) ** 2
        except Exception:
            continue
        prev = scored.get(blk)
        if prev is None or d2 < prev:
            scored[blk] = d2
    ordered = sorted(scored.items(), key=lambda kv: kv[1])
    for blk, _ in ordered:
        if len(ordered_out) >= max(1, int(max_candidates)):
            break
        ordered_out.append(blk)
    return ordered_out


def _probe_arso_tile_head_uncached(
    e_km: int,
    n_km: int,
    timeout_s: float = 2.5,
    *,
    exclude_blocks: set[str] | None = None,
    full_scan_on_miss: bool = True,
) -> tuple[str, str] | None:
    """Resolve a tile's true ARSO ``b_XX`` block via HEAD: nearest neighbor blocks first, then fast parallel b_11..b_38 scan."""
    ek, nk = int(e_km), int(n_km)
    tile_code = f"TM_{ek}_{nk}"
    excl = set(exclude_blocks or set())
    near_cands = _candidate_blocks_for_tile(ek, nk, max_candidates=4, exclude_blocks=excl)
    t_to = max(1.5, min(3.0, float(timeout_s)))

    def _head_one(blk: str) -> tuple[str, int | None, str]:
        url = f"{ARSO_GKOT_BASE_URL}/{blk}/D96TM/{tile_code}.laz"
        try:
            r = requests.head(
                url,
                headers=_ARSO_BROWSER_HEADERS,
                timeout=(min(2.0, t_to), t_to),
                allow_redirects=True,
            )
            st_c = int(r.status_code)
            if st_c == 200 and "text/html" not in str(r.headers.get("Content-Type") or "").lower():
                return blk, 200, url
            return blk, st_c, url
        except Exception:
            return blk, None, url

    # Phase 1: fast sequential check of nearest 4 candidate blocks (zero spam on normal tiles)
    tried: set[str] = set(excl)
    for blok in near_cands:
        tried.add(blok)
        blk_r, st_c, url_r = _head_one(blok)
        if st_c == 200:
            _save_resolved_tile_block(f"{ek}_{nk}", blk_r)
            return blk_r, url_r
        if st_c in (403, 429, 503) or st_c is None:
            return None

    # Phase 2: on genuine 404 miss for a Slovenian tile, parallel HEAD scan across remaining b_11..b_38
    if full_scan_on_miss:
        bmap = _load_arso_block_map()
        all_blks = sorted((set(bmap.values()) | set(_ALL_ARSO_BLOCKS)) - tried)
        if all_blks:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                futs = {ex.submit(_head_one, b): b for b in all_blks}
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        blk_r, st_c, url_r = fut.result()
                    except Exception:
                        continue
                    if st_c == 200:
                        _save_resolved_tile_block(f"{ek}_{nk}", blk_r)
                        for pf in futs:
                            pf.cancel()
                        return blk_r, url_r
    return None


try:
    import streamlit as _st_lidar  # type: ignore
except Exception:
    _st_lidar = None  # type: ignore

if _st_lidar is not None and hasattr(_st_lidar, "cache_data"):

    @_st_lidar.cache_data(ttl=86400 * 7, show_spinner=False)
    def _probe_arso_tile_head_cached(e_km: int, n_km: int) -> tuple[str, str] | None:
        return _probe_arso_tile_head_uncached(int(e_km), int(n_km), timeout_s=2.5)

else:

    def _probe_arso_tile_head_cached(e_km: int, n_km: int) -> tuple[str, str] | None:
        return _probe_arso_tile_head_uncached(int(e_km), int(n_km), timeout_s=2.5)


def resolve_arso_lidar_tile_url(
    e_km: int,
    n_km: int,
    *,
    probe_if_missing: bool = True,
) -> dict[str, Any] | None:
    """Resolve exact ARSO ``b_XX`` block & direct ``.laz`` URL independently for a D96/TM 1x1 km tile."""
    ek, nk = int(e_km), int(n_km)
    tile_code = f"TM_{ek}_{nk}"
    tk = f"{ek}_{nk}"
    with _RESOLVED_CACHE_LOCK:
        cached_blk = _RESOLVED_TILE_BLOCK_CACHE.get(tk)
    bmap = _load_arso_block_map()
    blok = cached_blk or bmap.get(tk)
    if blok:
        return {
            "tile_code": tile_code,
            "e_km": ek,
            "n_km": nk,
            "blok": blok,
            "url": f"{ARSO_GKOT_BASE_URL}/{blok}/D96TM/{tile_code}.laz",
        }
    if probe_if_missing:
        hit = _probe_arso_tile_head_cached(ek, nk)
        if hit is not None:
            with _RESOLVED_CACHE_LOCK:
                _RESOLVED_TILE_BLOCK_CACHE[tk] = hit[0]
            return {
                "tile_code": tile_code,
                "e_km": ek,
                "n_km": nk,
                "blok": hit[0],
                "url": hit[1],
            }
    return None


def try_autofetch_arso_lidar_tile(tile_code: str, *, timeout_s: float = 6.0) -> tuple[str, bytes] | None:
    """Fast non-blocking probe of a single ARSO GKOT/D96 LiDAR tile."""
    code = str(tile_code or "").strip()
    if not code.startswith("TM_"):
        return None
    parts = code.split("_")
    if len(parts) != 3:
        return None
    try:
        ek, nk = int(parts[1]), int(parts[2])
    except ValueError:
        return None
    resolved = resolve_arso_lidar_tile_url(ek, nk, probe_if_missing=False)
    if not resolved:
        return None

    t_conn = min(3.0, max(1.5, float(timeout_s) * 0.35))
    t_read = max(2.0, float(timeout_s) - t_conn)
    headers = {"User-Agent": "GeoSat-Plan-LiDAR/1.0"}
    try:
        r = requests.get(resolved["url"], headers=headers, timeout=(t_conn, t_read), stream=True)
        if r.status_code == 200 and "text/html" not in str(r.headers.get("Content-Type") or "").lower():
            buf = io.BytesIO()
            max_bytes = 55 * 1024 * 1024
            total = 0
            for chunk in r.iter_content(chunk_size=131072):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    r.close()
                    return None
                buf.write(chunk)
            raw = buf.getvalue()
            if len(raw) > 256 and raw[:4] == b"LASF":
                return f"{code}.laz", raw
        r.close()
    except Exception:
        pass
    return None


class _ArsoLiDARFetchFailed(Exception):
    """Internal sentinel so @st.cache_data never caches transient ARSO/network failures."""

    def __init__(self, payload: dict[str, Any] | None):
        super().__init__("ARSO LiDAR fetch failed")
        self.payload = payload


def _check_laz_backend() -> tuple[bool, str, str]:
    """Verify both ``laspy`` and a LAZ decompressor (``lazrs`` or ``laszip``) are installed."""
    try:
        import laspy  # noqa: F401
    except Exception:
        return (
            False,
            "Knjižnica laspy ni nameščena (potrebna za branje GURS/ARSO LiDAR .laz).",
            "laspy library is not installed (required to read GURS/ARSO LiDAR .laz files).",
        )
    has_laz = False
    try:
        import lazrs  # noqa: F401

        has_laz = True
    except Exception:
        try:
            import laszip  # noqa: F401

            has_laz = True
        except Exception:
            has_laz = False
    if not has_laz:
        return (
            False,
            "Knjižnica lazrs ni nameščena (potrebna za razpakiranje stisnjenih ARSO .laz listov).",
            "lazrs library is not installed (required to decompress ARSO .laz tiles).",
        )
    return True, "", ""


def _stream_laz_to_path(
    url: str,
    dest: pathlib.Path,
    *,
    timeout: tuple[float, float] = (6.0, 30.0),
    max_file_bytes: int = 65 * 1024 * 1024,
    allow_ssl_fallback: bool = False,
) -> tuple[bool, int | None, str]:
    """Stream a single ``.laz`` URL into ``dest``, verifying the ``LASF`` magic header.

    When ``allow_ssl_fallback=True`` (used for ``evode.gov.si`` where Linux containers
    often lack the SI-TRUST intermediate CA), an ``SSLError`` triggers a single clean
    retry with ``verify=False`` and locally suppressed ``InsecureRequestWarning``.
    """
    import warnings
    from urllib3.exceptions import InsecureRequestWarning

    def _do_stream(verify_ssl: bool) -> tuple[bool, int | None, str]:
        with warnings.catch_warnings():
            if not verify_ssl:
                warnings.simplefilter("ignore", InsecureRequestWarning)
            with requests.get(
                url,
                headers=_ARSO_BROWSER_HEADERS,
                timeout=timeout,
                stream=True,
                verify=verify_ssl,
            ) as r:
                st_code = int(r.status_code)
                if st_code != 200:
                    return False, st_code, f"HTTP {st_code}"
                ctype = str(r.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype:
                    return False, st_code, f"HTML namesto .laz (HTTP {st_code})"
                total = 0
                first_chunk = True
                valid_lasf = False
                with open(dest, "wb") as fp:
                    for chunk in r.iter_content(chunk_size=131072):
                        if not chunk:
                            continue
                        if first_chunk:
                            first_chunk = False
                            if not chunk.startswith(b"LASF"):
                                return False, st_code, "ni veljavna LASF datoteka"
                            valid_lasf = True
                        total += len(chunk)
                        if total > max_file_bytes:
                            return False, st_code, "presega 65 MB"
                        fp.write(chunk)
                if valid_lasf and dest.exists() and dest.stat().st_size > 256:
                    return True, st_code, ""
                return False, st_code, "prazna datoteka"

    try:
        return _do_stream(verify_ssl=True)
    except requests.exceptions.SSLError:
        if allow_ssl_fallback:
            try:
                return _do_stream(verify_ssl=False)
            except requests.exceptions.Timeout:
                return False, None, "timeout"
            except requests.exceptions.RequestException as exc2:
                return False, None, type(exc2).__name__
            except Exception as exc2:
                return False, None, str(exc2)[:60]
        return False, None, "SSL napaka"
    except requests.exceptions.Timeout:
        return False, None, "timeout"
    except requests.exceptions.RequestException as exc:
        return False, None, type(exc).__name__
    except Exception as exc:
        return False, None, str(exc)[:60]


def _download_arso_single_tile(
    rt: dict[str, Any],
    tmp_dir: str,
    *,
    headers: dict[str, str],
    t_conn: float = 8.0,
    t_read: float = 45.0,
    max_file_bytes: int = 180 * 1024 * 1024,
) -> tuple[str, str, str | None, int | None, str, str]:
    """Download a single ARSO ``.laz`` tile with 1 retry on transient error & parallel block discovery on HTTP 404."""
    t_code = str(rt["tile_code"])
    t_blok = str(rt.get("blok") or "")
    ek = int(rt.get("e_km") or int(t_code.split("_")[1]))
    nk = int(rt.get("n_km") or int(t_code.split("_")[2]))
    dest = pathlib.Path(tmp_dir) / f"{t_code}.laz"

    # Build ordered block list: tile's own resolved block first, then up to 2 nearest neighbor blocks on 404
    cand_blocks: list[str] = []
    if t_blok:
        cand_blocks.append(t_blok)
    for alt_b in _candidate_blocks_for_tile(ek, nk, max_candidates=3, exclude_blocks=set(cand_blocks)):
        if alt_b not in cand_blocks:
            cand_blocks.append(alt_b)
    if not cand_blocks:
        return t_code, "", None, 404, f"list {t_code} nima znanega bloka ARSO", f"tile {t_code} has no known ARSO block"

    st_code: int | None = None
    err_sl = ""
    err_en = ""
    attempted_blocks: list[str] = []
    all_404 = True
    full_scan_done = False

    idx = 0
    while idx < len(cand_blocks):
        blk = cand_blocks[idx]
        idx += 1
        if blk not in attempted_blocks:
            attempted_blocks.append(blk)
        t_url = f"{ARSO_GKOT_BASE_URL}/{blk}/D96TM/{t_code}.laz"
        max_attempts = 2 if idx == 1 else 1
        conn_lim = t_conn if idx == 1 else min(4.0, t_conn)
        read_lim = t_read if idx == 1 else min(25.0, t_read)

        for attempt in range(max_attempts):
            try:
                with requests.get(t_url, headers=headers, timeout=(conn_lim, read_lim), stream=True) as r:
                    st_code = int(r.status_code)
                    if r.status_code == 404:
                        err_sl = f"list {t_code} ne obstaja v bloku {blk} (HTTP 404)"
                        err_en = f"tile {t_code} not found in block {blk} (HTTP 404)"
                        break  # Try next candidate block cleanly!
                    all_404 = False
                    if r.status_code != 200:
                        err_sl = f"gis.arso.gov.si ({t_code}, blok {blk}: HTTP {st_code})"
                        err_en = f"gis.arso.gov.si ({t_code}, block {blk}: HTTP {st_code})"
                        if attempt == 0 and st_code in (429, 500, 502, 503, 504):
                            time.sleep(0.75 + 0.15 * (ek % 3))
                            continue
                        return t_code, blk, None, st_code, err_sl, err_en

                    ctype = str(r.headers.get("Content-Type") or "").lower()
                    if "text/html" in ctype:
                        err_sl = f"gis.arso.gov.si (HTML namesto .laz za {t_code} v bloku {blk}, HTTP {st_code})"
                        err_en = f"gis.arso.gov.si (HTML instead of .laz for {t_code} in block {blk}, HTTP {st_code})"
                        return t_code, blk, None, st_code, err_sl, err_en

                    total = 0
                    first_chunk = True
                    valid_lasf = False
                    hit_cap = False
                    with open(dest, "wb") as fp:
                        for chunk in r.iter_content(chunk_size=262144):
                            if not chunk:
                                continue
                            if first_chunk:
                                first_chunk = False
                                if not chunk.startswith(b"LASF"):
                                    err_sl = f"datoteka {t_code}.laz (blok {blk}) ni veljavna LAS/LAZ datoteka"
                                    err_en = f"file {t_code}.laz (block {blk}) is not a valid LAS/LAZ file"
                                    break
                                valid_lasf = True
                            total += len(chunk)
                            if total > max_file_bytes:
                                valid_lasf = False
                                hit_cap = True
                                cap_mb = int(max_file_bytes // (1024 * 1024))
                                err_sl = f"list {t_code}.laz (blok {blk}) presega omejitev {cap_mb} MB"
                                err_en = f"tile {t_code}.laz (block {blk}) exceeds {cap_mb} MB cap"
                                break
                            fp.write(chunk)
                    if valid_lasf and dest.exists() and dest.stat().st_size > 256:
                        _save_resolved_tile_block(f"{ek}_{nk}", blk)
                        return t_code, blk, str(dest), st_code, "", ""
                    # Tile WAS found at HTTP 200 in `blk`, so NEVER fall through to bogus 404 blocks!
                    if hit_cap or not valid_lasf:
                        return t_code, blk, None, st_code, err_sl, err_en
            except requests.exceptions.Timeout:
                all_404 = False
                err_sl = f"gis.arso.gov.si (timeout za {t_code}, blok {blk})"
                err_en = f"gis.arso.gov.si (timeout for {t_code}, block {blk})"
                if attempt == 0:
                    time.sleep(0.75)
                    continue
                return t_code, blk, None, st_code, err_sl, err_en
            except requests.exceptions.RequestException as dl_exc:
                all_404 = False
                err_sl = f"gis.arso.gov.si ({t_code}, blok {blk}: {type(dl_exc).__name__})"
                err_en = f"gis.arso.gov.si ({t_code}, block {blk}: {type(dl_exc).__name__})"
                if attempt == 0:
                    time.sleep(0.75)
                    continue
                return t_code, blk, None, st_code, err_sl, err_en
            except Exception as dl_exc:
                all_404 = False
                err_sl = f"gis.arso.gov.si ({t_code}, blok {blk}: {dl_exc})"
                err_en = f"gis.arso.gov.si ({t_code}, block {blk}: {dl_exc})"
                logger.debug("ARSO LiDAR download failed for %s (%s): %s", t_code, t_url, dl_exc)
                return t_code, blk, None, st_code, err_sl, err_en

        # If all initial nearest candidates returned HTTP 404, run one fast parallel HEAD scan across b_11..b_38
        if idx >= len(cand_blocks) and all_404 and not full_scan_done:
            full_scan_done = True
            hit = _probe_arso_tile_head_uncached(
                ek, nk, timeout_s=2.5, exclude_blocks=set(attempted_blocks), full_scan_on_miss=True
            )
            if hit is not None and hit[0] not in attempted_blocks:
                cand_blocks.append(hit[0])

    if all_404 and attempted_blocks:
        blk_list_s = ", ".join(attempted_blocks)
        err_sl = f"list {t_code} ne obstaja v poskušanih blokih ({blk_list_s}) (HTTP 404)"
        err_en = f"tile {t_code} not found in attempted blocks ({blk_list_s}) (HTTP 404)"
    return t_code, (attempted_blocks[0] if attempted_blocks else t_blok), None, st_code, err_sl, err_en


def _try_fetch_evode_lidar_tiles(
    t_info: dict[str, Any],
    resolved_tiles: list[dict[str, Any]],
    *,
    radius_m: float = 350.0,
    res_m: float = 2.0,
    tile_progress_cb: Callable[[int, int, str], None] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Tier 1 nationwide LiDAR fetcher: probe/stream ``.laz`` (Cycle 2 first, then Cycle 1) from ``evode.gov.si``."""
    sta_e = float(t_info["e_3794"])
    sta_n = float(t_info["n_3794"])
    primary_code = str(t_info["tile_code"])
    primary_blok = str(t_info.get("blok") or "")
    required_codes = list(t_info.get("required_tiles") or [rt["tile_code"] for rt in resolved_tiles])
    total_req = max(1, len(required_codes))

    # Candidate URL templates for Cycle 2 (newer 2023–2025) first, then Cycle 1
    def _urls_for_tile(t_code: str, t_blok: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for base in EVODE_LIDAR_CYCLE2_BASES:
            out.append(("evode_c2", f"{base}/D96TM/{t_code}.laz"))
            if t_blok:
                out.append(("evode_c2", f"{base}/{t_blok}/D96TM/{t_code}.laz"))
        for base in EVODE_LIDAR_CYCLE1_BASES:
            if t_blok:
                out.append(("evode_c1", f"{base}/{t_blok}/D96TM/{t_code}.laz"))
        return out

    # Fast probe on primary tile only (short 6s connect timeout) with SI-TRUST SSL fallback
    primary_rt = (
        resolved_tiles[0]
        if resolved_tiles
        else {"tile_code": primary_code, "e_km": t_info["e_km"], "n_km": t_info["n_km"], "blok": primary_blok}
    )
    last_reason = "nedosegljiv"
    winning_pattern: tuple[str, str] | None = None

    with tempfile.TemporaryDirectory(prefix="geosat_evode_lidar_") as tmp_dir:
        p_dest = pathlib.Path(tmp_dir) / f"{primary_rt['tile_code']}.laz"
        for cycle_tag, p_url in _urls_for_tile(primary_rt["tile_code"], str(primary_rt.get("blok") or "")):
            ok, st_code, reason = _stream_laz_to_path(
                p_url, p_dest, timeout=(6.0, 30.0), allow_ssl_fallback=True
            )
            if ok:
                winning_pattern = (cycle_tag, p_url.rsplit("/" + primary_rt["tile_code"] + ".laz", 1)[0])
                break
            last_reason = reason or (f"HTTP {st_code}" if st_code else "nedosegljiv")
            if "SSL" in last_reason or "Connection" in last_reason or st_code in (403, 503):
                break

        if winning_pattern is None:
            return None, f"evode.gov.si ({last_reason})"

        cycle_tag, base_dir_url = winning_pattern
        tmp_paths: list[str] = [str(p_dest)]
        downloaded_codes: list[str] = [primary_rt["tile_code"]]
        if tile_progress_cb is not None:
            try:
                tile_progress_cb(1, total_req, primary_rt["tile_code"])
            except Exception:
                pass

        # Fetch remaining intersecting tiles concurrently (up to 4 workers) with 1 retry + per-tile blok 404 fallback
        rest_tiles = [rt for rt in resolved_tiles[1:] if rt["tile_code"] != primary_rt["tile_code"]]
        missing_rts: list[dict[str, Any]] = []
        done_cnt = 1
        done_lock = threading.Lock()

        if rest_tiles:
            prim_blok = str(primary_rt.get("blok") or "")
            uses_blok_in_url = bool(prim_blok and f"/{prim_blok}/" in base_dir_url)

            def _dl_rest(rt: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
                tc = str(rt["tile_code"])
                ek = int(rt.get("e_km") or int(tc.split("_")[1]))
                nk = int(rt.get("n_km") or int(tc.split("_")[2]))
                tb = str(rt.get("blok") or "")
                d_path = pathlib.Path(tmp_dir) / f"{tc}.laz"

                cand_urls: list[tuple[str, str]] = []
                if uses_blok_in_url:
                    blks = [tb] if tb else []
                    for ab in _candidate_blocks_for_tile(ek, nk, max_candidates=3, exclude_blocks=set(blks)):
                        blks.append(ab)
                    for b_try in blks:
                        cand_urls.append((b_try, base_dir_url.replace(f"/{prim_blok}/", f"/{b_try}/") + f"/{tc}.laz"))
                else:
                    cand_urls.append((tb, f"{base_dir_url}/{tc}.laz"))

                for u_idx, (b_try, cand_u) in enumerate(cand_urls):
                    max_att = 2 if u_idx == 0 else 1
                    for att in range(max_att):
                        ok_r, st_r, _ = _stream_laz_to_path(
                            cand_u, d_path, timeout=(6.0, 28.0), allow_ssl_fallback=True
                        )
                        if ok_r:
                            if b_try:
                                with _RESOLVED_CACHE_LOCK:
                                    _RESOLVED_TILE_BLOCK_CACHE[f"{ek}_{nk}"] = b_try
                            return rt, str(d_path)
                        if st_r == 404:
                            break
                        if att == 0:
                            time.sleep(0.7)
                return rt, None

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(rest_tiles))) as ex:
                for rt, p_str in ex.map(_dl_rest, rest_tiles):
                    if p_str is not None:
                        tmp_paths.append(p_str)
                        downloaded_codes.append(str(rt["tile_code"]))
                    else:
                        missing_rts.append(rt)
                    with done_lock:
                        done_cnt += 1
                        if tile_progress_cb is not None:
                            try:
                                tile_progress_cb(done_cnt, total_req, str(rt["tile_code"]))
                            except Exception:
                                pass

        # If any corner/edge tiles were missing on eVode, supplement seamlessly from gis.arso.gov.si before mosaicking!
        if missing_rts:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(missing_rts))) as ex_arso:
                sup_res = list(
                    ex_arso.map(
                        lambda rt: _download_arso_single_tile(
                            rt, tmp_dir, headers=dict(_ARSO_BROWSER_HEADERS), t_conn=6.0, t_read=25.0
                        ),
                        missing_rts,
                    )
                )
            for tc_s, _tb_s, p_s, _st_s, _esl, _een in sup_res:
                if p_s is not None:
                    tmp_paths.append(p_s)
                    downloaded_codes.append(tc_s)

        lidar_res = process_lidar_pointcloud(
            tmp_paths,
            sta_e,
            sta_n,
            target_epsg=CRS_D96TM,
            radius_m=float(radius_m),
            res_m=float(res_m),
        )
        # TemporaryDirectory cleans up all .laz files immediately on exit!

    if not lidar_res.get("ok"):
        return None, f"evode.gov.si ({lidar_res.get('error') or 'obdelava ni uspela'})"

    loaded_tiles, missing_tiles = _deduplicate_tile_status(required_codes, downloaded_codes)
    is_partial = bool(missing_tiles)
    lidar_res["source_type"] = f"{cycle_tag}_laz"
    lidar_res["tile_code"] = primary_code
    lidar_res["tile_codes"] = loaded_tiles
    lidar_res["loaded_tiles"] = loaded_tiles
    lidar_res["downloaded_tiles"] = loaded_tiles
    lidar_res["missing_tiles"] = missing_tiles
    lidar_res["failed_tiles"] = missing_tiles
    lidar_res["blok"] = primary_blok or None
    lidar_res["arso_auto"] = True
    lidar_res["lidar_status"] = "partial" if is_partial else "ok"
    lidar_res["lidar_diagnostic"] = (
        f"Delno naloženi eVode LiDAR listi ({', '.join(loaded_tiles)}); manjkajoči listi: {', '.join(missing_tiles)}."
        if is_partial
        else ""
    )
    lidar_res["lidar_diagnostic_en"] = (
        f"Partially loaded eVode LiDAR tiles ({', '.join(loaded_tiles)}); missing tiles: {', '.join(missing_tiles)}."
        if is_partial
        else ""
    )
    return lidar_res, ""


def _try_fetch_gurs_wcs_ndsm(
    lat_deg: float,
    lon_deg: float,
    t_info: dict[str, Any],
    *,
    radius_m: float = 350.0,
    res_m: float = 2.0,
) -> tuple[dict[str, Any] | None, str]:
    """Tier 2 nationwide raster DSM fallback: fetch a 700x700 m (EPSG:3794) GURS WCS ``DMP`` GeoTIFF cutout and subtract ``DMR``/DEM."""
    sta_e = float(t_info["e_3794"])
    sta_n = float(t_info["n_3794"])
    r_f = max(50.0, float(radius_m))
    res_f = max(1.0, float(res_m))
    min_e, max_e = sta_e - r_f, sta_e + r_f
    min_n, max_n = sta_n - r_f, sta_n + r_f
    nx = max(16, int(round((max_e - min_e) / res_f)) + 1)
    ny = max(16, int(round((max_n - min_n) / res_f)) + 1)

    def _fetch_wcs_tiff(base_url: str, cov_id: str) -> tuple[np.ndarray | None, str]:
        params = {
            "SERVICE": "WCS",
            "VERSION": "1.0.0",
            "REQUEST": "GetCoverage",
            "COVERAGE": cov_id,
            "CRS": "EPSG:3794",
            "BBOX": f"{min_e:.2f},{min_n:.2f},{max_e:.2f},{max_n:.2f}",
            "WIDTH": str(nx),
            "HEIGHT": str(ny),
            "FORMAT": "GeoTIFF",
        }
        try:
            r = requests.get(base_url, params=params, headers=_ARSO_BROWSER_HEADERS, timeout=(6.0, 20.0))
            if r.status_code != 200:
                return None, f"HTTP {r.status_code}"
            ctype = str(r.headers.get("Content-Type") or "").lower()
            if "tiff" not in ctype and not r.content[:4] in (b"II*\x00", b"MM\x00*"):
                return None, f"neveljaven odziv ({ctype[:30] or 'xml'})"
            import rasterio

            with rasterio.MemoryFile(r.content) as mf:
                with mf.open() as ds:
                    arr = ds.read(1).astype(np.float32)
                    nod = ds.nodata
                    if nod is not None and math.isfinite(float(nod)):
                        arr[arr == float(nod)] = np.nan
                    arr[(arr < -50.0) | (arr > 3500.0)] = np.nan
            if arr.shape != (ny, nx):
                from PIL import Image

                im = Image.fromarray(np.where(np.isfinite(arr), arr, np.nan).astype(np.float32), mode="F").resize(
                    (nx, ny), resample=Image.Resampling.BILINEAR
                )
                arr = np.asarray(im, dtype=np.float32)
            return arr, ""
        except requests.exceptions.Timeout:
            return None, "timeout"
        except requests.exceptions.RequestException as exc:
            return None, type(exc).__name__
        except Exception as exc:
            return None, str(exc)[:60]

    dmp_arr: np.ndarray | None = None
    working_wcs: str | None = None
    last_reason = "nedosegljiv"

    for wcs_url in GURS_WCS_ENDPOINTS:
        for cov in ("SI.GURS.ZPDZ:DMP", "SI.GURS.ZPDZ:DMP1"):
            arr, err = _fetch_wcs_tiff(wcs_url, cov)
            if arr is not None and np.any(np.isfinite(arr)):
                dmp_arr = arr
                working_wcs = wcs_url
                break
            last_reason = err or "nedosegljiv"
            if "HTTP 403" in last_reason or "Connection" in last_reason or "timeout" in last_reason:
                break
        if dmp_arr is not None:
            break

    if dmp_arr is None or working_wcs is None:
        return None, f"GURS WCS ({last_reason})"

    # Fetch matching DMR from same WCS, or fall back to local morphological ground envelope
    dmr_arr: np.ndarray | None = None
    for dmr_cov in ("SI.GURS.ZPDZ:DMR", "SI.GURS.ZPDZ:DMR1"):
        arr_d, _ = _fetch_wcs_tiff(working_wcs, dmr_cov)
        if arr_d is not None and np.any(np.isfinite(arr_d)):
            dmr_arr = arr_d
            break

    valid_mask = np.isfinite(dmp_arr)
    dmp_filled = _fill_nan_nearest(dmp_arr)
    if dmr_arr is not None:
        dmr_filled = _fill_nan_nearest(dmr_arr)
    else:
        # Fallback ground surface if WCS DMR unavailable: local minimum filter (~30 m window)
        try:
            from scipy.ndimage import grey_opening

            dmr_filled = grey_opening(dmp_filled, size=(15, 15)).astype(np.float32)
        except Exception:
            dmr_filled = np.full_like(dmp_filled, float(np.nanpercentile(dmp_filled, 10)), dtype=np.float32)

    ndsm_grid = np.where(valid_mask, np.clip(dmp_filled - dmr_filled, 0.0, 80.0), 0.0).astype(np.float32)
    x_coords = np.linspace(min_e, max_e, nx, dtype=np.float64)
    y_coords = np.linspace(max_n, min_n, ny, dtype=np.float64)
    ix0 = int(np.argmin(np.abs(x_coords - sta_e)))
    iy0 = int(np.argmin(np.abs(y_coords - sta_n)))
    sta_dmr = float(dmr_filled[iy0, ix0]) if np.isfinite(dmr_filled[iy0, ix0]) else None

    return {
        "ok": True,
        "source_type": "gurs_wcs_dmp",
        "tile_code": str(t_info["tile_code"]),
        "tile_codes": [f"WCS:{t_info['tile_code']}"],
        "downloaded_tiles": [f"WCS:{t_info['tile_code']}"],
        "failed_tiles": [],
        "blok": t_info.get("blok"),
        "arso_auto": True,
        "lidar_status": "ok",
        "lidar_diagnostic": "",
        "lidar_diagnostic_en": "",
        "dmr_grid": dmr_filled,
        "dmp_grid": dmp_filled,
        "ndsm_grid": ndsm_grid,
        "lidar_building_grid": np.zeros_like(ndsm_grid, dtype=np.float32),
        "lidar_veg_grid": np.zeros_like(ndsm_grid, dtype=np.float32),
        "valid_mask": valid_mask,
        "x_coords": x_coords,
        "y_coords": y_coords,
        "station_dmr_m": sta_dmr,
        "res_m": float(res_f),
        "point_count": int(np.sum(valid_mask)),
        "coverage_pct": round(100.0 * float(np.mean(valid_mask)), 1),
        "file_names": [f"GURS_WCS_DMP_{t_info['tile_code']}.tif"],
        "error": None,
    }, ""


_TILE_PROG_LOCAL = threading.local()


def _fetch_arso_lidar_tiles_uncached(
    lat_deg: float,
    lon_deg: float,
    *,
    radius_m: float = 350.0,
    res_m: float = 2.0,
    timeout_s: float = 45.0,
    tile_progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Nationwide Slovenian LiDAR/DSM fetcher:
    1. ``gis.arso.gov.si`` (Primary official ARSO GKOT ``.laz`` tiles via parallel 4-worker per-tile block lookup & b_11..b_38 404 fallback)
    2. ``evode.gov.si`` & GURS Public WCS (automatic fallback ONLY if ``gis.arso.gov.si`` fails, with 15-min dead-endpoint cooldown so dead servers never stall future runs)
    """
    if tile_progress_cb is None:
        tile_progress_cb = getattr(_TILE_PROG_LOCAL, "cb", None)

    t_info = get_gurs_lidar_tile_info(lat_deg, lon_deg, radius_m=radius_m)
    if not t_info["in_slovenia"]:
        return {
            "ok": False,
            "lidar_status": "outside_slovenia",
            "lidar_diagnostic": "",
            "lidar_diagnostic_en": "",
        }

    sta_e = float(t_info["e_3794"])
    sta_n = float(t_info["n_3794"])
    primary_code = str(t_info["tile_code"])
    primary_blok = str(t_info.get("blok") or "")
    required_codes: list[str] = list(t_info.get("required_tiles") or [primary_code])

    laz_ok, laz_err_sl, laz_err_en = _check_laz_backend()

    # Resolve EACH intersecting tile's ARSO blok independently (never assume corner tiles share primary blok!)
    resolved_tiles: list[dict[str, Any]] = []
    seen_tc: set[str] = set()
    for ek, nk in t_info["intersecting_tiles"]:
        tc = f"TM_{ek}_{nk}"
        if tc in seen_tc:
            continue
        seen_tc.add(tc)
        res_t = resolve_arso_lidar_tile_url(ek, nk, probe_if_missing=False)
        if res_t is None:
            res_t = resolve_arso_lidar_tile_url(ek, nk, probe_if_missing=True)
        if res_t is not None:
            resolved_tiles.append(res_t)
        else:
            cands = _candidate_blocks_for_tile(ek, nk, max_candidates=2)
            if cands:
                resolved_tiles.append(
                    {
                        "tile_code": tc,
                        "e_km": int(ek),
                        "n_km": int(nk),
                        "blok": cands[0],
                        "url": f"{ARSO_GKOT_BASE_URL}/{cands[0]}/D96TM/{tc}.laz",
                    }
                )

    tier_notes: list[str] = []

    # Tier 1 (PRIMARY): gis.arso.gov.si .laz tiles (parallel 4-worker per-tile blok lookup + 180 MB chunked streaming)
    last_http_status: int | None = None
    last_err_reason_sl: str = ""
    last_err_reason_en: str = ""
    downloaded_codes: list[str] = []
    downloaded_bloks: list[str] = []

    if laz_ok and resolved_tiles:
        headers = dict(_ARSO_BROWSER_HEADERS)
        t_conn = 8.0
        t_read = max(30.0, float(timeout_s))
        max_file_bytes = 180 * 1024 * 1024  # 180 MB cap (safe via 500k-point chunked disk reader)
        total_req = max(1, len(resolved_tiles))
        done_cnt = 0
        done_lock = threading.Lock()

        with tempfile.TemporaryDirectory(prefix="geosat_arso_lidar_") as tmp_dir:
            def _dl_one(rt: dict[str, Any]) -> tuple[str, str, str | None, int | None, str, str]:
                nonlocal done_cnt
                res_tuple = _download_arso_single_tile(
                    rt,
                    tmp_dir,
                    headers=headers,
                    t_conn=t_conn,
                    t_read=t_read,
                    max_file_bytes=max_file_bytes,
                )
                with done_lock:
                    done_cnt += 1
                    if tile_progress_cb is not None:
                        try:
                            b_used = res_tuple[1] or str(rt.get("blok") or "")
                            lbl_t = f"{rt['tile_code']} ({b_used})" if b_used else str(rt["tile_code"])
                            tile_progress_cb(done_cnt, total_req, lbl_t)
                        except Exception:
                            pass
                return res_tuple

            tmp_paths: list[str] = []
            n_workers = max(1, min(4, len(resolved_tiles)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as ex:
                results = list(ex.map(_dl_one, resolved_tiles))
            for t_code, t_blok, path_str, st_code, e_sl, e_en in results:
                if st_code is not None:
                    last_http_status = st_code
                if path_str is not None:
                    tmp_paths.append(path_str)
                    downloaded_codes.append(t_code)
                    if t_blok and t_blok not in downloaded_bloks:
                        downloaded_bloks.append(t_blok)
                else:
                    if e_sl and not last_err_reason_sl:
                        last_err_reason_sl = e_sl
                        last_err_reason_en = e_en

            if tmp_paths:
                lidar_res = process_lidar_pointcloud(
                    tmp_paths,
                    sta_e,
                    sta_n,
                    target_epsg=CRS_D96TM,
                    radius_m=float(radius_m),
                    res_m=float(res_m),
                )
                # TemporaryDirectory deletes all temporary .laz files immediately upon exiting `with`!
                if lidar_res.get("ok"):
                    loaded_tiles, missing_tiles = _deduplicate_tile_status(required_codes, downloaded_codes)
                    is_partial = bool(missing_tiles)
                    lidar_res["source_type"] = "arso_auto_laz"
                    lidar_res["tile_code"] = primary_code
                    lidar_res["tile_codes"] = loaded_tiles
                    lidar_res["loaded_tiles"] = loaded_tiles
                    lidar_res["downloaded_tiles"] = loaded_tiles
                    lidar_res["missing_tiles"] = missing_tiles
                    lidar_res["failed_tiles"] = missing_tiles
                    lidar_res["blok"] = downloaded_bloks[0] if downloaded_bloks else primary_blok
                    lidar_res["arso_auto"] = True
                    lidar_res["lidar_status"] = "partial" if is_partial else "ok"
                    if is_partial:
                        lidar_res["lidar_diagnostic"] = (
                            f"Delno naloženi ARSO LiDAR listi ({', '.join(loaded_tiles)}); "
                            f"manjkajoči robni listi: {', '.join(missing_tiles)}."
                        )
                        lidar_res["lidar_diagnostic_en"] = (
                            f"Partially loaded ARSO LiDAR tiles ({', '.join(loaded_tiles)}); "
                            f"missing corner tiles: {', '.join(missing_tiles)}."
                        )
                    else:
                        lidar_res["lidar_diagnostic"] = ""
                        lidar_res["lidar_diagnostic_en"] = ""
                    return lidar_res
                err_p = str(lidar_res.get("error") or f"obdelava {primary_code} ni uspela")
                tier_notes.append(f"gis.arso.gov.si ({err_p})")
            else:
                arso_note = last_err_reason_sl or (
                    f"gis.arso.gov.si (HTTP {last_http_status})" if last_http_status else "gis.arso.gov.si (nedosegljiv)"
                )
                tier_notes.append(arso_note)
    elif not laz_ok:
        tier_notes.append(laz_err_sl)
    else:
        tier_notes.append(f"list {primary_code} ni najden v indeksu ARSO LiDAR")

    # Tier 2 (FALLBACK): evode.gov.si — skipped cleanly for 15 min if previously dead/404
    if laz_ok and not _is_endpoint_in_cooldown("evode_lidar"):
        ev_res, ev_note = _try_fetch_evode_lidar_tiles(
            t_info,
            resolved_tiles,
            radius_m=float(radius_m),
            res_m=float(res_m),
            tile_progress_cb=tile_progress_cb,
        )
        if ev_res is not None and ev_res.get("ok"):
            return ev_res
        if ev_note:
            _mark_endpoint_dead("evode_lidar", cooldown_s=900.0)
            tier_notes.append(ev_note)

    # Tier 3 (FALLBACK): GURS Public WCS DMP — skipped cleanly for 15 min if previously 403/ConnectionError
    if not _is_endpoint_in_cooldown("gurs_wcs"):
        wcs_res, wcs_note = _try_fetch_gurs_wcs_ndsm(
            lat_deg, lon_deg, t_info, radius_m=float(radius_m), res_m=float(res_m)
        )
        if wcs_res is not None and wcs_res.get("ok"):
            return wcs_res
        if wcs_note:
            _mark_endpoint_dead("gurs_wcs", cooldown_s=900.0)
            tier_notes.append(wcs_note)

    all_tiers = "; ".join(tier_notes) if tier_notes else "ARSO/GURS LiDAR nedosegljiv"
    diag_sl = (
        f"Samodejni prenos LiDAR/DMP za list {primary_code} trenutno ni uspel ({all_tiers}) — "
        f"uporabljen rezervni model GURS Kataster stavb + OSM + Meta/WRI + WorldCover + DEM. "
        f"Nov 2023–2025 nDMP (.tif) ali GKOT (.laz) lahko prenesete na {CLSS_PORTAL_URL} in naložite ročno spodaj."
    )
    diag_en = (
        f"Automatic LiDAR/DSM fetch for tile {primary_code} failed ({all_tiers}) — "
        f"falling back to GURS Building Cadastre + OSM + Meta/WRI + WorldCover + DEM. "
        f"You can download the 2023–2025 nDMP (.tif) or GKOT (.laz) from {CLSS_PORTAL_URL} and upload it below."
    )
    return {
        "ok": False,
        "arso_unavailable": True,
        "lidar_status": "failed",
        "lidar_diagnostic": diag_sl,
        "lidar_diagnostic_en": diag_en,
        "http_status": last_http_status,
        "tile_code": primary_code,
        "blok": primary_blok or (resolved_tiles[0]["blok"] if resolved_tiles else None),
        "status_note_sl": diag_sl,
        "status_note_en": diag_en,
    }


if _st_lidar is not None and hasattr(_st_lidar, "cache_data"):

    @_st_lidar.cache_data(ttl=86400, max_entries=12, show_spinner=False)
    def _fetch_arso_lidar_tiles_cached(lat_r: float, lon_r: float, radius_i: int, res_i: int) -> dict[str, Any]:
        res = _fetch_arso_lidar_tiles_uncached(lat_r, lon_r, radius_m=float(radius_i), res_m=float(res_i), timeout_s=45.0)
        # Raise sentinel on failure so @st.cache_data NEVER caches transient 503/timeout failures for 24h!
        if not isinstance(res, dict) or not res.get("ok"):
            raise _ArsoLiDARFetchFailed(res)
        return res

else:

    def _fetch_arso_lidar_tiles_cached(lat_r: float, lon_r: float, radius_i: int, res_i: int) -> dict[str, Any]:
        res = _fetch_arso_lidar_tiles_uncached(lat_r, lon_r, radius_m=float(radius_i), res_m=float(res_i), timeout_s=45.0)
        if not isinstance(res, dict) or not res.get("ok"):
            raise _ArsoLiDARFetchFailed(res)
        return res


def fetch_arso_lidar_tiles(
    lat_deg: float,
    lon_deg: float,
    *,
    radius_m: float = 350.0,
    res_m: float = 2.0,
    timeout_s: float = 45.0,
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Automatic on-demand ARSO/GURS LiDAR (``.laz``, D96/TM) fetcher for Slovenia.

    - Returns ``{"ok": False, "lidar_status": "outside_slovenia", ...}`` immediately outside Slovenia.
    - Fetches all required genuinely-intersecting tiles (1–4) concurrently into ``TemporaryDirectory()``, builds ``2 m`` DMR/DMP/nDSM via streaming chunks, and deletes ``.laz`` immediately.
    - Caches ONLY successful ``2 m`` numpy arrays (``max_entries=12``, 24 h TTL); transient failures are never cached.
    """
    t_info = get_gurs_lidar_tile_info(lat_deg, lon_deg, radius_m=radius_m)
    if not t_info["in_slovenia"]:
        return {
            "ok": False,
            "lidar_status": "outside_slovenia",
            "lidar_diagnostic": "",
            "lidar_diagnostic_en": "",
        }

    req_tiles = list(t_info.get("required_tiles") or [t_info["tile_code"]])
    t_blks = t_info.get("tile_blocks") or {}
    if progress_cb is not None:
        n_req = len(req_tiles)
        tile_desc = ", ".join(f"{tc} ({t_blks[tc]})" if t_blks.get(tc) else tc for tc in req_tiles)
        if n_req > 1:
            progress_cb(f"GURS/ARSO LiDAR listi 0/{n_req} ({tile_desc}) — vzporedni prenos...")
        else:
            progress_cb(f"GURS/ARSO LiDAR list 0/1 ({tile_desc}) — prenos...")

    def _tile_cb(done_n: int, tot_n: int, lbl_t: str) -> None:
        if progress_cb is not None:
            progress_cb(f"GURS/ARSO LiDAR listi {done_n}/{tot_n} ({lbl_t})...")

    lat_r = round(float(lat_deg), 4)
    lon_r = round(float(lon_deg), 4)
    r_i = int(round(max(50.0, float(radius_m))))
    res_i = int(round(max(1.0, float(res_m))))
    _TILE_PROG_LOCAL.cb = _tile_cb if progress_cb is not None else None
    try:
        res_out = _fetch_arso_lidar_tiles_cached(lat_r, lon_r, r_i, res_i)
        if progress_cb is not None and isinstance(res_out, dict) and res_out.get("ok"):
            n_ok = len(res_out.get("loaded_tiles") or res_out.get("tile_codes") or [t_info["tile_code"]])
            progress_cb(f"GURS/ARSO LiDAR listi {n_ok}/{len(req_tiles)} naloženi (2 m nDSM pripravljen).")
        return res_out
    except _ArsoLiDARFetchFailed as fail_exc:
        if isinstance(fail_exc.payload, dict):
            return fail_exc.payload
        return {
            "ok": False,
            "arso_unavailable": True,
            "lidar_status": "failed",
            "lidar_diagnostic": f"Samodejni prenos ARSO LiDAR ({t_info['tile_code']}) ni uspel.",
            "lidar_diagnostic_en": f"Automatic ARSO LiDAR fetch ({t_info['tile_code']}) failed.",
            "tile_code": t_info["tile_code"],
        }
    except Exception as exc:
        return {
            "ok": False,
            "arso_unavailable": True,
            "lidar_status": "failed",
            "lidar_diagnostic": f"Napaka pri prenosu ARSO LiDAR ({t_info['tile_code']}): {exc}",
            "lidar_diagnostic_en": f"ARSO LiDAR fetch error ({t_info['tile_code']}): {exc}",
            "tile_code": t_info["tile_code"],
        }
    finally:
        _TILE_PROG_LOCAL.cb = None


def _fill_nan_nearest(grid: np.ndarray) -> np.ndarray:
    """Fill NaN gaps in a 2D float32 grid using exact Euclidean nearest neighbor (scipy or NumPy fallback)."""
    arr = np.asarray(grid, dtype=np.float32)
    valid = np.isfinite(arr)
    if np.all(valid) or not np.any(valid):
        return arr.copy()

    try:
        from scipy.ndimage import distance_transform_edt

        _, indices = distance_transform_edt(~valid, return_indices=True)
        filled = arr[indices[0], indices[1]].astype(np.float32)
        return filled
    except Exception:
        # Pure-NumPy iterative 3x3 neighbor fill fallback
        out = arr.copy()
        for _ in range(32):
            nan_m = ~np.isfinite(out)
            if not np.any(nan_m):
                break
            pad = np.pad(out, 1, mode="edge")
            acc = np.zeros_like(out, dtype=np.float64)
            cnt = np.zeros_like(out, dtype=np.int32)
            for dy in (0, 1, 2):
                for dx in (0, 1, 2):
                    if dy == 1 and dx == 1:
                        continue
                    nbr = pad[dy : dy + out.shape[0], dx : dx + out.shape[1]]
                    ok = np.isfinite(nbr)
                    acc[ok] += nbr[ok]
                    cnt[ok] += 1
            upd = nan_m & (cnt > 0)
            if not np.any(upd):
                break
            out[upd] = (acc[upd] / cnt[upd]).astype(np.float32)
        still_nan = ~np.isfinite(out)
        if np.any(still_nan):
            med_val = float(np.nanmedian(out)) if np.any(np.isfinite(out)) else 0.0
            out[still_nan] = np.float32(med_val)
        return out


def _cell_quantile_2d(
    col_idx: np.ndarray,
    row_idx: np.ndarray,
    z_vals: np.ndarray,
    ny: int,
    nx: int,
    q: float,
) -> np.ndarray:
    """Fast vectorized per-cell quantile ``q`` (in ``[0, 1]``) on a ``(ny, nx)`` grid."""
    out = np.full((ny, nx), np.nan, dtype=np.float32)
    if z_vals.size == 0:
        return out

    cell_id = row_idx.astype(np.int64) * int(nx) + col_idx.astype(np.int64)
    # Lexicographical sort by (cell_id, z_vals) so each cell's z values are contiguous and sorted
    order = np.lexsort((z_vals, cell_id))
    c_sorted = cell_id[order]
    z_sorted = z_vals[order]

    uniq_cells, first_idx, counts = np.unique(c_sorted, return_index=True, return_counts=True)
    q_clamped = max(0.0, min(1.0, float(q)))
    offsets = np.rint(q_clamped * (counts - 1)).astype(np.int64)
    picked_z = z_sorted[first_idx + offsets].astype(np.float32)

    out.ravel()[uniq_cells] = picked_z
    return out


def _extract_las_bytes(src: Any) -> tuple[str, bytes]:
    """Normalize a file path, ``(name, bytes)`` tuple, or Streamlit ``UploadedFile`` into ``(name, bytes)``."""
    if isinstance(src, tuple) and len(src) == 2 and isinstance(src[1], (bytes, bytearray)):
        return str(src[0]), bytes(src[1])
    if isinstance(src, (bytes, bytearray)):
        return "lidar.las", bytes(src)
    if isinstance(src, str):
        with open(src, "rb") as fp:
            return src, fp.read()
    if hasattr(src, "getvalue"):
        name = str(getattr(src, "name", "lidar.las"))
        return name, bytes(src.getvalue())
    if hasattr(src, "read"):
        name = str(getattr(src, "name", "lidar.las"))
        pos = src.tell() if hasattr(src, "tell") else None
        if hasattr(src, "seek"):
            src.seek(0)
        data = bytes(src.read())
        if pos is not None and hasattr(src, "seek"):
            src.seek(pos)
        return name, data
    raise TypeError(f"Unsupported LiDAR source type: {type(src)!r}")


def _merge_chunk_top_k(
    cell_id: np.ndarray,
    z_vals: np.ndarray,
    top_grids: list[np.ndarray],
    cnt_grid: np.ndarray,
) -> None:
    """Stream-merge one chunk's ``(cell_id, z_vals)`` into running per-cell top-k max grids (in-place)."""
    if z_vals.size == 0:
        return
    k = len(top_grids)
    order = np.lexsort((z_vals, cell_id))
    c_sorted = cell_id[order]
    z_sorted = z_vals[order].astype(np.float32, copy=False)
    uniq, first_idx, counts = np.unique(c_sorted, return_index=True, return_counts=True)
    last_idx = first_idx + counts - 1
    cnt_grid.ravel()[uniq] += counts.astype(np.int32)

    cols: list[np.ndarray] = [g.ravel()[uniq] for g in top_grids]
    for rank in range(k):
        idx_r = np.maximum(first_idx, last_idx - rank)
        c_r = np.where(counts > rank, z_sorted[idx_r], np.float32(-np.inf)).astype(np.float32)
        cols.append(c_r)
    stacked = np.sort(np.vstack(cols), axis=0)
    for rank in range(k):
        top_grids[rank].ravel()[uniq] = stacked[-(rank + 1)]


def _merge_chunk_bottom_k(
    cell_id: np.ndarray,
    z_vals: np.ndarray,
    bot_grids: list[np.ndarray],
    cnt_grid: np.ndarray,
) -> None:
    """Stream-merge one chunk's ``(cell_id, z_vals)`` into running per-cell bottom-k min grids (in-place)."""
    if z_vals.size == 0:
        return
    k = len(bot_grids)
    order = np.lexsort((z_vals, cell_id))
    c_sorted = cell_id[order]
    z_sorted = z_vals[order].astype(np.float32, copy=False)
    uniq, first_idx, counts = np.unique(c_sorted, return_index=True, return_counts=True)
    last_idx = first_idx + counts - 1
    cnt_grid.ravel()[uniq] += counts.astype(np.int32)

    cols: list[np.ndarray] = [g.ravel()[uniq] for g in bot_grids]
    for rank in range(k):
        idx_r = np.minimum(last_idx, first_idx + rank)
        c_r = np.where(counts > rank, z_sorted[idx_r], np.float32(np.inf)).astype(np.float32)
        cols.append(c_r)
    stacked = np.sort(np.vstack(cols), axis=0)
    for rank in range(k):
        bot_grids[rank].ravel()[uniq] = stacked[rank]


def process_lidar_pointcloud(
    las_sources: Sequence[Any] | Any,
    station_e: float,
    station_n: float,
    *,
    target_epsg: str = CRS_D96TM,
    radius_m: float = 350.0,
    res_m: float = 2.0,
) -> dict[str, Any]:
    """Stream-read one or more GURS ``.las``/``.laz`` point clouds, clip to ``±radius_m``, and rasterize ``2 m`` DMR/DMP/nDSM.

    Uses constant-memory chunked streaming (``250,000`` points per chunk) directly into ``(ny, nx)``
    grids so even 4 dense ``100+ MB`` ARSO tiles peak at ``< 40 MB`` Python RAM (safe on Streamlit Cloud 1 GB RAM).

    Uses standard ASPRS classification codes:
    - Class ``2`` = Ground (``DMR`` — robust low-order statistic + linear/nearest interpolation under buildings)
    - Classes ``3, 4, 5`` = Low/Medium/High Vegetation (``lidar_veg_grid``)
    - Class ``6`` = Buildings (``lidar_building_grid``)
    - Excludes noise classes ``7`` and ``18`` from surface ``DMP`` (robust high-order statistic).
    """
    import laspy

    sources_list = [las_sources] if not isinstance(las_sources, (list, tuple)) or (
        isinstance(las_sources, tuple) and len(las_sources) == 2 and isinstance(las_sources[1], (bytes, bytearray))
    ) else list(las_sources)

    r_f = max(50.0, float(radius_m))
    res_f = max(0.5, float(res_m))
    sta_e_f = float(station_e)
    sta_n_f = float(station_n)

    # Always clip in EPSG:3794 if station is in D96/TM; support arbitrary metric target_epsg too
    x_2m = np.arange(sta_e_f - r_f, sta_e_f + r_f + 1e-6, res_f, dtype=np.float64)
    y_2m = np.arange(sta_n_f + r_f, sta_n_f - r_f - 1e-6, -res_f, dtype=np.float64)
    ny, nx = int(y_2m.size), int(x_2m.size)
    x_min, x_max = float(x_2m[0]) - 0.5 * res_f, float(x_2m[-1]) + 0.5 * res_f
    y_min, y_max = float(y_2m[-1]) - 0.5 * res_f, float(y_2m[0]) + 0.5 * res_f

    # Constant-memory running per-cell accumulators (~6 MB total for 351x351 grid!)
    gnd_bot = [np.full((ny, nx), np.float32(np.inf), dtype=np.float32) for _ in range(2)]
    gnd_cnt = np.zeros((ny, nx), dtype=np.int32)
    surf_bot = [np.full((ny, nx), np.float32(np.inf), dtype=np.float32) for _ in range(2)]
    surf_bot_cnt = np.zeros((ny, nx), dtype=np.int32)
    surf_top = [np.full((ny, nx), np.float32(-np.inf), dtype=np.float32) for _ in range(3)]
    surf_cnt = np.zeros((ny, nx), dtype=np.int32)
    bldg_top = [np.full((ny, nx), np.float32(-np.inf), dtype=np.float32) for _ in range(2)]
    bldg_cnt = np.zeros((ny, nx), dtype=np.int32)
    veg_top = [np.full((ny, nx), np.float32(-np.inf), dtype=np.float32) for _ in range(2)]
    veg_cnt = np.zeros((ny, nx), dtype=np.int32)

    n_points_cropped = 0
    n_ground_pts = 0
    n_bldg_pts = 0
    n_veg_pts = 0
    file_names: list[str] = []

    for src in sources_list:
        is_disk_path = isinstance(src, (str, pathlib.Path))
        if is_disk_path:
            fname = str(src)
            open_ctx = laspy.open(fname)
        else:
            fname, raw_bytes = _extract_las_bytes(src)
            open_ctx = laspy.open(io.BytesIO(raw_bytes))
        file_names.append(fname)

        with open_ctx as las_reader:
            tr_crs = None
            try:
                las_crs = las_reader.header.parse_crs()
                if las_crs is not None:
                    from pyproj import CRS, Transformer

                    src_crs = CRS.from_user_input(las_crs)
                    dst_crs = CRS.from_user_input(str(target_epsg))
                    if src_crs != dst_crs:
                        tr_crs = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
            except Exception:
                tr_crs = None

            # Fast header bbox skip when no CRS reprojection is needed
            if tr_crs is None:
                try:
                    h_min = las_reader.header.mins
                    h_max = las_reader.header.maxs
                    if h_max[0] < x_min or h_min[0] > x_max or h_max[1] < y_min or h_min[1] > y_max:
                        continue
                except Exception:
                    pass

            for pts in las_reader.chunk_iterator(250_000):
                px = np.asarray(pts.x, dtype=np.float64)
                py = np.asarray(pts.y, dtype=np.float64)
                pz = np.asarray(pts.z, dtype=np.float32)

                if tr_crs is not None:
                    px, py = tr_crs.transform(px, py)
                    px = np.asarray(px, dtype=np.float64)
                    py = np.asarray(py, dtype=np.float64)

                in_box = (px >= x_min) & (px <= x_max) & (py >= y_min) & (py <= y_max) & np.isfinite(pz)
                if not np.any(in_box):
                    del px, py, pz, in_box, pts
                    continue

                px_b = px[in_box]
                py_b = py[in_box]
                pz_b = pz[in_box]
                if hasattr(pts, "classification"):
                    # Mask LAS 1.2 5-bit classification code (& 0x1F) so Key-point / Synthetic / Overlap flags never drop Class 2 or 6!
                    pcls_b = np.asarray(pts.classification, dtype=np.uint8)[in_box] & np.uint8(0x1F)
                elif hasattr(pts, "raw_classification"):
                    pcls_b = np.asarray(pts.raw_classification, dtype=np.uint8)[in_box] & np.uint8(0x1F)
                else:
                    pcls_b = np.zeros(int(pz_b.size), dtype=np.uint8)
                del px, py, pz, in_box, pts

                n_points_cropped += int(pz_b.size)
                # Row 0 = north (max_N), Col 0 = west (min_E) — strictly aligned with OSM rasterizer & Leaflet bounds
                col_i = np.clip(np.floor((px_b - x_min) / res_f).astype(np.int32), 0, nx - 1)
                row_i = np.clip(np.floor((y_max - py_b) / res_f).astype(np.int32), 0, ny - 1)
                cell_id = row_i.astype(np.int64) * int(nx) + col_i.astype(np.int64)
                del px_b, py_b, col_i, row_i

                # 1. Exclude ONLY ASPRS noise classes (7 = low point/noise, 18 = high noise)
                is_valid_surf = ~np.isin(pcls_b, ASPRS_NOISE_CLASSES)
                if np.any(is_valid_surf):
                    cid_s = cell_id[is_valid_surf]
                    z_s = pz_b[is_valid_surf]
                    _merge_chunk_top_k(cid_s, z_s, surf_top, surf_cnt)
                    _merge_chunk_bottom_k(cid_s, z_s, surf_bot, surf_bot_cnt)
                    del cid_s, z_s

                    is_ground = (pcls_b == ASPRS_GROUND) & is_valid_surf
                    if np.any(is_ground):
                        n_ground_pts += int(np.sum(is_ground))
                        _merge_chunk_bottom_k(cell_id[is_ground], pz_b[is_ground], gnd_bot, gnd_cnt)

                    is_bldg = (pcls_b == ASPRS_BUILDING) & is_valid_surf
                    if np.any(is_bldg):
                        n_bldg_pts += int(np.sum(is_bldg))
                        _merge_chunk_top_k(cell_id[is_bldg], pz_b[is_bldg], bldg_top, bldg_cnt)

                    is_veg = np.isin(pcls_b, ASPRS_VEG_CLASSES) & is_valid_surf
                    if np.any(is_veg):
                        n_veg_pts += int(np.sum(is_veg))
                        _merge_chunk_top_k(cell_id[is_veg], pz_b[is_veg], veg_top, veg_cnt)

                del pz_b, pcls_b, cell_id, is_valid_surf

        gc.collect()

    if n_points_cropped == 0:
        return {
            "ok": False,
            "error": (
                "Naložena LiDAR datoteka ne vsebuje točk znotraj ±350 m okoli izbrane GNSS točke "
                "(preverite list D96/TM)."
            ),
            "file_names": file_names,
            "point_count": 0,
        }

    # 2. DMR from ASPRS Class 2 (Ground) — 2nd-lowest ground point when >=3 pts (rejects low-point artifacts), else lowest
    has_ground_cls = n_ground_pts > 0
    if has_ground_cls:
        dmr_raw = np.where(
            (gnd_cnt >= 3) & np.isfinite(gnd_bot[1]),
            gnd_bot[1],
            np.where((gnd_cnt >= 1) & np.isfinite(gnd_bot[0]), gnd_bot[0], np.nan),
        ).astype(np.float32)
    else:
        dmr_raw = np.where(
            (surf_bot_cnt >= 3) & np.isfinite(surf_bot[1]),
            surf_bot[1],
            np.where((surf_bot_cnt >= 1) & np.isfinite(surf_bot[0]), surf_bot[0], np.nan),
        ).astype(np.float32)

    dmr_grid = dmr_raw.copy()
    nan_dmr = ~np.isfinite(dmr_grid)
    if np.any(nan_dmr) and np.any(~nan_dmr):
        try:
            from scipy.interpolate import griddata

            vr, vc = np.nonzero(~nan_dmr)
            vz = dmr_grid[vr, vc].astype(np.float64)
            # Cap triangulation input to ~25k evenly strided ground cells for <0.15 s latency on steep slopes
            if vr.size > 25000:
                stride = max(1, int(vr.size // 25000))
                vr_s, vc_s, vz_s = vr[::stride], vc[::stride], vz[::stride]
            else:
                vr_s, vc_s, vz_s = vr, vc, vz
            nr, nc = np.nonzero(nan_dmr)
            lin_vals = griddata((vr_s, vc_s), vz_s, (nr, nc), method="linear")
            ok_lin = np.isfinite(lin_vals)
            if np.any(ok_lin):
                dmr_grid[nr[ok_lin], nc[ok_lin]] = lin_vals[ok_lin].astype(np.float32)
        except Exception:
            pass
        if np.any(~np.isfinite(dmr_grid)):
            dmr_grid = _fill_nan_nearest(dmr_grid)

    # 3. DMP from ALL valid non-noise surface points — ~95th percentile equivalent (3rd max if >=15 pts, 2nd max if >=4, else max)
    dmp_raw = np.where(
        (surf_cnt >= 15) & np.isfinite(surf_top[2]),
        surf_top[2],
        np.where(
            (surf_cnt >= 4) & np.isfinite(surf_top[1]),
            surf_top[1],
            np.where((surf_cnt >= 1) & np.isfinite(surf_top[0]), surf_top[0], np.nan),
        ),
    ).astype(np.float32)
    raw_valid_mask = np.isfinite(dmp_raw)

    # Bridge isolated 1-cell micro-gaps inside LiDAR coverage without bleeding outside tile borders
    valid_cells_mask = raw_valid_mask.copy()
    try:
        from scipy.ndimage import binary_closing

        valid_cells_mask = binary_closing(raw_valid_mask, structure=np.ones((3, 3), dtype=bool))
    except Exception:
        pass

    dmp_filled = _fill_nan_nearest(dmp_raw) if np.any(valid_cells_mask & (~raw_valid_mask)) else dmp_raw
    dmp_grid = np.where(valid_cells_mask & np.isfinite(dmp_filled), dmp_filled, dmr_grid).astype(np.float32)

    # 4. nDSM = true above-ground obstacle height in meters (strictly inside valid_cells_mask)
    ndsm_grid = np.where(valid_cells_mask, np.clip(dmp_grid - dmr_grid, 0.0, 80.0), 0.0).astype(np.float32)
    # Suppress tiny micro-roughness < 1.2 m on open ground
    ndsm_grid = np.where(ndsm_grid >= 1.2, ndsm_grid, 0.0).astype(np.float32)

    # 5. Separate Class 6 Buildings & Classes 3–5 Vegetation grids (height above interpolated DMR)
    lidar_bldg_grid = np.zeros((ny, nx), dtype=np.float32)
    if n_bldg_pts > 0:
        bldg_z = np.where(
            (bldg_cnt >= 4) & np.isfinite(bldg_top[1]),
            bldg_top[1],
            np.where((bldg_cnt >= 1) & np.isfinite(bldg_top[0]), bldg_top[0], np.nan),
        ).astype(np.float32)
        b_ok = np.isfinite(bldg_z)
        lidar_bldg_grid[b_ok] = np.clip(bldg_z[b_ok] - dmr_grid[b_ok], 0.0, 80.0)
        lidar_bldg_grid = np.where(lidar_bldg_grid >= 1.8, lidar_bldg_grid, 0.0).astype(np.float32)

    lidar_veg_grid = np.zeros((ny, nx), dtype=np.float32)
    if n_veg_pts > 0:
        veg_z = np.where(
            (veg_cnt >= 4) & np.isfinite(veg_top[1]),
            veg_top[1],
            np.where((veg_cnt >= 1) & np.isfinite(veg_top[0]), veg_top[0], np.nan),
        ).astype(np.float32)
        v_ok = np.isfinite(veg_z)
        lidar_veg_grid[v_ok] = np.clip(veg_z[v_ok] - dmr_grid[v_ok], 0.0, 60.0)
        lidar_veg_grid = np.where(lidar_veg_grid >= 1.5, lidar_veg_grid, 0.0).astype(np.float32)

    coverage_pct = round(100.0 * float(np.mean(valid_cells_mask)), 1)

    ix0 = int(np.argmin(np.abs(x_2m - sta_e_f)))
    iy0 = int(np.argmin(np.abs(y_2m - sta_n_f)))
    station_dmr_m = round(float(dmr_grid[iy0, ix0]), 2)

    return {
        "ok": True,
        "source_type": "las_pointcloud",
        "file_names": file_names,
        "point_count": n_points_cropped,
        "ground_points": n_ground_pts,
        "building_points": n_bldg_pts,
        "veg_points": n_veg_pts,
        "coverage_pct": coverage_pct,
        "res_m": float(res_f),
        "target_epsg": str(target_epsg),
        "x_coords": x_2m,
        "y_coords": y_2m,
        "dmr_grid": dmr_grid,
        "dmp_grid": dmp_grid,
        "ndsm_grid": ndsm_grid,
        "lidar_building_grid": lidar_bldg_grid,
        "lidar_veg_grid": lidar_veg_grid,
        "valid_mask": valid_cells_mask,
        "station_dmr_m": station_dmr_m,
        "error": None,
    }


def process_lidar_geotiff(
    tif_sources: Sequence[Any] | Any,
    station_e: float,
    station_n: float,
    *,
    target_epsg: str = CRS_D96TM,
    radius_m: float = 350.0,
    res_m: float = 2.0,
) -> dict[str, Any]:
    """Read a pre-computed GeoTIFF ``nDSM`` / ``DMP`` raster and warp/clip onto the ``2 m`` local grid."""
    import rasterio
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin
    from rasterio.warp import Resampling, reproject

    sources_list = [tif_sources] if not isinstance(tif_sources, (list, tuple)) or (
        isinstance(tif_sources, tuple) and len(tif_sources) == 2 and isinstance(tif_sources[1], (bytes, bytearray))
    ) else list(tif_sources)

    r_f = max(50.0, float(radius_m))
    res_f = max(0.5, float(res_m))
    sta_e_f = float(station_e)
    sta_n_f = float(station_n)

    x_2m = np.arange(sta_e_f - r_f, sta_e_f + r_f + 1e-6, res_f, dtype=np.float64)
    y_2m = np.arange(sta_n_f + r_f, sta_n_f - r_f - 1e-6, -res_f, dtype=np.float64)
    ny, nx = int(y_2m.size), int(x_2m.size)
    dst_transform = from_origin(float(x_2m[0]) - 0.5 * res_f, float(y_2m[0]) + 0.5 * res_f, res_f, res_f)

    merged = np.full((ny, nx), np.nan, dtype=np.float32)
    file_names: list[str] = []

    for src in sources_list:
        fname, raw_bytes = _extract_las_bytes(src)
        file_names.append(fname)
        with MemoryFile(raw_bytes) as mem:
            with mem.open() as ds:
                src_crs = ds.crs if ds.crs is not None else str(target_epsg)
                dst_arr = np.full((ny, nx), np.nan, dtype=np.float32)
                reproject(
                    source=rasterio.band(ds, 1),
                    destination=dst_arr,
                    src_transform=ds.transform,
                    src_crs=src_crs,
                    dst_transform=dst_transform,
                    dst_crs=str(target_epsg),
                    src_nodata=ds.nodata,
                    dst_nodata=np.nan,
                    resampling=Resampling.max,
                )
                valid_d = np.isfinite(dst_arr)
                if np.any(valid_d):
                    merged[valid_d] = np.where(
                        np.isfinite(merged[valid_d]),
                        np.maximum(merged[valid_d], dst_arr[valid_d]),
                        dst_arr[valid_d],
                    )

    valid_mask = np.isfinite(merged)
    if not np.any(valid_mask):
        return {
            "ok": False,
            "error": "Naloženi GeoTIFF ne pokriva območja ±350 m okoli izbrane GNSS točke.",
            "file_names": file_names,
            "point_count": 0,
        }

    # Distinguish nDSM (heights 0..80 m) vs absolute elevation DMP (e.g. 200..2500 m)
    fin_vals = merged[valid_mask]
    p10 = float(np.percentile(fin_vals, 10.0))
    if p10 > 65.0:
        # Looks like absolute elevation DMP — approximate local baseline using 10th percentile
        dmr_grid = np.full((ny, nx), np.float32(p10), dtype=np.float32)
        dmp_grid = np.where(valid_mask, merged, dmr_grid).astype(np.float32)
        ndsm_grid = np.clip(dmp_grid - dmr_grid, 0.0, 80.0).astype(np.float32)
    else:
        dmr_grid = np.zeros((ny, nx), dtype=np.float32)
        ndsm_grid = np.where(valid_mask, np.clip(merged, 0.0, 80.0), 0.0).astype(np.float32)
        dmp_grid = ndsm_grid.copy()

    ndsm_grid = np.where(ndsm_grid >= 1.2, ndsm_grid, 0.0).astype(np.float32)
    return {
        "ok": True,
        "source_type": "geotiff_ndsm",
        "file_names": file_names,
        "point_count": int(np.sum(valid_mask)),
        "ground_points": 0,
        "building_points": 0,
        "veg_points": 0,
        "coverage_pct": round(100.0 * float(np.mean(valid_mask)), 1),
        "res_m": float(res_f),
        "target_epsg": str(target_epsg),
        "x_coords": x_2m,
        "y_coords": y_2m,
        "dmr_grid": dmr_grid,
        "dmp_grid": dmp_grid,
        "ndsm_grid": ndsm_grid,
        "lidar_building_grid": np.zeros((ny, nx), dtype=np.float32),
        "lidar_veg_grid": ndsm_grid.copy(),
        "valid_mask": valid_mask,
        "station_dmr_m": round(float(dmr_grid[ny // 2, nx // 2]), 2) if p10 > 65.0 else None,
        "error": None,
    }


def process_lidar_files(
    uploaded_files: Sequence[Any],
    station_e: float,
    station_n: float,
    *,
    target_epsg: str = CRS_D96TM,
    radius_m: float = 350.0,
    res_m: float = 2.0,
) -> dict[str, Any]:
    """Unified dispatcher for uploaded ``.las``, ``.laz``, and ``.tif``/``.tiff`` LiDAR files."""
    if not uploaded_files:
        return {"ok": False, "error": "Ni naloženih LiDAR datotek.", "file_names": []}

    las_list: list[tuple[str, bytes]] = []
    tif_list: list[tuple[str, bytes]] = []
    for item in uploaded_files:
        fname, raw = _extract_las_bytes(item)
        low = fname.lower()
        if low.endswith((".las", ".laz")):
            las_list.append((fname, raw))
        elif low.endswith((".tif", ".tiff")):
            tif_list.append((fname, raw))

    if las_list:
        return process_lidar_pointcloud(
            las_list,
            station_e,
            station_n,
            target_epsg=target_epsg,
            radius_m=radius_m,
            res_m=res_m,
        )
    if tif_list:
        return process_lidar_geotiff(
            tif_list,
            station_e,
            station_n,
            target_epsg=target_epsg,
            radius_m=radius_m,
            res_m=res_m,
        )
    return {
        "ok": False,
        "error": "Podprti formati so .las, .laz in .tif/.tiff.",
        "file_names": [],
    }


def build_change_overlay_png(
    new_building_mask: np.ndarray | None,
    cleared_canopy_mask: np.ndarray | None,
    demolished_building_mask: np.ndarray | None = None,
    *,
    y_coords: np.ndarray | None = None,
) -> str | None:
    """Render transparent RGBA PNG data URI highlighting dynamic changes:
    - New buildings: bright orange/red (``#F97316``)
    - Cleared trees: bright cyan/yellow (``#FACC15``)
    - Demolished structures: violet (``#C084FC``)
    """
    ref = (
        new_building_mask
        if new_building_mask is not None
        else (cleared_canopy_mask if cleared_canopy_mask is not None else demolished_building_mask)
    )
    if ref is None:
        return None
    shape = np.asarray(ref).shape
    if len(shape) != 2 or shape[0] == 0 or shape[1] == 0:
        return None

    nb = np.asarray(new_building_mask, dtype=bool) if new_building_mask is not None else np.zeros(shape, dtype=bool)
    cc = np.asarray(cleared_canopy_mask, dtype=bool) if cleared_canopy_mask is not None else np.zeros(shape, dtype=bool)
    db = (
        np.asarray(demolished_building_mask, dtype=bool)
        if demolished_building_mask is not None
        else np.zeros(shape, dtype=bool)
    )
    if not (np.any(nb) or np.any(cc) or np.any(db)):
        return None

    rgba = np.zeros((shape[0], shape[1], 4), dtype=np.uint8)
    # Cleared trees: bright yellow/cyan highlight
    rgba[cc] = (250, 204, 21, 195)
    # Demolished buildings: violet highlight
    rgba[db] = (192, 132, 252, 195)
    # New buildings on top: bright orange-red
    rgba[nb] = (249, 115, 22, 220)

    if y_coords is not None and len(y_coords) > 1 and float(y_coords[0]) < float(y_coords[-1]):
        rgba = rgba[::-1, :, :]

    from PIL import Image

    im = Image.fromarray(rgba, mode="RGBA")
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def build_lidar_relief_ndsm_overlay_png(
    dmr_grid: np.ndarray | None,
    ndsm_grid: np.ndarray | None,
    valid_mask: np.ndarray | None = None,
    *,
    res_m: float = 2.0,
    y_coords: np.ndarray | None = None,
) -> str | None:
    """Build a crisp grayscale hillshade + nDSM height-tinted RGBA PNG data URI for Leaflet ImageOverlay."""
    ref = ndsm_grid if ndsm_grid is not None else dmr_grid
    if ref is None:
        return None
    ref_arr = np.asarray(ref, dtype=np.float32)
    if ref_arr.ndim != 2 or ref_arr.shape[0] < 2 or ref_arr.shape[1] < 2:
        return None

    h, w = ref_arr.shape
    ndsm = (
        np.where(np.isfinite(ndsm_grid), np.asarray(ndsm_grid, dtype=np.float32), 0.0)
        if ndsm_grid is not None
        else np.zeros((h, w), dtype=np.float32)
    )
    if dmr_grid is not None and np.asarray(dmr_grid).shape == (h, w):
        dmr = np.asarray(dmr_grid, dtype=np.float32)
        med_dmr = float(np.nanmedian(dmr)) if np.any(np.isfinite(dmr)) else 0.0
        dmr = np.where(np.isfinite(dmr), dmr, med_dmr)
        surf = dmr + np.clip(ndsm, 0.0, 80.0)
    else:
        surf = np.clip(ndsm, 0.0, 80.0)

    if valid_mask is not None and np.asarray(valid_mask).shape == (h, w):
        v_mask = np.asarray(valid_mask, dtype=bool)
    else:
        v_mask = np.isfinite(ref_arr)

    if not np.any(v_mask):
        return None

    # Compute crisp NW hillshade (azimuth 315°, altitude 45°) on DMP = DMR + nDSM
    step_m = max(0.5, float(res_m))
    dy, dx = np.gradient(surf, step_m, step_m)
    slope = np.arctan(np.hypot(dx, dy) * 1.4)
    aspect = np.arctan2(-dx, dy)
    az_rad = math.radians(315.0)
    alt_rad = math.radians(45.0)
    hs = (
        np.sin(alt_rad) * np.cos(slope)
        + np.cos(alt_rad) * np.sin(slope) * np.cos(az_rad - aspect)
    )
    hs_u8 = np.clip(hs * 255.0, 28.0, 245.0).astype(np.float32)

    # Subtle height tinting for above-ground objects (nDSM >= 2 m): buildings & canopy stand out over gray relief
    r = hs_u8.copy()
    g = hs_u8.copy()
    b = hs_u8.copy()

    elev_norm = np.clip((ndsm - 2.0) / 20.0, 0.0, 1.0)
    obj_m = (ndsm >= 2.0) & v_mask
    if np.any(obj_m):
        # Blend cool-cyan (low 2-6m) -> amber/coral (tall 10-25m+) with hillshade preserved
        r[obj_m] = np.clip(0.55 * hs_u8[obj_m] + 0.45 * (55.0 + 200.0 * elev_norm[obj_m]), 0.0, 255.0)
        g[obj_m] = np.clip(0.55 * hs_u8[obj_m] + 0.45 * (195.0 - 95.0 * elev_norm[obj_m]), 0.0, 255.0)
        b[obj_m] = np.clip(0.55 * hs_u8[obj_m] + 0.45 * (225.0 - 175.0 * elev_norm[obj_m]), 0.0, 255.0)

    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 0] = r.astype(np.uint8)
    rgba[..., 1] = g.astype(np.uint8)
    rgba[..., 2] = b.astype(np.uint8)
    rgba[..., 3] = np.where(v_mask, 225, 0).astype(np.uint8)

    if y_coords is not None and len(y_coords) > 1 and float(y_coords[0]) < float(y_coords[-1]):
        rgba = rgba[::-1, :, :]

    from PIL import Image

    im = Image.fromarray(rgba, mode="RGBA")
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"

