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
_ARSO_BLOCK_MAP_CACHE: dict[str, str] | None = None
_RESOLVED_TILE_BLOCK_CACHE: dict[str, str] = {}
_RESOLVED_CACHE_LOCK = threading.Lock()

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
    """Compute official Slovenian D96/TM (EPSG:3794) 1x1 km GURS LiDAR sheet code & ARSO block for ``(lat, lon)``."""
    lat_f = float(lat_deg)
    lon_f = float(lon_deg)
    in_slo = is_inside_slovenia(lat_f, lon_f)
    e_m, n_m = transform_coords(lon_f, lat_f, EPSG_WGS84, EPSG_D96TM)
    e_km = int(math.floor(e_m / 1000.0))
    n_km = int(math.floor(n_m / 1000.0))
    tile_code = f"TM_{e_km}_{n_km}"

    r_f = max(50.0, float(radius_m))
    e_km_min = int(math.floor((e_m - r_f) / 1000.0))
    e_km_max = int(math.floor((e_m + r_f) / 1000.0))
    n_km_min = int(math.floor((n_m - r_f) / 1000.0))
    n_km_max = int(math.floor((n_m + r_f) / 1000.0))

    # Order intersecting tiles with primary tile first (max 4 tiles for ±350 m)
    tile_coords: list[tuple[int, int]] = [(e_km, n_km)]
    for ek in range(e_km_min, e_km_max + 1):
        for nk in range(n_km_min, n_km_max + 1):
            if (ek, nk) != (e_km, n_km):
                tile_coords.append((ek, nk))
    tile_coords = tile_coords[:4]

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
    timeout_s: float = 5.0,
    *,
    exclude_blocks: set[str] | None = None,
) -> tuple[str, str] | None:
    """Polite sequential HTTP HEAD probe over nearest candidate ARSO blocks (never spams 28 requests)."""
    ek, nk = int(e_km), int(n_km)
    tile_code = f"TM_{ek}_{nk}"
    candidates = _candidate_blocks_for_tile(ek, nk, max_candidates=4, exclude_blocks=exclude_blocks)
    t_conn = min(4.0, max(2.0, float(timeout_s) * 0.5))
    t_read = max(3.5, float(timeout_s))

    for blok in candidates:
        url = f"{ARSO_GKOT_BASE_URL}/{blok}/D96TM/{tile_code}.laz"
        try:
            r = requests.head(
                url,
                headers=_ARSO_BROWSER_HEADERS,
                timeout=(t_conn, t_read),
                allow_redirects=True,
            )
            if r.status_code == 200 and "text/html" not in str(r.headers.get("Content-Type") or "").lower():
                with _RESOLVED_CACHE_LOCK:
                    _RESOLVED_TILE_BLOCK_CACHE[f"{ek}_{nk}"] = blok
                return blok, url
            # Stop immediately if ARSO is returning 503/403 (rate-limit / firewall)
            if r.status_code in (403, 429, 503):
                return None
        except Exception:
            return None
    return None


try:
    import streamlit as _st_lidar  # type: ignore
except Exception:
    _st_lidar = None  # type: ignore

if _st_lidar is not None and hasattr(_st_lidar, "cache_data"):

    @_st_lidar.cache_data(ttl=86400 * 7, show_spinner=False)
    def _probe_arso_tile_head_cached(e_km: int, n_km: int) -> tuple[str, str] | None:
        return _probe_arso_tile_head_uncached(int(e_km), int(n_km), timeout_s=5.0)

else:

    def _probe_arso_tile_head_cached(e_km: int, n_km: int) -> tuple[str, str] | None:
        return _probe_arso_tile_head_uncached(int(e_km), int(n_km), timeout_s=5.0)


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
    t_read: float = 35.0,
    max_file_bytes: int = 65 * 1024 * 1024,
) -> tuple[str, str, str | None, int | None, str, str]:
    """Download a single ARSO ``.laz`` tile with 1 retry on transient error & adjacent-block probe on HTTP 404."""
    t_code = str(rt["tile_code"])
    t_blok = str(rt.get("blok") or "")
    ek = int(rt.get("e_km") or int(t_code.split("_")[1]))
    nk = int(rt.get("n_km") or int(t_code.split("_")[2]))
    dest = pathlib.Path(tmp_dir) / f"{t_code}.laz"

    # Build ordered block list: tile's own resolved block first, then up to 2 adjacent blocks on 404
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

    for blk_idx, blk in enumerate(cand_blocks):
        t_url = f"{ARSO_GKOT_BASE_URL}/{blk}/D96TM/{t_code}.laz"
        max_attempts = 2 if blk_idx == 0 else 1
        conn_lim = t_conn if blk_idx == 0 else min(4.0, t_conn)
        read_lim = t_read if blk_idx == 0 else min(15.0, t_read)

        for attempt in range(max_attempts):
            try:
                with requests.get(t_url, headers=headers, timeout=(conn_lim, read_lim), stream=True) as r:
                    st_code = int(r.status_code)
                    if r.status_code == 404:
                        err_sl = f"list {t_code} ne obstaja v bloku {blk} (HTTP 404)"
                        err_en = f"tile {t_code} not found in block {blk} (HTTP 404)"
                        break  # Try next adjacent candidate block cleanly!
                    if r.status_code != 200:
                        err_sl = f"gis.arso.gov.si (HTTP {st_code})"
                        err_en = f"gis.arso.gov.si (HTTP {st_code})"
                        if attempt == 0 and st_code in (429, 500, 502, 503, 504):
                            time.sleep(0.75 + 0.15 * (ek % 3))
                            continue
                        return t_code, blk, None, st_code, err_sl, err_en

                    ctype = str(r.headers.get("Content-Type") or "").lower()
                    if "text/html" in ctype:
                        err_sl = f"gis.arso.gov.si (HTML namesto .laz, HTTP {st_code})"
                        err_en = f"gis.arso.gov.si (HTML instead of .laz, HTTP {st_code})"
                        break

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
                                    err_sl = f"datoteka {t_code}.laz ni veljavna LAS/LAZ datoteka"
                                    err_en = f"file {t_code}.laz is not a valid LAS/LAZ file"
                                    break
                                valid_lasf = True
                            total += len(chunk)
                            if total > max_file_bytes:
                                valid_lasf = False
                                err_sl = f"list {t_code}.laz presega varnostno omejitev 65 MB"
                                err_en = f"tile {t_code}.laz exceeds 65 MB safety cap"
                                break
                            fp.write(chunk)
                    if valid_lasf and dest.exists() and dest.stat().st_size > 256:
                        with _RESOLVED_CACHE_LOCK:
                            _RESOLVED_TILE_BLOCK_CACHE[f"{ek}_{nk}"] = blk
                        return t_code, blk, str(dest), st_code, "", ""
            except requests.exceptions.Timeout:
                err_sl = f"gis.arso.gov.si (timeout za {t_code})"
                err_en = f"gis.arso.gov.si (timeout for {t_code})"
                if attempt == 0:
                    time.sleep(0.75)
                    continue
            except requests.exceptions.RequestException as dl_exc:
                err_sl = f"gis.arso.gov.si ({type(dl_exc).__name__})"
                err_en = f"gis.arso.gov.si ({type(dl_exc).__name__})"
                if attempt == 0:
                    time.sleep(0.75)
                    continue
            except Exception as dl_exc:
                err_sl = f"gis.arso.gov.si ({dl_exc})"
                err_en = f"gis.arso.gov.si ({dl_exc})"
                logger.debug("ARSO LiDAR download failed for %s (%s): %s", t_code, t_url, dl_exc)
                break

    return t_code, t_blok, None, st_code, err_sl, err_en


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


def _fetch_arso_lidar_tiles_uncached(
    lat_deg: float,
    lon_deg: float,
    *,
    radius_m: float = 350.0,
    res_m: float = 2.0,
    timeout_s: float = 45.0,
    tile_progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """3-tier nationwide Slovenian LiDAR/DSM fetcher:
    1. ``evode.gov.si`` (Cycle 2 newer LiDAR first, then Cycle 1 ``.laz``; supplements missing corner tiles from ARSO)
    2. GURS Public WCS (``700x700 m`` ``DMP`` GeoTIFF cutout - ``DMR``/DEM -> ``2 m`` ``nDSM``)
    3. ``gis.arso.gov.si`` (Cycle 1 ``.laz`` tiles via parallel per-tile block lookup & 404 neighbor-block fallback)
    """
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
            # Keep tile entry with candidate blocks so _download_arso_single_tile can still attempt fallback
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

    # Tier 1: evode.gov.si (Cycle 2 newer LiDAR first, then Cycle 1 .laz, supplementing missing corners from ARSO)
    if laz_ok:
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
            tier_notes.append(ev_note)
    else:
        tier_notes.append(f"evode.gov.si ({laz_err_sl})")

    # Tier 2: GURS Public WCS DMP 700x700 m GeoTIFF cutout -> 2 m nDSM (works even without lazrs!)
    wcs_res, wcs_note = _try_fetch_gurs_wcs_ndsm(
        lat_deg, lon_deg, t_info, radius_m=float(radius_m), res_m=float(res_m)
    )
    if wcs_res is not None and wcs_res.get("ok"):
        return wcs_res
    if wcs_note:
        tier_notes.append(wcs_note)

    # Tier 3: gis.arso.gov.si .laz tiles (parallel 4-worker per-tile blok lookup + 404 neighbor probe + 1 retry)
    if not laz_ok:
        return {
            "ok": False,
            "arso_unavailable": True,
            "lidar_status": "failed",
            "lidar_diagnostic": laz_err_sl,
            "lidar_diagnostic_en": laz_err_en,
            "tile_code": primary_code,
            "blok": primary_blok or None,
            "status_note_sl": laz_err_sl,
            "status_note_en": laz_err_en,
        }

    if not resolved_tiles:
        diag_sl = f"List {primary_code} ni najden v indeksu ARSO LiDAR ({'; '.join(tier_notes)}) — uporabljen globalni model ovir."
        diag_en = f"Tile {primary_code} not found in ARSO LiDAR index ({'; '.join(tier_notes)}) — using global obstacle model."
        return {
            "ok": False,
            "arso_unavailable": True,
            "lidar_status": "failed",
            "lidar_diagnostic": diag_sl,
            "lidar_diagnostic_en": diag_en,
            "tile_code": primary_code,
            "blok": primary_blok or None,
            "status_note_sl": diag_sl,
            "status_note_en": diag_en,
        }

    headers = dict(_ARSO_BROWSER_HEADERS)
    t_conn = 8.0
    t_read = max(20.0, float(timeout_s))
    max_file_bytes = 65 * 1024 * 1024  # 65 MB safety cap per tile

    downloaded_codes: list[str] = []
    downloaded_bloks: list[str] = []
    last_http_status: int | None = None
    last_err_reason_sl: str = ""
    last_err_reason_en: str = ""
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
                        tile_progress_cb(done_cnt, total_req, str(rt["tile_code"]))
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

        if not tmp_paths:
            arso_note = last_err_reason_sl or (f"gis.arso.gov.si (HTTP {last_http_status})" if last_http_status else "gis.arso.gov.si (nedosegljiv)")
            all_tiers = "; ".join(tier_notes + [arso_note])
            diag_sl = (
                f"Samodejni prenos LiDAR/DMP za list {primary_code} trenutno ni uspel ({all_tiers}) — "
                f"uporabljen rezervni model OSM + Meta/WRI + WorldCover + DEM. "
                f"Nov 2023–2025 nDMP (.tif) ali GKOT (.laz) lahko prenesete na {CLSS_PORTAL_URL} in naložite ročno spodaj."
            )
            diag_en = (
                f"Automatic LiDAR/DSM fetch for tile {primary_code} failed ({all_tiers}) — "
                f"falling back to OSM + Meta/WRI + WorldCover + DEM. "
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

        # Process downloaded .laz files while inside TemporaryDirectory (ARSO .laz is always EPSG:3794 D96/TM!)
        lidar_res = process_lidar_pointcloud(
            tmp_paths,
            sta_e,
            sta_n,
            target_epsg=CRS_D96TM,
            radius_m=float(radius_m),
            res_m=float(res_m),
        )
        # TemporaryDirectory automatically deletes all temporary .laz files upon exiting `with`!

    if not lidar_res.get("ok"):
        err_msg = str(lidar_res.get("error") or f"Obdelava ARSO LiDAR lista {primary_code} ni uspela.")
        return {
            "ok": False,
            "arso_unavailable": True,
            "lidar_status": "failed",
            "lidar_diagnostic": err_msg,
            "lidar_diagnostic_en": err_msg,
            "tile_code": primary_code,
            "blok": primary_blok or None,
            "status_note_sl": err_msg,
            "status_note_en": err_msg,
        }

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
    - Fetches all required corner/edge tiles (up to 4) concurrently into ``TemporaryDirectory()``, builds ``2 m`` DMR/DMP/nDSM, and deletes ``.laz`` immediately.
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
    if progress_cb is not None:
        blok_txt = f" (blok {t_info['blok']})" if t_info.get("blok") else ""
        n_req = len(req_tiles)
        if n_req > 1:
            progress_cb(
                f"GURS/ARSO LiDAR listi 0/{n_req} ({', '.join(req_tiles)}){blok_txt} — vzporedni prenos..."
            )
        else:
            progress_cb(
                f"GURS/ARSO LiDAR list 0/1 ({t_info['tile_code']}{blok_txt}) — prenos..."
            )

    lat_r = round(float(lat_deg), 4)
    lon_r = round(float(lon_deg), 4)
    r_i = int(round(max(50.0, float(radius_m))))
    res_i = int(round(max(1.0, float(res_m))))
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


def process_lidar_pointcloud(
    las_sources: Sequence[Any] | Any,
    station_e: float,
    station_n: float,
    *,
    target_epsg: str = CRS_D96TM,
    radius_m: float = 350.0,
    res_m: float = 2.0,
) -> dict[str, Any]:
    """Read one or more GURS ``.las``/``.laz`` point clouds, clip to ``±radius_m``, and rasterize ``2 m`` DMR/DMP/nDSM.

    Uses standard ASPRS classification codes:
    - Class ``2`` = Ground (``DMR`` — 10th percentile + nearest-neighbor interpolation under buildings)
    - Classes ``3, 4, 5`` = Low/Medium/High Vegetation (``lidar_veg_grid``)
    - Class ``6`` = Buildings (``lidar_building_grid``)
    - Excludes noise classes ``7`` and ``18`` from surface ``DMP`` (95th percentile).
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

    xs_all: list[np.ndarray] = []
    ys_all: list[np.ndarray] = []
    zs_all: list[np.ndarray] = []
    cls_all: list[np.ndarray] = []
    file_names: list[str] = []

    for src in sources_list:
        fname, raw_bytes = _extract_las_bytes(src)
        file_names.append(fname)
        las = laspy.read(io.BytesIO(raw_bytes))

        px = np.asarray(las.x, dtype=np.float64)
        py = np.asarray(las.y, dtype=np.float64)
        pz = np.asarray(las.z, dtype=np.float32)

        # Optional CRS conversion if LAS header explicitly declares a different CRS than target_epsg
        try:
            las_crs = las.header.parse_crs()
            if las_crs is not None:
                from pyproj import CRS, Transformer

                src_crs = CRS.from_user_input(las_crs)
                dst_crs = CRS.from_user_input(str(target_epsg))
                if src_crs != dst_crs:
                    tr = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
                    px, py = tr.transform(px, py)
                    px = np.asarray(px, dtype=np.float64)
                    py = np.asarray(py, dtype=np.float64)
        except Exception:
            pass

        in_box = (px >= x_min) & (px <= x_max) & (py >= y_min) & (py <= y_max) & np.isfinite(pz)
        if not np.any(in_box):
            continue

        xs_all.append(px[in_box])
        ys_all.append(py[in_box])
        zs_all.append(pz[in_box])
        if hasattr(las, "classification"):
            # Mask LAS 1.2 5-bit classification code (& 0x1F) so Key-point / Synthetic / Overlap flags never drop Class 2 or 6!
            raw_cls = np.asarray(las.classification, dtype=np.uint8)[in_box] & np.uint8(0x1F)
            cls_all.append(raw_cls)
        elif hasattr(las, "raw_classification"):
            raw_cls = np.asarray(las.raw_classification, dtype=np.uint8)[in_box] & np.uint8(0x1F)
            cls_all.append(raw_cls)
        else:
            cls_all.append(np.zeros(int(np.sum(in_box)), dtype=np.uint8))
        del px, py, pz, in_box, las

    if not xs_all:
        return {
            "ok": False,
            "error": (
                "Naložena LiDAR datoteka ne vsebuje točk znotraj ±350 m okoli izbrane GNSS točke "
                "(preverite list D96/TM)."
            ),
            "file_names": file_names,
            "point_count": 0,
        }

    px_c = np.concatenate(xs_all)
    py_c = np.concatenate(ys_all)
    pz_c = np.concatenate(zs_all)
    pcls_c = np.concatenate(cls_all)
    del xs_all, ys_all, zs_all, cls_all

    # Row 0 = north (max_N), Col 0 = west (min_E) — strictly aligned with OSM rasterizer & Leaflet bounds
    n_points_cropped = int(px_c.size)
    col_i = np.clip(np.floor((px_c - x_min) / res_f).astype(np.int32), 0, nx - 1)
    row_i = np.clip(np.floor((y_max - py_c) / res_f).astype(np.int32), 0, ny - 1)
    del px_c, py_c
    gc.collect()

    # 1. Exclude ONLY ASPRS noise classes (7 = low point/noise, 18 = high noise); keep Class 1, 2, 3, 4, 5, 6, bridges, etc.
    is_noise = np.isin(pcls_c, ASPRS_NOISE_CLASSES)
    is_valid_surf = ~is_noise

    # 2. DMR from ASPRS Class 2 (Ground) — 10th percentile + linear interpolation across building footprints + nearest border fill
    is_ground = (pcls_c == ASPRS_GROUND) & is_valid_surf
    has_ground_cls = bool(np.any(is_ground))
    if has_ground_cls:
        dmr_raw = _cell_quantile_2d(col_i[is_ground], row_i[is_ground], pz_c[is_ground], ny, nx, q=0.10)
    else:
        dmr_raw = _cell_quantile_2d(col_i[is_valid_surf], row_i[is_valid_surf], pz_c[is_valid_surf], ny, nx, q=0.05)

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

    # 3. DMP from ALL valid non-noise surface points (Ground + Unclassified + Veg + Buildings + Structures) — 95th percentile
    dmp_raw = _cell_quantile_2d(col_i[is_valid_surf], row_i[is_valid_surf], pz_c[is_valid_surf], ny, nx, q=0.95)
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
    is_bldg = (pcls_c == ASPRS_BUILDING) & is_valid_surf
    lidar_bldg_grid = np.zeros((ny, nx), dtype=np.float32)
    if np.any(is_bldg):
        bldg_z = _cell_quantile_2d(col_i[is_bldg], row_i[is_bldg], pz_c[is_bldg], ny, nx, q=0.90)
        b_ok = np.isfinite(bldg_z)
        lidar_bldg_grid[b_ok] = np.clip(bldg_z[b_ok] - dmr_grid[b_ok], 0.0, 80.0)
        lidar_bldg_grid = np.where(lidar_bldg_grid >= 1.8, lidar_bldg_grid, 0.0).astype(np.float32)

    is_veg = np.isin(pcls_c, ASPRS_VEG_CLASSES) & is_valid_surf
    lidar_veg_grid = np.zeros((ny, nx), dtype=np.float32)
    if np.any(is_veg):
        veg_z = _cell_quantile_2d(col_i[is_veg], row_i[is_veg], pz_c[is_veg], ny, nx, q=0.90)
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
        "ground_points": int(np.sum(is_ground)),
        "building_points": int(np.sum(is_bldg)),
        "veg_points": int(np.sum(is_veg)),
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

