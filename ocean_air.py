"""Marine (SST, Waves, Currents, SMOS/SMAP Salinity Context) & Air Quality (Sentinel-5P TROPOMI + CAMS Europe).

100% free public APIs (zero API keys required), strict timeouts, graceful offline/inland fallbacks,
and minimal memory footprint (1 GB RAM safe for Streamlit Cloud).
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np
import requests

OPEN_METEO_AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
OPEN_METEO_MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
MPC_STAC_SEARCH_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"

_USER_AGENT = "GeoSatPlan/1.0 (Remote Sensing Marine & Air Quality)"

SALINITY_CONTEXT_SL = (
    "Satelitska slanost morja (ESA SMOS / NASA SMAP L-pas, 25–40 km piksel) je uporabna za odprto Jadransko "
    "in Sredozemsko morje (tipično ~37,0–38,5 PSU; v Tržaškem zalivu sezonsko nižja ~33–37 PSU zaradi pritoka Soče), "
    "medtem ko v ozkih obalnih zalivih zaradi kopne kontaminacije pasivnega mikrovalovnega signala veljajo referenčni "
    "podatki Copernicus Marine (CMEMS) in obalne boje (npr. NIB Vida pri Piranu)."
)
SALINITY_CONTEXT_EN = (
    "Satellite sea surface salinity (ESA SMOS / NASA SMAP L-band, 25–40 km pixels) applies to open Adriatic "
    "and Mediterranean waters (typically ~37.0–38.5 PSU; lower ~33–37 PSU seasonally in the Gulf of Trieste due to Soča/Isonzo inflow). "
    "In narrow coastal bays, passive microwave land contamination limits direct SMOS/SMAP retrieval, so Copernicus Marine (CMEMS) "
    "and coastal buoys (e.g., NIB Vida off Piran) provide local reference context."
)


def _eaqi_status(eaqi: float | None) -> tuple[str, str, str]:
    """Map European AQI (0–100+) to (label_sl, label_en, color_hex)."""
    if eaqi is None or not math.isfinite(eaqi):
        return "Ni podatka", "Unavailable", "#64748B"
    if eaqi <= 20.0:
        return "Dobra", "Good", "#16A34A"
    if eaqi <= 40.0:
        return "Zadovoljiva", "Fair", "#65A30D"
    if eaqi <= 60.0:
        return "Zmerna", "Moderate", "#D97706"
    if eaqi <= 80.0:
        return "Slaba", "Poor", "#EA580C"
    if eaqi <= 100.0:
        return "Zelo slaba", "Very Poor", "#DC2626"
    return "Izjemno slaba", "Extremely Poor", "#7F1D1D"


def _latest_valid(arr: list[Any], idx_hint: int | None = None) -> float | None:
    if not arr:
        return None
    if idx_hint is not None and 0 <= idx_hint < len(arr) and arr[idx_hint] is not None:
        try:
            v = float(arr[idx_hint])
            if math.isfinite(v):
                return round(v, 2)
        except (TypeError, ValueError):
            pass
    for item in arr:
        if item is not None:
            try:
                v = float(item)
                if math.isfinite(v):
                    return round(v, 2)
            except (TypeError, ValueError):
                continue
    return None


def _stats_24h(arr: list[Any], start_idx: int = 0) -> tuple[float | None, float | None]:
    sl = arr[start_idx : start_idx + 24] if arr else []
    vals: list[float] = []
    for x in sl:
        if x is not None:
            try:
                v = float(x)
                if math.isfinite(v):
                    vals.append(v)
            except (TypeError, ValueError):
                pass
    if not vals:
        return None, None
    return round(sum(vals) / len(vals), 2), round(max(vals), 2)


def _find_now_index(times: list[str]) -> int:
    """Find the hourly index closest to current UTC/local hour."""
    if not times:
        return 0
    now_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    for idx, ts in enumerate(times):
        if str(ts).startswith(now_prefix):
            return idx
    return min(24, len(times) - 1) if len(times) > 24 else 0


# ---------------------------------------------------------------------------
# 1. Air Quality — Copernicus CAMS Europe via Open-Meteo Air Quality API
# ---------------------------------------------------------------------------
def fetch_air_quality_cams(
    lat: float,
    lon: float,
    days: int = 3,
    timeout: float = 6.0,
) -> dict[str, Any]:
    """Fetch hourly Copernicus CAMS Europe air quality metrics (PM2.5, PM10, NO2, O3, SO2, CO, EAQI)."""
    f_days = max(1, min(5, int(days)))
    params = {
        "latitude": round(float(lat), 5),
        "longitude": round(float(lon), 5),
        "hourly": "pm2_5,pm10,nitrogen_dioxide,ozone,sulphur_dioxide,carbon_monoxide,european_aqi",
        "forecast_days": f_days,
        "timezone": "auto",
    }
    try:
        resp = requests.get(
            OPEN_METEO_AIR_URL,
            params=params,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "current": {},
            "stats_24h": {},
            "status_sl": "Ni podatka",
            "status_en": "Unavailable",
            "status_color": "#64748B",
            "hourly": [],
        }

    hourly_raw = payload.get("hourly") or {}
    times = list(hourly_raw.get("time") or [])
    if not times:
        return {
            "ok": False,
            "error": "empty hourly response",
            "current": {},
            "stats_24h": {},
            "status_sl": "Ni podatka",
            "status_en": "Unavailable",
            "status_color": "#64748B",
            "hourly": [],
        }

    keys = ("pm2_5", "pm10", "nitrogen_dioxide", "ozone", "sulphur_dioxide", "carbon_monoxide", "european_aqi")
    now_i = _find_now_index(times)

    current: dict[str, float | None] = {}
    stats_24h: dict[str, dict[str, float | None]] = {}
    for k in keys:
        arr = list(hourly_raw.get(k) or [])
        current[k] = _latest_valid(arr, idx_hint=now_i)
        m24, mx24 = _stats_24h(arr, start_idx=0)
        stats_24h[k] = {"mean_24h": m24, "max_24h": mx24}

    st_sl, st_en, st_col = _eaqi_status(current.get("european_aqi"))

    hourly_rows: list[dict[str, Any]] = []
    n_h = min(len(times), f_days * 24)
    for i in range(n_h):
        row: dict[str, Any] = {"time": str(times[i])}
        for k in keys:
            arr = hourly_raw.get(k) or []
            v = arr[i] if i < len(arr) else None
            row[k] = float(v) if (v is not None and math.isfinite(float(v))) else None
        hourly_rows.append(row)

    return {
        "ok": True,
        "error": None,
        "source": "Copernicus CAMS Europe (Open-Meteo, 10 km)",
        "lat": round(float(lat), 5),
        "lon": round(float(lon), 5),
        "current": current,
        "stats_24h": stats_24h,
        "status_sl": st_sl,
        "status_en": st_en,
        "status_color": st_col,
        "hourly": hourly_rows,
    }


# ---------------------------------------------------------------------------
# 2. Marine Conditions — SST, Waves, Currents & SMOS/SMAP Salinity Context
# ---------------------------------------------------------------------------
def fetch_marine_conditions(
    lat: float,
    lon: float,
    days: int = 3,
    timeout: float = 6.0,
) -> dict[str, Any]:
    """Fetch Open-Meteo Marine hourly SST, wave height/direction/period, and ocean current velocity."""
    f_days = max(1, min(5, int(days)))
    params = {
        "latitude": round(float(lat), 5),
        "longitude": round(float(lon), 5),
        "hourly": "sea_surface_temperature,wave_height,wave_direction,wave_period,ocean_current_velocity",
        "forecast_days": f_days,
        "timezone": "auto",
    }
    inland_msg_sl = "Lokacija je na kopnem — izberite morsko/obalno točko (npr. Piran/Koper) za morske podatke."
    inland_msg_en = "Location is inland — select a marine/coastal point (e.g. Piran/Koper) for marine data."

    try:
        resp = requests.get(
            OPEN_METEO_MARINE_URL,
            params=params,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code == 400:
            return {
                "ok": True,
                "is_marine": False,
                "message": inland_msg_sl,
                "message_sl": inland_msg_sl,
                "message_en": inland_msg_en,
                "salinity_note_sl": SALINITY_CONTEXT_SL,
                "salinity_note_en": SALINITY_CONTEXT_EN,
                "current": {},
                "hourly": [],
            }
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        return {
            "ok": False,
            "is_marine": False,
            "error": str(exc),
            "message": f"Marine API ni dosegljiv: {exc}",
            "message_sl": f"Marine API ni dosegljiv: {exc}",
            "message_en": f"Marine API unavailable: {exc}",
            "salinity_note_sl": SALINITY_CONTEXT_SL,
            "salinity_note_en": SALINITY_CONTEXT_EN,
            "current": {},
            "hourly": [],
        }

    hourly_raw = payload.get("hourly") or {}
    times = list(hourly_raw.get("time") or [])
    keys = (
        "sea_surface_temperature",
        "wave_height",
        "wave_direction",
        "wave_period",
        "ocean_current_velocity",
    )

    has_any_marine = False
    for k in keys:
        arr = hourly_raw.get(k) or []
        if any(v is not None for v in arr):
            has_any_marine = True
            break

    if not times or not has_any_marine:
        return {
            "ok": True,
            "is_marine": False,
            "message": inland_msg_sl,
            "message_sl": inland_msg_sl,
            "message_en": inland_msg_en,
            "salinity_note_sl": SALINITY_CONTEXT_SL,
            "salinity_note_en": SALINITY_CONTEXT_EN,
            "current": {},
            "hourly": [],
        }

    now_i = _find_now_index(times)
    current = {k: _latest_valid(list(hourly_raw.get(k) or []), idx_hint=now_i) for k in keys}

    hourly_rows: list[dict[str, Any]] = []
    n_h = min(len(times), f_days * 24)
    for i in range(n_h):
        row: dict[str, Any] = {"time": str(times[i])}
        for k in keys:
            arr = hourly_raw.get(k) or []
            v = arr[i] if i < len(arr) else None
            row[k] = float(v) if (v is not None and math.isfinite(float(v))) else None
        hourly_rows.append(row)

    return {
        "ok": True,
        "is_marine": True,
        "error": None,
        "source": "Open-Meteo Marine (Copernicus / ERA5 / WAM)",
        "lat": round(float(lat), 5),
        "lon": round(float(lon), 5),
        "current": current,
        "hourly": hourly_rows,
        "salinity_note_sl": SALINITY_CONTEXT_SL,
        "salinity_note_en": SALINITY_CONTEXT_EN,
        "message": "",
        "message_sl": "",
        "message_en": "",
    }


# ---------------------------------------------------------------------------
# 3. Sentinel-5P TROPOMI & Sentinel-3 SLSTR/OLCI STAC Metadata Search
# ---------------------------------------------------------------------------
def _extract_bbox_from_aoi(aoi_geojson: Any) -> list[float] | None:
    if isinstance(aoi_geojson, (list, tuple)) and len(aoi_geojson) == 4:
        return [float(x) for x in aoi_geojson]
    if isinstance(aoi_geojson, dict):
        if "bbox" in aoi_geojson and isinstance(aoi_geojson["bbox"], (list, tuple)) and len(aoi_geojson["bbox"]) == 4:
            return [float(x) for x in aoi_geojson["bbox"]]
        geom = aoi_geojson.get("geometry") if aoi_geojson.get("type") == "Feature" else aoi_geojson
        coords = geom.get("coordinates") if isinstance(geom, dict) else None
        if coords:
            pts: list[tuple[float, float]] = []

            def _walk(obj: Any) -> None:
                if isinstance(obj, (list, tuple)) and len(obj) >= 2 and isinstance(obj[0], (int, float)):
                    pts.append((float(obj[0]), float(obj[1])))
                elif isinstance(obj, (list, tuple)):
                    for item in obj:
                        _walk(item)

            _walk(coords)
            if pts:
                lons = [p[0] for p in pts]
                lats = [p[1] for p in pts]
                return [min(lons), min(lats), max(lons), max(lats)]
    return None


def _coerce_iso_date(d: Any, default_dt: date) -> str:
    if isinstance(d, datetime):
        return d.date().isoformat()
    if isinstance(d, date):
        return d.isoformat()
    if isinstance(d, str) and len(d.strip()) >= 10:
        return d.strip()[:10]
    return default_dt.isoformat()


def _query_mpc_collection(
    collection_id: str,
    bbox: list[float],
    dt_range: str,
    limit: int = 8,
    timeout: float = 5.0,
) -> list[dict[str, Any]]:
    body = {
        "collections": [collection_id],
        "bbox": bbox,
        "datetime": dt_range,
        "limit": int(limit),
    }
    resp = requests.post(
        MPC_STAC_SEARCH_URL,
        json=body,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        return []
    feats = resp.json().get("features") or []
    rows: list[dict[str, Any]] = []
    for f in feats:
        props = f.get("properties") or {}
        dt_s = str(props.get("datetime") or props.get("start_datetime") or "")[:19].replace("T", " ")
        prod = str(props.get("s5p:product_type") or props.get("s3:product_type") or props.get("platform") or collection_id)
        rows.append(
            {
                "id": str(f.get("id") or ""),
                "collection": collection_id,
                "datetime_utc": dt_s,
                "product": prod,
                "platform": str(props.get("platform") or ""),
            }
        )
    return rows


def search_sentinel5p_and_sentinel3_stac(
    aoi_geojson: Any,
    date_from: Any = None,
    date_to: Any = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Fast STAC metadata query for recent Sentinel-5P TROPOMI and Sentinel-3 SLSTR/OLCI passes."""
    bbox = _extract_bbox_from_aoi(aoi_geojson)
    if bbox is None:
        return {"ok": False, "s5p_scenes": [], "s3_scenes": [], "error": "invalid AOI"}

    today = datetime.now(timezone.utc).date()
    d_to = _coerce_iso_date(date_to, today)
    d_from = _coerce_iso_date(date_from, today - timedelta(days=30))
    if d_from > d_to:
        d_from, d_to = d_to, d_from
    dt_range = f"{d_from}T00:00:00Z/{d_to}T23:59:59Z"

    s5p_scenes: list[dict[str, Any]] = []
    s3_scenes: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        s5p_scenes = _query_mpc_collection("sentinel-5p-l2-netcdf", bbox, dt_range, limit=8, timeout=timeout)
    except Exception as exc:
        errors.append(f"S5P: {exc}")

    for s3_col in ("sentinel-3-slstr-wst-l2-netcdf", "sentinel-3-olci-wfr-l2-netcdf"):
        try:
            found = _query_mpc_collection(s3_col, bbox, dt_range, limit=5, timeout=timeout)
            s3_scenes.extend(found)
        except Exception as exc:
            errors.append(f"{s3_col}: {exc}")

    s3_scenes.sort(key=lambda r: r.get("datetime_utc", ""), reverse=True)
    return {
        "ok": (len(errors) == 0) or bool(s5p_scenes or s3_scenes),
        "s5p_scenes": s5p_scenes,
        "s3_scenes": s3_scenes[:10],
        "datetime_range": dt_range,
        "error": "; ".join(errors) if (errors and not s5p_scenes and not s3_scenes) else None,
    }


# ---------------------------------------------------------------------------
# 4. Landsat C2 L2 Thermal ST_B10 -> °C Conversion (100 m Coastal SST / LST)
# ---------------------------------------------------------------------------
def landsat_st_b10_to_celsius(dn_array: Any) -> np.ndarray:
    """Convert Landsat Collection 2 Level-2 Thermal band ST_B10 DN values to Celsius (°C).

    Official USGS C2 L2 formula: ``T [K] = DN * 0.00341802 + 149.0`` -> ``T [°C] = T [K] - 273.15``.
    Zero / fill DN values (``<= 0``) are masked to ``NaN``.
    """
    arr = np.asarray(dn_array, dtype=np.float64)
    out = np.full_like(arr, np.nan, dtype=np.float64)
    valid = np.isfinite(arr) & (arr > 0.0)
    out[valid] = arr[valid] * 0.00341802 + 149.0 - 273.15
    return out
