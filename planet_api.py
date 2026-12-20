"""Lightweight optional Planet Labs (PlanetScope 3 m / PSScene & Basemaps) client for GeoSat Plan.

Design principles:
- 100% optional & non-breaking: if PLANET_API_KEY is missing, invalid, expired, rate-limited,
  or unreachable, every function returns cleanly without raising unhandled exceptions so
  existing free sensors (Sentinel-2, Landsat, Sentinel-1, MODIS, GURS DOF, Esri) keep working.
- 1 GB RAM safe (Streamlit Community Cloud): uses Planet Data API v1 metadata search,
  zero-RAM XYZ Tile Service (`tiles.planet.com`) for Leaflet overlays, and windowed HTTP
  range-reads via `rasterio` clipped to the AOI and capped at `<= max_dim x max_dim` px.
- Never hardcodes or logs API keys.
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from typing import Any

import numpy as np
import requests

logger = logging.getLogger(__name__)

PLANET_DATA_API_BASE = "https://api.planet.com/data/v1"
PLANET_TILE_BASE = "https://tiles.planet.com/data/v1"
PLANET_BASEMAPS_API_BASE = "https://api.planet.com/basemaps/v1"
PLANET_DEFAULT_TIMEOUT = 6
PLANET_MAX_DIM_DEFAULT = 768
PLANET_ASSET_PRIORITY = ("ortho_analytic_4b_sr", "ortho_analytic_4b", "ortho_visual")

_PLANET_UA = "GeoSatPlan/1.0 (geodetic remote sensing platform)"


def _try_cache_data(ttl: int = 300, max_entries: int = 4):
    """Attach @st.cache_data when Streamlit is available; otherwise return a no-op decorator."""
    try:
        import streamlit as st

        return st.cache_data(show_spinner=False, ttl=ttl, max_entries=max_entries)
    except Exception:

        def _noop(fn):
            return fn

        return _noop


def _resolve_key_and_source(override_key: str | None = None) -> tuple[str | None, str]:
    """Resolve PLANET_API_KEY in priority order: explicit arg -> session -> st.secrets -> env."""
    if isinstance(override_key, str) and override_key.strip():
        return override_key.strip(), "override"

    try:
        import streamlit as st

        sess_val = st.session_state.get("planet_api_key_override")
        if isinstance(sess_val, str) and sess_val.strip():
            return sess_val.strip(), "session"
    except Exception:
        pass

    try:
        import streamlit as st

        sec_val = st.secrets.get("PLANET_API_KEY")
        if isinstance(sec_val, str) and sec_val.strip():
            return sec_val.strip(), "secrets"
    except Exception:
        pass

    env_val = os.environ.get("PLANET_API_KEY", "").strip()
    if env_val:
        return env_val, "env"

    return None, "none"


def get_planet_api_key(override_key: str | None = None) -> str | None:
    """Return active Planet API key or ``None`` if not configured."""
    key, _ = _resolve_key_and_source(override_key)
    return key


def get_planet_key_source() -> str:
    """Return source of the active key (``'session'``, ``'secrets'``, ``'env'``, or ``'none'``)."""
    _, src = _resolve_key_and_source()
    return src


def _headers() -> dict[str, str]:
    return {"User-Agent": _PLANET_UA, "Accept": "application/json"}


@_try_cache_data(ttl=300, max_entries=4)
def _check_planet_connection_cached(api_key: str) -> dict[str, Any]:
    """Cached lightweight check against Planet Data API v1 PSScene item-type endpoint."""
    try:
        resp = requests.get(
            f"{PLANET_DATA_API_BASE}/item-types/PSScene",
            auth=(api_key, ""),
            headers=_headers(),
            timeout=PLANET_DEFAULT_TIMEOUT,
        )
        sc = int(resp.status_code)
        if sc == 200:
            return {
                "ok": True,
                "is_available": True,
                "status_code": sc,
                "message": "Planet API connection active (PSScene 3 m available).",
            }
        if sc in (401, 403):
            return {
                "ok": False,
                "is_available": False,
                "status_code": sc,
                "message": f"Planet API key rejected or lacks PSScene access (HTTP {sc}).",
            }
        if sc == 429:
            return {
                "ok": False,
                "is_available": False,
                "status_code": sc,
                "message": "Planet API rate limit exceeded (HTTP 429).",
            }
        return {
            "ok": False,
            "is_available": False,
            "status_code": sc,
            "message": f"Planet API returned HTTP {sc}.",
        }
    except requests.exceptions.Timeout:
        return {
            "ok": False,
            "is_available": False,
            "status_code": 0,
            "message": "Planet API request timed out.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "is_available": False,
            "status_code": 0,
            "message": f"Planet API unreachable: {type(exc).__name__}",
        }


def check_planet_connection(api_key: str | None = None) -> dict[str, Any]:
    """Safely check whether Planet API key is valid and PSScene is reachable. Never raises."""
    key = get_planet_api_key(api_key)
    if not key:
        return {
            "ok": False,
            "is_available": False,
            "status_code": 0,
            "message": "PLANET_API_KEY is not configured.",
        }
    return dict(_check_planet_connection_cached(key))


def get_planet_tile_url(item_id: str, api_key: str, item_type: str = "PSScene") -> str:
    """Build zero-RAM Leaflet/Folium XYZ Tile URL for a Planet Data API item."""
    clean_id = str(item_id or "").strip()
    clean_type = str(item_type or "PSScene").strip()
    clean_key = str(api_key or "").strip()
    if not clean_id or not clean_key:
        return ""
    return f"{PLANET_TILE_BASE}/{clean_type}/{clean_id}/{{z}}/{{x}}/{{y}}.png?api_key={clean_key}"


def list_planet_basemaps(api_key: str | None = None, limit: int = 8) -> list[dict[str, Any]]:
    """List available Planet monthly/quarterly Basemap mosaics (returns ``[]`` if unavailable)."""
    key = get_planet_api_key(api_key)
    if not key:
        return []
    try:
        resp = requests.get(
            f"{PLANET_BASEMAPS_API_BASE}/mosaics",
            params={"_page_size": max(1, min(50, int(limit)))},
            auth=(key, ""),
            headers=_headers(),
            timeout=PLANET_DEFAULT_TIMEOUT,
        )
        if resp.status_code != 200:
            return []
        data = resp.json() if resp.content else {}
        mosaics = data.get("mosaics") or []
        out: list[dict[str, Any]] = []
        for m in mosaics[:limit]:
            if not isinstance(m, dict):
                continue
            links = m.get("_links") or {}
            tiles_url = str(links.get("tiles") or "").strip()
            if not tiles_url:
                continue
            if "api_key=" not in tiles_url:
                sep = "&" if "?" in tiles_url else "?"
                tiles_url = f"{tiles_url}{sep}api_key={key}"
            out.append(
                {
                    "id": str(m.get("id") or ""),
                    "name": str(m.get("name") or m.get("id") or "Planet Basemap"),
                    "first_acquired": str(m.get("first_acquired") or "")[:10],
                    "last_acquired": str(m.get("last_acquired") or "")[:10],
                    "tile_url": tiles_url,
                }
            )
        return out
    except Exception:
        return []


def _normalize_aoi_geometry(aoi_geojson: dict[str, Any] | list[float] | tuple[float, ...]) -> dict[str, Any] | None:
    """Accept a GeoJSON Geometry, Feature, FeatureCollection, or [lon_min, lat_min, lon_max, lat_max] bbox."""
    if isinstance(aoi_geojson, (list, tuple)) and len(aoi_geojson) == 4:
        lon_min, lat_min, lon_max, lat_max = [float(x) for x in aoi_geojson]
        return {
            "type": "Polygon",
            "coordinates": [
                [
                    [lon_min, lat_min],
                    [lon_max, lat_min],
                    [lon_max, lat_max],
                    [lon_min, lat_max],
                    [lon_min, lat_min],
                ]
            ],
        }
    if isinstance(aoi_geojson, dict):
        gtype = str(aoi_geojson.get("type") or "")
        if gtype == "Feature" and isinstance(aoi_geojson.get("geometry"), dict):
            return aoi_geojson["geometry"]
        if gtype == "FeatureCollection":
            feats = aoi_geojson.get("features") or []
            if feats and isinstance(feats[0], dict) and isinstance(feats[0].get("geometry"), dict):
                return feats[0]["geometry"]
        if gtype in ("Polygon", "MultiPolygon", "Point"):
            return aoi_geojson
    return None


def _format_iso_utc(d_val: date | datetime | str, *, end_of_day: bool = False) -> str:
    if isinstance(d_val, datetime):
        return d_val.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(d_val, date):
        t_part = "23:59:59Z" if end_of_day else "00:00:00Z"
        return f"{d_val.isoformat()}T{t_part}"
    s = str(d_val or "").strip()
    if "T" in s:
        return s if s.endswith("Z") else f"{s}Z"
    t_part = "23:59:59Z" if end_of_day else "00:00:00Z"
    return f"{s[:10]}T{t_part}"


def _parse_planet_features(features: list[dict[str, Any]], api_key: str) -> list[dict[str, Any]]:
    scenes: list[dict[str, Any]] = []
    for feat in features:
        if not isinstance(feat, dict):
            continue
        item_id = str(feat.get("id") or "").strip()
        if not item_id:
            continue
        props = feat.get("properties") or {}
        perms = feat.get("_permissions") or []
        links = feat.get("_links") or {}
        cloud_frac = props.get("cloud_cover")
        try:
            cloud_pct = round(max(0.0, min(100.0, float(cloud_frac) * 100.0)), 1) if cloud_frac is not None else 0.0
        except Exception:
            cloud_pct = 0.0
        gsd_raw = props.get("gsd")
        try:
            gsd_m = round(float(gsd_raw), 2) if gsd_raw is not None else 3.0
        except Exception:
            gsd_m = 3.0
        sun_el_raw = props.get("sun_elevation")
        try:
            sun_el = round(float(sun_el_raw), 1) if sun_el_raw is not None else None
        except Exception:
            sun_el = None
        thumb = str(links.get("thumbnail") or "").strip()
        if thumb and "api_key=" not in thumb:
            sep = "&" if "?" in thumb else "?"
            thumb = f"{thumb}{sep}api_key={api_key}"
        downloadable = any("download" in str(p) for p in perms) if perms else True
        scenes.append(
            {
                "id": item_id,
                "acquired": str(props.get("acquired") or ""),
                "date_str": str(props.get("acquired") or "")[:10],
                "cloud_pct": cloud_pct,
                "gsd_m": gsd_m,
                "sun_elevation": sun_el,
                "instrument": str(props.get("instrument") or "PSB.SD"),
                "satellite_id": str(props.get("satellite_id") or ""),
                "downloadable": bool(downloadable),
                "tile_url": get_planet_tile_url(item_id, api_key, item_type="PSScene"),
                "thumbnail_url": thumb,
                "geometry": feat.get("geometry"),
            }
        )
    # Sort by lowest cloud cover first, then newest acquisition date
    scenes.sort(key=lambda s: (float(s["cloud_pct"]), -_iso_sort_key(str(s["acquired"]))))
    return scenes


def _iso_sort_key(iso_str: str) -> float:
    try:
        s = iso_str.replace("Z", "+00:00")
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


def search_planet_scenes_status(
    aoi_geojson: dict[str, Any] | list[float] | tuple[float, ...],
    date_from: date | datetime | str,
    date_to: date | datetime | str,
    max_cloud_pct: float = 25.0,
    api_key: str | None = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Search PlanetScope ``PSScene`` (3 m) scenes with structured status info. Never raises."""
    key = get_planet_api_key(api_key)
    if not key:
        return {
            "ok": False,
            "is_available": False,
            "status_code": 0,
            "scenes": [],
            "message": "PLANET_API_KEY is not configured.",
        }
    geom = _normalize_aoi_geometry(aoi_geojson)
    if geom is None:
        return {
            "ok": False,
            "is_available": True,
            "status_code": 0,
            "scenes": [],
            "message": "Invalid AOI geometry for Planet search.",
        }

    base_config = [
        {"type": "GeometryFilter", "field_name": "geometry", "config": geom},
        {
            "type": "DateRangeFilter",
            "field_name": "acquired",
            "config": {
                "gte": _format_iso_utc(date_from, end_of_day=False),
                "lte": _format_iso_utc(date_to, end_of_day=True),
            },
        },
        {
            "type": "RangeFilter",
            "field_name": "cloud_cover",
            "config": {"lte": max(0.0, min(1.0, float(max_cloud_pct) / 100.0))},
        },
    ]

    page_size = max(1, min(50, int(limit)))
    payload_with_perm = {
        "item_types": ["PSScene"],
        "filter": {
            "type": "AndFilter",
            "config": base_config + [{"type": "PermissionFilter", "config": ["assets:download"]}],
        },
    }
    payload_no_perm = {
        "item_types": ["PSScene"],
        "filter": {"type": "AndFilter", "config": base_config},
    }

    try:
        resp = requests.post(
            f"{PLANET_DATA_API_BASE}/quick-search",
            params={"_page_size": page_size},
            json=payload_with_perm,
            auth=(key, ""),
            headers=_headers(),
            timeout=PLANET_DEFAULT_TIMEOUT + 4,
        )
        # Retry without PermissionFilter if E&R/preview account has view/tile-only access
        if resp.status_code in (400, 403):
            resp = requests.post(
                f"{PLANET_DATA_API_BASE}/quick-search",
                params={"_page_size": page_size},
                json=payload_no_perm,
                auth=(key, ""),
                headers=_headers(),
                timeout=PLANET_DEFAULT_TIMEOUT + 4,
            )
        sc = int(resp.status_code)
        if sc == 200:
            feats = (resp.json() if resp.content else {}).get("features") or []
            if not feats:
                # Try once without PermissionFilter in case account has view/tile-only scenes
                resp2 = requests.post(
                    f"{PLANET_DATA_API_BASE}/quick-search",
                    params={"_page_size": page_size},
                    json=payload_no_perm,
                    auth=(key, ""),
                    headers=_headers(),
                    timeout=PLANET_DEFAULT_TIMEOUT + 4,
                )
                if resp2.status_code == 200:
                    feats = (resp2.json() if resp2.content else {}).get("features") or []
            scenes = _parse_planet_features(feats, key)
            return {
                "ok": True,
                "is_available": True,
                "status_code": 200,
                "scenes": scenes[:page_size],
                "message": f"Found {len(scenes[:page_size])} PlanetScope PSScene item(s).",
            }
        if sc in (401, 402, 403):
            return {
                "ok": False,
                "is_available": False,
                "status_code": sc,
                "scenes": [],
                "message": f"Planet API access denied or quota exceeded (HTTP {sc}).",
            }
        if sc == 429:
            return {
                "ok": False,
                "is_available": False,
                "status_code": sc,
                "scenes": [],
                "message": "Planet API rate limit exceeded (HTTP 429).",
            }
        return {
            "ok": False,
            "is_available": False,
            "status_code": sc,
            "scenes": [],
            "message": f"Planet search failed (HTTP {sc}).",
        }
    except requests.exceptions.Timeout:
        return {
            "ok": False,
            "is_available": False,
            "status_code": 0,
            "scenes": [],
            "message": "Planet search timed out.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "is_available": False,
            "status_code": 0,
            "scenes": [],
            "message": f"Planet search error: {type(exc).__name__}",
        }


def search_planet_scenes(
    aoi_geojson: dict[str, Any] | list[float] | tuple[float, ...],
    date_from: date | datetime | str,
    date_to: date | datetime | str,
    max_cloud_pct: float = 25.0,
    api_key: str | None = None,
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Search PlanetScope ``PSScene`` (3 m) scenes. Returns clean list (``[]`` if no key or unreachable)."""
    res = search_planet_scenes_status(
        aoi_geojson=aoi_geojson,
        date_from=date_from,
        date_to=date_to,
        max_cloud_pct=max_cloud_pct,
        api_key=api_key,
        limit=limit,
    )
    return list(res.get("scenes") or [])


def _stretch_u8(arr_3: np.ndarray) -> np.ndarray:
    """Robust 2–98% percentile stretch for `(H, W, 3)` reflectance array -> uint8 RGB."""
    out = np.zeros(arr_3.shape, dtype=np.uint8)
    for c in range(arr_3.shape[2]):
        ch = arr_3[:, :, c].astype(np.float32)
        valid = np.isfinite(ch) & (ch > 0)
        if not np.any(valid):
            continue
        p2, p98 = np.percentile(ch[valid], [2.0, 98.0])
        if p98 - p2 < 1e-6:
            p98 = p2 + 1.0
        scaled = np.clip((ch - p2) / (p98 - p2), 0.0, 1.0) * 255.0
        out[:, :, c] = np.where(valid, scaled, 0.0).astype(np.uint8)
    return out


def _scalar_stats(arr: np.ndarray) -> dict[str, float | None]:
    valid = arr[np.isfinite(arr)]
    if valid.size == 0:
        return {"min": None, "max": None, "mean": None, "median": None, "std": None}
    return {
        "min": round(float(np.min(valid)), 4),
        "max": round(float(np.max(valid)), 4),
        "mean": round(float(np.mean(valid)), 4),
        "median": round(float(np.median(valid)), 4),
        "std": round(float(np.std(valid)), 4),
    }


def compute_planet_indices_from_4band(bands_bgrn: np.ndarray) -> dict[str, Any]:
    """Compute stretched RGB, False-Color (NIR,R,G), NDVI, and NDWI from `(4, H, W)` `(B, G, R, NIR)` array."""
    arr = np.asarray(bands_bgrn, dtype=np.float32)
    if arr.ndim != 3 or arr.shape[0] < 3:
        raise ValueError(f"Expected (3 or 4, H, W) Planet band array, got {arr.shape}")

    blue = arr[0]
    green = arr[1]
    red = arr[2]
    rgb_stack = np.stack([red, green, blue], axis=-1)
    rgb_u8 = _stretch_u8(rgb_stack)

    if arr.shape[0] >= 4:
        nir = arr[3]
        fc_u8 = _stretch_u8(np.stack([nir, red, green], axis=-1))
        valid_px = np.isfinite(blue) & np.isfinite(green) & np.isfinite(red) & np.isfinite(nir) & (
            (red > 0) | (green > 0) | (nir > 0)
        )
        ndvi_raw = np.where(valid_px, (nir - red) / (nir + red + 1e-6), np.nan)
        ndwi_raw = np.where(valid_px, (green - nir) / (green + nir + 1e-6), np.nan)
        ndvi = np.where(np.isfinite(ndvi_raw), np.clip(ndvi_raw, -1.0, 1.0), np.nan).astype(np.float32)
        ndwi = np.where(np.isfinite(ndwi_raw), np.clip(ndwi_raw, -1.0, 1.0), np.nan).astype(np.float32)
        return {
            "rgb_uint8": rgb_u8,
            "false_color_uint8": fc_u8,
            "ndvi": ndvi,
            "ndwi": ndwi,
            "ndvi_stats": _scalar_stats(ndvi),
            "ndwi_stats": _scalar_stats(ndwi),
        }

    return {
        "rgb_uint8": rgb_u8,
        "false_color_uint8": None,
        "ndvi": None,
        "ndwi": None,
        "ndvi_stats": _scalar_stats(np.array([], dtype=np.float32)),
        "ndwi_stats": _scalar_stats(np.array([], dtype=np.float32)),
    }


def fetch_planet_aoi_bands(
    item_id: str,
    aoi_bounds_wgs84: list[float] | tuple[float, float, float, float],
    api_key: str | None = None,
    max_dim: int = PLANET_MAX_DIM_DEFAULT,
    item_type: str = "PSScene",
) -> dict[str, Any]:
    """Memory-safe AOI analytic download via windowed rasterio range-read (capped at `<= max_dim x max_dim`).

    If asset is inactive, triggers activation asynchronously and returns `status='activating'` cleanly.
    If account is tile-only or out of quota (`HTTP 402/403/429`), returns `status='tile_only_or_quota'`.
    Never raises unhandled exceptions.
    """
    key = get_planet_api_key(api_key)
    if not key:
        return {
            "status": "unavailable",
            "tile_url": "",
            "fallback_recommended": True,
            "message": "PLANET_API_KEY is not configured.",
        }

    tile_url = get_planet_tile_url(item_id, key, item_type=item_type)
    try:
        resp = requests.get(
            f"{PLANET_DATA_API_BASE}/item-types/{item_type}/items/{item_id}/assets/",
            auth=(key, ""),
            headers=_headers(),
            timeout=PLANET_DEFAULT_TIMEOUT + 2,
        )
        sc = int(resp.status_code)
        if sc in (402, 403, 429):
            return {
                "status": "tile_only_or_quota",
                "status_code": sc,
                "tile_url": tile_url,
                "fallback_recommended": True,
                "message": f"Planet analytic download unavailable (HTTP {sc}). Using 3 m XYZ tiles only.",
            }
        if sc != 200:
            return {
                "status": "error",
                "status_code": sc,
                "tile_url": tile_url,
                "fallback_recommended": True,
                "message": f"Planet assets endpoint returned HTTP {sc}.",
            }
        assets = resp.json() if resp.content else {}
    except Exception as exc:
        return {
            "status": "error",
            "tile_url": tile_url,
            "fallback_recommended": True,
            "message": f"Planet assets check failed: {type(exc).__name__}",
        }

    chosen_name: str | None = None
    chosen_asset: dict[str, Any] | None = None
    for cand in PLANET_ASSET_PRIORITY:
        a = assets.get(cand)
        if isinstance(a, dict) and a.get("status") in ("active", "inactive", "activating"):
            chosen_name = cand
            chosen_asset = a
            break

    if chosen_asset is None or chosen_name is None:
        return {
            "status": "tile_only_or_quota",
            "tile_url": tile_url,
            "fallback_recommended": True,
            "message": "No downloadable 4-band or visual asset available for this scene. Using 3 m XYZ tiles.",
        }

    a_status = str(chosen_asset.get("status") or "")
    if a_status == "inactive":
        act_url = str((chosen_asset.get("_links") or {}).get("activate") or "").strip()
        if act_url:
            try:
                requests.post(act_url, auth=(key, ""), headers=_headers(), timeout=PLANET_DEFAULT_TIMEOUT)
            except Exception:
                pass
        return {
            "status": "activating",
            "asset_type": chosen_name,
            "tile_url": tile_url,
            "fallback_recommended": False,
            "message": f"Asset '{chosen_name}' activation requested (~30–90 s). Live 3 m XYZ tiles are available now.",
        }
    if a_status == "activating":
        return {
            "status": "activating",
            "asset_type": chosen_name,
            "tile_url": tile_url,
            "fallback_recommended": False,
            "message": f"Asset '{chosen_name}' is still activating (~30–90 s). Live 3 m XYZ tiles are available now.",
        }

    dl_url = str(chosen_asset.get("location") or "").strip()
    if not dl_url:
        return {
            "status": "tile_only_or_quota",
            "asset_type": chosen_name,
            "tile_url": tile_url,
            "fallback_recommended": True,
            "message": f"Asset '{chosen_name}' has no active download URL.",
        }

    # Windowed COG/GeoTIFF read strictly over AOI, capped at <= max_dim x max_dim (< 30 MB peak RAM)
    try:
        import rasterio
        from rasterio.enums import Resampling
        from rasterio.warp import transform_bounds
        from rasterio.windows import from_bounds

        lon_min, lat_min, lon_max, lat_max = [float(v) for v in aoi_bounds_wgs84]
        cap_dim = max(64, min(1024, int(max_dim)))

        with rasterio.Env(
            GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
            CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif,.tiff",
        ):
            with rasterio.open(dl_url) as src:
                b_src = transform_bounds("EPSG:4326", src.crs, lon_min, lat_min, lon_max, lat_max, densify_pts=8)
                win = from_bounds(*b_src, transform=src.transform)
                win = win.intersection(rasterio.windows.Window(0, 0, src.width, src.height))
                if win.width < 2 or win.height < 2:
                    return {
                        "status": "error",
                        "asset_type": chosen_name,
                        "tile_url": tile_url,
                        "fallback_recommended": True,
                        "message": "AOI does not overlap the active Planet scene extent.",
                    }
                scale = min(1.0, float(cap_dim) / float(max(win.width, win.height)))
                out_h = max(2, int(round(win.height * scale)))
                out_w = max(2, int(round(win.width * scale)))
                n_bands = min(4, int(src.count))
                data = src.read(
                    indexes=list(range(1, n_bands + 1)),
                    window=win,
                    out_shape=(n_bands, out_h, out_w),
                    resampling=Resampling.bilinear,
                    boundless=False,
                ).astype(np.float32)
                if src.nodata is not None:
                    data = np.where(data == float(src.nodata), np.nan, data)
                win_bounds_src = rasterio.windows.bounds(win, src.transform)
                wb_wgs = transform_bounds(src.crs, "EPSG:4326", *win_bounds_src, densify_pts=4)
                bounds_4326 = [[float(wb_wgs[1]), float(wb_wgs[0])], [float(wb_wgs[3]), float(wb_wgs[2])]]

        idx_res = compute_planet_indices_from_4band(data)
        return {
            "status": "ok",
            "asset_type": chosen_name,
            "tile_url": tile_url,
            "bounds_4326": bounds_4326,
            "width": out_w,
            "height": out_h,
            "fallback_recommended": False,
            "message": f"Loaded {out_w}×{out_h} px ({chosen_name}) clipped to AOI.",
            **idx_res,
        }
    except ImportError:
        return {
            "status": "tile_only_or_quota",
            "asset_type": chosen_name,
            "tile_url": tile_url,
            "fallback_recommended": True,
            "message": "rasterio is not installed — using zero-RAM 3 m XYZ tiles only.",
        }
    except Exception as exc:
        return {
            "status": "tile_only_or_quota",
            "asset_type": chosen_name,
            "tile_url": tile_url,
            "fallback_recommended": True,
            "message": f"Windowed Planet read failed ({type(exc).__name__}). Live 3 m XYZ tiles remain available.",
        }
