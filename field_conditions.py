"""Slovenian SIGNAL Permanent GNSS Network Proximity, Live NOAA Kp Ionosphere Index,
Open-Meteo Field Weather & Geodetic Go/No-Go Readiness Estimator.

100% free public APIs (zero API keys required), strict timeouts & graceful offline fallbacks,
and minimal memory footprint (1 GB RAM safe for Streamlit Cloud).
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

import requests

# ---------------------------------------------------------------------------
# 1. Slovenian SIGNAL Permanent GNSS Reference Network Catalog
#    (Approximate WGS84 reference planning coordinates for the 16 public
#     Slovenian SIGNAL permanent stations — planning use only.)
# ---------------------------------------------------------------------------
SIGNAL_STATIONS: list[dict[str, Any]] = [
    {"code": "LJUB", "name": "Ljubljana", "lat": 46.0514, "lon": 14.5060},
    {"code": "MARI", "name": "Maribor", "lat": 46.5547, "lon": 15.6459},
    {"code": "CELJ", "name": "Celje", "lat": 46.2397, "lon": 15.2677},
    {"code": "KOPR", "name": "Koper", "lat": 45.5481, "lon": 13.7302},
    {"code": "NOVM", "name": "Novo mesto", "lat": 45.8040, "lon": 15.1689},
    {"code": "KRAN", "name": "Kranj", "lat": 46.2389, "lon": 14.3556},
    {"code": "MSOB", "name": "Murska Sobota", "lat": 46.6611, "lon": 16.1664},
    {"code": "NGOR", "name": "Nova Gorica", "lat": 45.9560, "lon": 13.6484},
    {"code": "SLGR", "name": "Slovenj Gradec", "lat": 46.5103, "lon": 15.0806},
    {"code": "POST", "name": "Postojna", "lat": 45.7744, "lon": 14.2153},
    {"code": "CRNO", "name": "Črnomelj", "lat": 45.5711, "lon": 15.1889},
    {"code": "KOCE", "name": "Kočevje", "lat": 45.6433, "lon": 14.8633},
    {"code": "BOVE", "name": "Bovec", "lat": 46.3381, "lon": 13.5522},
    {"code": "LEND", "name": "Lendava", "lat": 46.5649, "lon": 16.4509},
    {"code": "ORMO", "name": "Ormož", "lat": 46.4114, "lon": 16.1544},
    {"code": "IBIS", "name": "Ilirska Bistrica", "lat": 45.5675, "lon": 14.2500},
]

NOAA_KP_OBSERVED_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
NOAA_KP_FORECAST_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json"
OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

_USER_AGENT = "GeoSatPlan/1.0 (Geodetic GNSS Planning)"


def _geodesic_dist_az(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Return geodesic distance in km and forward azimuth in degrees [0, 360)."""
    try:
        from pyproj import Geod  # type: ignore

        geod = Geod(ellps="WGS84")
        az12, _az21, dist_m = geod.inv(lon1, lat1, lon2, lat2)
        return float(dist_m) / 1000.0, float(az12) % 360.0
    except Exception:
        pass

    # Fallback: spherical Haversine + forward azimuth
    r_earth = 6371.0088
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    dist_km = 2.0 * r_earth * math.asin(min(1.0, math.sqrt(max(0.0, a))))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    az = math.degrees(math.atan2(y, x)) % 360.0
    return float(dist_km), float(az)


def find_nearest_signal_stations(lat: float, lon: float, n: int = 3) -> dict[str, Any]:
    """Find the ``n`` nearest Slovenian SIGNAL permanent GNSS stations with geodesic distance & azimuth."""
    n_clamped = max(1, min(int(n), len(SIGNAL_STATIONS)))
    ranked: list[dict[str, Any]] = []
    for st in SIGNAL_STATIONS:
        dist_km, az_deg = _geodesic_dist_az(float(lat), float(lon), float(st["lat"]), float(st["lon"]))
        ranked.append(
            {
                "code": st["code"],
                "name": st["name"],
                "lat": float(st["lat"]),
                "lon": float(st["lon"]),
                "distance_km": round(dist_km, 2),
                "azimuth_deg": round(az_deg, 1),
            }
        )
    ranked.sort(key=lambda item: item["distance_km"])
    nearest = ranked[0]
    nearest_km = float(nearest["distance_km"])
    return {
        "nearest": nearest,
        "stations": ranked[:n_clamped],
        "nearest_km": nearest_km,
        "in_slovenia_coverage": nearest_km <= 80.0,
    }


def _kp_to_noaa_scale(kp: float | None) -> tuple[str, str, str]:
    """Map numeric Kp index to NOAA G-scale and Slovenian/English labels."""
    if kp is None or not math.isfinite(kp):
        return "N/A", "Ni podatka", "Unavailable"
    if kp < 4.0:
        return "G0", "Mirno (G0)", "Quiet (G0)"
    if kp < 5.0:
        return "G0", "Nemirno (Kp 4)", "Unsettled (Kp 4)"
    if kp < 6.0:
        return "G1", "Manjša geomagnetna nevihta (G1)", "Minor Geomagnetic Storm (G1)"
    if kp < 7.0:
        return "G2", "Zmerna geomagnetna nevihta (G2)", "Moderate Geomagnetic Storm (G2)"
    if kp < 8.0:
        return "G3", "Močna geomagnetna nevihta (G3)", "Strong Geomagnetic Storm (G3)"
    if kp < 9.0:
        return "G4", "Zelo močna nevihta (G4)", "Severe Geomagnetic Storm (G4)"
    return "G5", "Ekstremna nevihta (G5)", "Extreme Geomagnetic Storm (G5)"


def _parse_noaa_table(raw: Any, default_kind: str) -> list[dict[str, Any]]:
    """Parse NOAA SWPC JSON (list-of-lists with header row OR list-of-dicts) into normalized entries."""
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list) or not raw:
        return out

    # Case A: list of dicts
    if isinstance(raw[0], dict):
        for row in raw:
            if not isinstance(row, dict):
                continue
            t_str = str(row.get("time_tag") or row.get("time") or "").strip()
            kp_raw = row.get("Kp") if "Kp" in row else row.get("kp")
            if not t_str or kp_raw is None:
                continue
            try:
                kp_val = float(kp_raw)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(kp_val):
                continue
            obs_flag = str(row.get("observed") or default_kind).strip().lower()
            kind = "observed" if obs_flag == "observed" else "predicted"
            out.append({"time_utc": t_str[:16], "kp": round(kp_val, 2), "kind": kind})
        return out

    # Case B: list of lists with header row 0
    if isinstance(raw[0], (list, tuple)):
        headers = [str(h).strip().lower() for h in raw[0]]
        idx_t = 0
        idx_kp = 1
        idx_obs = None
        for idx, h in enumerate(headers):
            if "time" in h:
                idx_t = idx
            elif h == "kp" or h.startswith("kp_"):
                idx_kp = idx
            elif "observed" in h:
                idx_obs = idx
        for row in raw[1:]:
            if not isinstance(row, (list, tuple)) or len(row) <= max(idx_t, idx_kp):
                continue
            t_str = str(row[idx_t] or "").strip()
            try:
                kp_val = float(row[idx_kp])
            except (TypeError, ValueError):
                continue
            if not t_str or not math.isfinite(kp_val):
                continue
            kind = default_kind
            if idx_obs is not None and len(row) > idx_obs:
                obs_flag = str(row[idx_obs] or "").strip().lower()
                if obs_flag == "observed":
                    kind = "observed"
                elif obs_flag in ("estimated", "predicted"):
                    kind = "predicted"
            out.append({"time_utc": t_str[:16], "kp": round(kp_val, 2), "kind": kind})
    return out


def fetch_noaa_kp_index(timeout: float = 5.0) -> dict[str, Any]:
    """Fetch live observed 3-hour Planetary Kp index and 3-day forecast from NOAA SWPC."""
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    obs_entries: list[dict[str, Any]] = []
    fc_entries: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        r_obs = requests.get(NOAA_KP_OBSERVED_URL, headers=headers, timeout=timeout)
        r_obs.raise_for_status()
        obs_entries = _parse_noaa_table(r_obs.json(), default_kind="observed")
    except Exception as exc:
        errors.append(f"observed: {exc}")

    try:
        r_fc = requests.get(NOAA_KP_FORECAST_URL, headers=headers, timeout=timeout)
        r_fc.raise_for_status()
        fc_entries = _parse_noaa_table(r_fc.json(), default_kind="predicted")
    except Exception as exc:
        errors.append(f"forecast: {exc}")

    if not obs_entries and not fc_entries:
        return {
            "ok": False,
            "current_kp": None,
            "max_24h_kp": None,
            "max_forecast_kp": None,
            "noaa_scale": "N/A",
            "status_label_sl": "NOAA SWPC ni dosegljiv",
            "status_label_en": "NOAA SWPC unavailable",
            "series": [],
            "error": "; ".join(errors) if errors else "empty response",
        }

    # Combine observed (recent 24h = last 8 3-hour bins) + predicted entries without duplicates
    recent_obs = obs_entries[-8:] if obs_entries else [e for e in fc_entries if e["kind"] == "observed"][-8:]
    predicted_only = [e for e in fc_entries if e["kind"] != "observed"]

    seen_t: set[str] = set()
    series: list[dict[str, Any]] = []
    for item in recent_obs + predicted_only:
        tk = item["time_utc"]
        if tk in seen_t:
            continue
        seen_t.add(tk)
        series.append(item)

    current_kp = recent_obs[-1]["kp"] if recent_obs else (series[0]["kp"] if series else None)
    max_24h_kp = max((e["kp"] for e in recent_obs), default=current_kp)
    max_forecast_kp = max((e["kp"] for e in predicted_only), default=current_kp)
    scale, lbl_sl, lbl_en = _kp_to_noaa_scale(current_kp)

    return {
        "ok": True,
        "current_kp": round(float(current_kp), 2) if current_kp is not None else None,
        "max_24h_kp": round(float(max_24h_kp), 2) if max_24h_kp is not None else None,
        "max_forecast_kp": round(float(max_forecast_kp), 2) if max_forecast_kp is not None else None,
        "noaa_scale": scale,
        "status_label_sl": lbl_sl,
        "status_label_en": lbl_en,
        "series": series,
        "error": None,
    }


def _coerce_date(val: str | date | datetime) -> date:
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val).strip()[:10])


def fetch_field_weather(
    lat: float,
    lon: float,
    target_date: str | date | datetime,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Fetch daily + hourly local field weather from Open-Meteo (free, no API key)."""
    try:
        dt = _coerce_date(target_date)
    except Exception:
        dt = datetime.now(timezone.utc).date()

    today = datetime.now(timezone.utc).date()
    delta_days = (dt - today).days
    if delta_days < -2 or delta_days > 14:
        return {
            "ok": False,
            "reason": "out_of_range",
            "target_date": dt.isoformat(),
            "temp_min_c": None,
            "temp_max_c": None,
            "precip_mm": None,
            "wind_max_kmh": None,
            "cloud_cover_pct": None,
            "hourly": [],
        }

    params = {
        "latitude": round(float(lat), 5),
        "longitude": round(float(lon), 5),
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max,cloud_cover_mean",
        "hourly": "temperature_2m,precipitation,wind_speed_10m,cloud_cover",
        "start_date": dt.isoformat(),
        "end_date": dt.isoformat(),
        "timezone": "auto",
    }
    try:
        resp = requests.get(
            OPEN_METEO_FORECAST_URL,
            params=params,
            headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        return {
            "ok": False,
            "reason": "network_error",
            "error": str(exc),
            "target_date": dt.isoformat(),
            "temp_min_c": None,
            "temp_max_c": None,
            "precip_mm": None,
            "wind_max_kmh": None,
            "cloud_cover_pct": None,
            "hourly": [],
        }

    daily = payload.get("daily") or {}
    hourly_raw = payload.get("hourly") or {}

    def _first_float(d: dict[str, Any], key: str) -> float | None:
        arr = d.get(key)
        if isinstance(arr, list) and arr and arr[0] is not None:
            try:
                v = float(arr[0])
                return round(v, 1) if math.isfinite(v) else None
            except (TypeError, ValueError):
                return None
        return None

    t_max = _first_float(daily, "temperature_2m_max")
    t_min = _first_float(daily, "temperature_2m_min")
    precip = _first_float(daily, "precipitation_sum")
    wind_max = _first_float(daily, "wind_speed_10m_max")
    cloud_mean = _first_float(daily, "cloud_cover_mean")

    # Build compact hourly summary (up to 24 rows)
    h_times = hourly_raw.get("time") or []
    h_temp = hourly_raw.get("temperature_2m") or []
    h_prec = hourly_raw.get("precipitation") or []
    h_wind = hourly_raw.get("wind_speed_10m") or []
    h_cloud = hourly_raw.get("cloud_cover") or []
    hourly: list[dict[str, Any]] = []
    for i in range(min(len(h_times), 24)):
        hourly.append(
            {
                "time": str(h_times[i])[-5:],
                "temp_c": float(h_temp[i]) if i < len(h_temp) and h_temp[i] is not None else None,
                "precip_mm": float(h_prec[i]) if i < len(h_prec) and h_prec[i] is not None else None,
                "wind_kmh": float(h_wind[i]) if i < len(h_wind) and h_wind[i] is not None else None,
                "cloud_pct": float(h_cloud[i]) if i < len(h_cloud) and h_cloud[i] is not None else None,
            }
        )

    if precip is None and hourly:
        valid_p = [h["precip_mm"] for h in hourly if h["precip_mm"] is not None]
        if valid_p:
            precip = round(sum(valid_p), 1)
    if cloud_mean is None and hourly:
        valid_c = [h["cloud_pct"] for h in hourly if h["cloud_pct"] is not None]
        if valid_c:
            cloud_mean = round(sum(valid_c) / len(valid_c), 1)

    return {
        "ok": True,
        "reason": None,
        "target_date": dt.isoformat(),
        "temp_min_c": t_min,
        "temp_max_c": t_max,
        "precip_mm": precip,
        "wind_max_kmh": wind_max,
        "cloud_cover_pct": cloud_mean,
        "hourly": hourly,
    }


def compute_geodetic_readiness(
    *,
    nearest_signal_km: float | None = None,
    mean_pdop: float | None = None,
    svf_pct: float | None = None,
    kp_index: float | None = None,
    precip_mm: float | None = None,
    wind_kmh: float | None = None,
    in_slovenia_coverage: bool = True,
    target_date: str | date | datetime | None = None,
) -> dict[str, Any]:
    """Compute transparent *a priori* GNSS planning accuracy estimates and Go/No-Go readiness."""
    d_km = float(nearest_signal_km) if (nearest_signal_km is not None and math.isfinite(nearest_signal_km)) else 15.0
    d_km = max(0.0, d_km)

    dt_iso: str | None = None
    if target_date is not None:
        try:
            dt_iso = _coerce_date(target_date).isoformat()
        except Exception:
            dt_iso = str(target_date).strip()[:10] or None

    canon_precip: float | None = None
    if precip_mm is not None:
        try:
            _p_f = float(precip_mm)
            if math.isfinite(_p_f):
                canon_precip = round(_p_f, 1)
        except (TypeError, ValueError):
            canon_precip = None

    # DOP scaling factor (nominal PDOP = 2.0 -> 1.0x)
    if mean_pdop is not None and math.isfinite(mean_pdop) and mean_pdop > 0:
        dop_factor = max(0.85, min(3.0, float(mean_pdop) / 2.0))
    else:
        dop_factor = 1.0

    # Ionospheric Kp scaling factor
    if kp_index is None or not math.isfinite(kp_index):
        kp_factor = 1.0
    elif kp_index < 4.0:
        kp_factor = 1.0
    elif kp_index < 5.0:
        kp_factor = 1.25
    elif kp_index < 6.0:
        kp_factor = 1.65
    elif kp_index < 7.0:
        kp_factor = 2.2
    else:
        kp_factor = 3.0

    # Sky View Factor scaling for static occupation duration
    if svf_pct is None or not math.isfinite(svf_pct):
        svf_factor = 1.0
    elif svf_pct >= 80.0:
        svf_factor = 1.0
    elif svf_pct >= 60.0:
        svf_factor = 1.3
    elif svf_pct >= 50.0:
        svf_factor = 1.7
    else:
        svf_factor = 2.3

    # A priori single-baseline RTK estimate
    sigma_hz_single_mm = round((8.0 + 1.0 * d_km) * dop_factor * kp_factor, 1)
    sigma_v_single_mm = round((15.0 + 1.5 * d_km) * dop_factor * kp_factor, 1)

    # A priori VRS / Network-RTK (SIGNAL) estimate (reduced distance scaling inside Slovenia)
    d_vrs = min(15.0, 0.5 * d_km) if in_slovenia_coverage else min(35.0, 0.75 * d_km)
    sigma_hz_vrs_mm = round((8.0 + 1.0 * d_vrs) * dop_factor * kp_factor, 1)
    sigma_v_vrs_mm = round((15.0 + 1.5 * d_vrs) * dop_factor * kp_factor, 1)

    # Recommended minimum static GNSS occupation (minutes)
    min_static_min = int(round(max(15.0, (20.0 + 1.5 * d_km) * svf_factor * kp_factor)))

    # Go / No-Go evaluation
    reasons_sl: list[str] = []
    reasons_en: list[str] = []
    nogo_flags = 0
    caution_flags = 0
    kp_nogo = False
    geom_nogo = False
    weather_nogo = False

    if kp_index is not None and math.isfinite(kp_index):
        if kp_index >= 6.0:
            nogo_flags += 1
            kp_nogo = True
            reasons_sl.append(f"Močna geomagnetna nevihta (Kp = {kp_index:.1f} ≥ 6): močne ionosferske motnje za RTK/GNSS.")
            reasons_en.append(f"Strong geomagnetic storm (Kp = {kp_index:.1f} ≥ 6): severe ionospheric disturbance for RTK/GNSS.")
        elif kp_index >= 5.0:
            caution_flags += 1
            reasons_sl.append(f"Geomagnetna nevihta G1 (Kp = {kp_index:.1f} ≥ 5): možna počasnejša fiksacija RTK faze.")
            reasons_en.append(f"Minor geomagnetic storm G1 (Kp = {kp_index:.1f} ≥ 5): slower RTK ambiguity fixing possible.")
        elif kp_index >= 4.0:
            caution_flags += 1
            reasons_sl.append(
                f"Povišana ionosferska aktivnost (Kp = {kp_index:.1f}): preverite kakovost fiksacije (RTK Fix) in ostanke opazovanj na terenu."
            )
            reasons_en.append(f"Unsettled ionosphere (Kp = {kp_index:.1f}): monitor RTK residuals in the field.")

    if svf_pct is not None and math.isfinite(svf_pct):
        if svf_pct < 50.0:
            nogo_flags += 1
            geom_nogo = True
            reasons_sl.append(f"Zelo močno zastiranje neba (SVF = {svf_pct:.1f} % < 50 %): priporočen tahimetrični ekscenter.")
            reasons_en.append(f"Severe sky obstruction (SVF = {svf_pct:.1f}% < 50%): eccentric total-station tie-in recommended.")
        elif svf_pct < 70.0:
            caution_flags += 1
            reasons_sl.append(f"Zmerno zastiranje neba (SVF = {svf_pct:.1f} %): daljša inicializacija RTK ali statična seja.")
            reasons_en.append(f"Moderate sky obstruction (SVF = {svf_pct:.1f}%): longer RTK initialization or static session advised.")

    if mean_pdop is not None and math.isfinite(mean_pdop):
        if mean_pdop > 6.0:
            nogo_flags += 1
            geom_nogo = True
            reasons_sl.append(f"Slaba satelitska geometrija (PDOP = {mean_pdop:.2f} > 6,0).")
            reasons_en.append(f"Poor satellite geometry (PDOP = {mean_pdop:.2f} > 6.0).")
        elif mean_pdop > 3.5:
            caution_flags += 1
            reasons_sl.append(f"Povišan povprečni PDOP ({mean_pdop:.2f} > 3,5): izberite optimalno časovno okno.")
            reasons_en.append(f"Elevated mean PDOP ({mean_pdop:.2f} > 3.5): choose an optimal observation window.")

    if canon_precip is not None:
        if canon_precip > 15.0:
            nogo_flags += 1
            weather_nogo = True
            reasons_sl.append(f"Močne padavine ({canon_precip:.1f} mm/dan) otežujejo terensko izmero.")
            reasons_en.append(f"Heavy precipitation ({canon_precip:.1f} mm/day) impedes field surveying.")
        elif canon_precip > 5.0:
            caution_flags += 1
            reasons_sl.append(f"Napovedane padavine ({canon_precip:.1f} mm/dan): zaščitite opremo.")
            reasons_en.append(f"Forecast rain ({canon_precip:.1f} mm/day): protect field equipment.")

    if wind_kmh is not None and math.isfinite(wind_kmh) and wind_kmh > 35.0:
        caution_flags += 1
        reasons_sl.append(f"Močan veter ({wind_kmh:.0f} km/h): pazite na stabilnost stativa/grezila.")
        reasons_en.append(f"Strong wind ({wind_kmh:.0f} km/h): ensure tripod/pole stability.")

    if not in_slovenia_coverage:
        caution_flags += 1
        reasons_sl.append(f"Lokacija je izven neposrednega pokritja mreže SIGNAL ({d_km:.1f} km > 80 km).")
        reasons_en.append(f"Location is outside direct Slovenian SIGNAL coverage ({d_km:.1f} km > 80 km).")

    today_iso = date.today().isoformat()
    if dt_iso:
        pref_sl = f"Današnji pogoji ({dt_iso})" if dt_iso == today_iso else f"Pogoji za {dt_iso}"
        pref_en = f"Today's conditions ({dt_iso})" if dt_iso == today_iso else f"Conditions for {dt_iso}"
    else:
        pref_sl = "Terenski pogoji"
        pref_en = "Field conditions"

    if nogo_flags > 0 or (kp_index is not None and kp_index >= 5.0 and caution_flags >= 2):
        status = "NO_GO"
        if weather_nogo and not geom_nogo and not kp_nogo and canon_precip is not None:
            banner_sl = f"🔴 {pref_sl}: ODSVETOVANO zaradi padavin ({canon_precip:.1f} mm/dan)"
            banner_en = f"🔴 {pref_en}: NOT RECOMMENDED due to heavy rain ({canon_precip:.1f} mm/day)"
        elif kp_nogo and not geom_nogo and kp_index is not None:
            banner_sl = f"🔴 {pref_sl}: ODSVETOVANO zaradi geomagnetne nevihte (Kp = {kp_index:.1f})"
            banner_en = f"🔴 {pref_en}: NOT RECOMMENDED due to geomagnetic storm (Kp = {kp_index:.1f})"
        else:
            banner_sl = f"🔴 {pref_sl}: ODSVETOVANO (visoko tveganje za GNSS izmero)"
            banner_en = f"🔴 {pref_en}: NOT RECOMMENDED (high GNSS survey risk)"
    elif caution_flags > 0:
        status = "CAUTION"
        banner_sl = f"🟡 {pref_sl}: POGOJNI POGOJI (potrebna previdnost)"
        banner_en = f"🟡 {pref_en}: CAUTION (conditional survey quality)"
    else:
        status = "GO"
        banner_sl = f"🟢 {pref_sl}: OPTIMALNI POGOJI ZA IZMERO"
        banner_en = f"🟢 {pref_en}: OPTIMAL SURVEY CONDITIONS"
        reasons_sl.append("Ionosfera, geometrija in lokalni pogoji so ugodni za zanesljivo RTK/VRS ali statično GNSS izmero.")
        reasons_en.append("Ionosphere, geometry, and local conditions are favorable for reliable RTK/VRS or static GNSS surveying.")

    return {
        "status": status,
        "banner_sl": banner_sl,
        "banner_en": banner_en,
        "reasons_sl": reasons_sl,
        "reasons_en": reasons_en,
        "sigma_hz_single_mm": sigma_hz_single_mm,
        "sigma_v_single_mm": sigma_v_single_mm,
        "sigma_hz_vrs_mm": sigma_hz_vrs_mm,
        "sigma_v_vrs_mm": sigma_v_vrs_mm,
        "min_static_min": min_static_min,
        "nearest_signal_km": round(d_km, 2),
        "in_slovenia_coverage": bool(in_slovenia_coverage),
        "dop_factor": round(dop_factor, 2),
        "kp_factor": round(kp_factor, 2),
        "svf_factor": round(svf_factor, 2),
        "precip_mm": canon_precip,
        "target_date": dt_iso,
        "is_a_priori_estimate": True,
    }


def build_field_conditions_bundle(
    *,
    lat: float,
    lon: float,
    target_date: str | date | datetime,
    mean_pdop: float | None = None,
    svf_pct: float | None = None,
    noaa_data: dict[str, Any] | None = None,
    weather_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble SIGNAL proximity, NOAA Kp, Open-Meteo weather, and Go/No-Go readiness into one dict."""
    signal_info = find_nearest_signal_stations(lat, lon, n=3)
    need_noaa = not isinstance(noaa_data, dict)
    need_wx = not isinstance(weather_data, dict)
    if need_noaa and need_wx:
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            fut_noaa = ex.submit(fetch_noaa_kp_index)
            fut_wx = ex.submit(fetch_field_weather, lat, lon, target_date)
            noaa_info = fut_noaa.result()
            weather_info = fut_wx.result()
    else:
        noaa_info = noaa_data if isinstance(noaa_data, dict) else fetch_noaa_kp_index()
        weather_info = weather_data if isinstance(weather_data, dict) else fetch_field_weather(lat, lon, target_date)

    kp_val = noaa_info.get("current_kp") if noaa_info.get("ok") else None
    precip_val = weather_info.get("precip_mm") if weather_info.get("ok") else None
    wind_val = weather_info.get("wind_max_kmh") if weather_info.get("ok") else None
    eff_date = weather_info.get("target_date") or target_date

    readiness = compute_geodetic_readiness(
        nearest_signal_km=signal_info["nearest_km"],
        mean_pdop=mean_pdop,
        svf_pct=svf_pct,
        kp_index=kp_val,
        precip_mm=precip_val,
        wind_kmh=wind_val,
        in_slovenia_coverage=signal_info["in_slovenia_coverage"],
        target_date=eff_date,
    )
    return {
        "signal": signal_info,
        "noaa": noaa_info,
        "weather": weather_info,
        "readiness": readiness,
    }


# ---------------------------------------------------------------------------
# 5. Optimal GNSS Survey Window Finder (Top 3 Daily Windows) & RFC 5545 .ics
# ---------------------------------------------------------------------------
def _parse_time_to_min(val: Any, fallback_idx: int, fallback_dt_min: int = 15) -> int:
    if isinstance(val, datetime):
        return int(val.hour) * 60 + int(val.minute)
    s = str(val or "").strip()
    if ":" in s:
        parts = s.split(":")
        try:
            return int(parts[0][-2:]) * 60 + int(parts[1][:2])
        except (TypeError, ValueError):
            pass
    return fallback_idx * fallback_dt_min


def _fmt_min_hhmm(total_min: int) -> str:
    m = int(total_min) % (24 * 60)
    if total_min >= 24 * 60 and m == 0:
        return "24:00"
    return f"{m // 60:02d}:{m % 60:02d}"


def find_optimal_survey_windows(
    times_local: list[Any],
    pdop_arr: list[Any],
    sat_count_arr: list[Any],
    target_date: str | date | datetime,
    *,
    duration_min: int = 60,
    weather_hourly: list[dict[str, Any]] | None = None,
    kp_series: list[dict[str, Any]] | None = None,
    top_n: int = 3,
) -> dict[str, Any]:
    """Find Top N non-overlapping optimal GNSS survey windows combining PDOP, satellites, weather & Kp."""
    try:
        dt_obj = _coerce_date(target_date)
    except Exception:
        dt_obj = datetime.now(timezone.utc).date()
    date_iso = dt_obj.isoformat()

    n = min(len(times_local or []), len(pdop_arr or []), len(sat_count_arr or []))
    if n == 0:
        return {
            "ok": False,
            "target_date": date_iso,
            "duration_min": int(duration_min),
            "windows": [],
            "avoid_intervals": [],
            "avoid_intervals_en": [],
        }

    mins = [_parse_time_to_min(times_local[i], i) for i in range(n)]
    diffs = [mins[i + 1] - mins[i] for i in range(n - 1) if (mins[i + 1] - mins[i]) > 0]
    dt_min = int(round(sorted(diffs)[len(diffs) // 2])) if diffs else 15
    dt_min = max(1, dt_min)
    k = max(1, min(n, int(round(float(duration_min) / float(dt_min)))))

    pdops: list[float] = []
    sats: list[int] = []
    for i in range(n):
        try:
            pv = float(pdop_arr[i])
            pdops.append(pv if math.isfinite(pv) and pv > 0.0 else float("inf"))
        except (TypeError, ValueError):
            pdops.append(float("inf"))
        try:
            sv = int(round(float(sat_count_arr[i])))
            sats.append(max(0, sv))
        except (TypeError, ValueError):
            sats.append(0)

    # Index optional hourly weather by hour [0..23]
    wx_by_hour: dict[int, dict[str, Any]] = {}
    for wrow in weather_hourly or []:
        if not isinstance(wrow, dict):
            continue
        ts = str(wrow.get("time") or "")
        if ":" in ts:
            try:
                hr = int(ts.split(":")[0][-2:])
                wx_by_hour[hr] = wrow
            except ValueError:
                pass

    # Index optional Kp forecast by (date_iso, 3h-bin) or average fallback for same date
    kp_by_date_hr: dict[tuple[str, int], float] = {}
    kp_for_date: list[float] = []
    for krow in kp_series or []:
        if not isinstance(krow, dict):
            continue
        tu = str(krow.get("time_utc") or "")
        kv = krow.get("kp")
        if len(tu) >= 13 and kv is not None:
            try:
                kf = float(kv)
                if not math.isfinite(kf):
                    continue
                d_part = tu[:10]
                h_part = int(tu[11:13])
                kp_by_date_hr[(d_part, h_part // 3)] = kf
                if d_part == date_iso:
                    kp_for_date.append(kf)
            except (TypeError, ValueError):
                pass
    kp_date_fallback = max(kp_for_date) if kp_for_date else None

    # Evaluate every sliding window [i, i + k)
    candidates: list[dict[str, Any]] = []
    for i in range(0, n - k + 1):
        sl_p = pdops[i : i + k]
        sl_s = sats[i : i + k]
        valid_p = [p for p in sl_p if math.isfinite(p) and p <= 50.0]
        outage_ep = sum(1 for p, s in zip(sl_p, sl_s) if (s < 4) or (not math.isfinite(p)) or (p > 20.0))

        mean_pdop = round(sum(valid_p) / len(valid_p), 2) if valid_p else 99.9
        max_pdop = round(max(valid_p), 2) if valid_p else 99.9
        min_sats = int(min(sl_s))
        mean_sats = round(sum(sl_s) / len(sl_s), 1)

        start_m = mins[i]
        end_m = start_m + k * dt_min
        hrs_covered = sorted({(m // 60) % 24 for m in range(start_m, max(start_m + 1, end_m), max(1, dt_min))})

        precip_vals = [float(wx_by_hour[h]["precip_mm"]) for h in hrs_covered if h in wx_by_hour and wx_by_hour[h].get("precip_mm") is not None]
        wind_vals = [float(wx_by_hour[h]["wind_kmh"]) for h in hrs_covered if h in wx_by_hour and wx_by_hour[h].get("wind_kmh") is not None]
        temp_vals = [float(wx_by_hour[h]["temp_c"]) for h in hrs_covered if h in wx_by_hour and wx_by_hour[h].get("temp_c") is not None]
        precip_mm = round(sum(precip_vals), 1) if precip_vals else None
        wind_kmh = round(max(wind_vals), 1) if wind_vals else None
        temp_c = round(sum(temp_vals) / len(temp_vals), 1) if temp_vals else None

        kp_matches = [kp_by_date_hr[(date_iso, h // 3)] for h in hrs_covered if (date_iso, h // 3) in kp_by_date_hr]
        kp_val = round(max(kp_matches), 1) if kp_matches else (round(kp_date_fallback, 1) if kp_date_fallback is not None else None)

        # Transparent composite geodetic score (0–100)
        score = 100.0
        if outage_ep > 0:
            score -= 25.0 + 45.0 * (float(outage_ep) / float(k))
        if mean_pdop > 1.5:
            score -= min(45.0, (mean_pdop - 1.5) * 10.5)
        if max_pdop > 2.5:
            score -= min(25.0, (max_pdop - 2.5) * 6.0)
        if min_sats < 8:
            score -= min(30.0, (8 - min_sats) * 5.0)
        if precip_mm is not None and precip_mm > 0.2:
            score -= min(22.0, 6.0 + precip_mm * 3.0)
        if wind_kmh is not None and wind_kmh > 30.0:
            score -= min(10.0, (wind_kmh - 30.0) * 0.4)
        if kp_val is not None:
            if kp_val >= 5.0:
                score -= min(25.0, (kp_val - 4.0) * 8.0)
            elif kp_val >= 4.0:
                score -= 6.0

        score_int = int(round(max(0.0, min(100.0, score))))
        if score_int >= 80 and outage_ep == 0:
            rating_sl, rating_en = "🟢 Odlično", "🟢 Excellent"
        elif score_int >= 60 and outage_ep == 0:
            rating_sl, rating_en = "🟡 Dobro / sprejemljivo", "🟡 Good / Acceptable"
        else:
            rating_sl, rating_en = "🟠 Pogojno", "🟠 Conditional"

        candidates.append(
            {
                "start_idx": i,
                "end_idx": i + k - 1,
                "start_min": start_m,
                "end_min": end_m,
                "start_time": _fmt_min_hhmm(start_m),
                "end_time": _fmt_min_hhmm(end_m),
                "target_date": date_iso,
                "duration_min": k * dt_min,
                "mean_pdop": mean_pdop,
                "max_pdop": max_pdop,
                "min_sats": min_sats,
                "mean_sats": mean_sats,
                "outage_epochs": int(outage_ep),
                "precip_mm": precip_mm,
                "wind_kmh": wind_kmh,
                "temp_c": temp_c,
                "kp_val": kp_val,
                "score_0_100": score_int,
                "rating_sl": rating_sl,
                "rating_en": rating_en,
            }
        )

    # Greedy selection of Top N non-overlapping windows with >= 15 min separation
    sep_min = 15
    candidates.sort(key=lambda w: (-w["score_0_100"], w["outage_epochs"], w["mean_pdop"], w["start_min"]))
    selected: list[dict[str, Any]] = []
    for cand in candidates:
        if len(selected) >= max(1, int(top_n)):
            break
        overlaps = any(
            not (cand["end_min"] + sep_min <= ex["start_min"] or cand["start_min"] >= ex["end_min"] + sep_min)
            for ex in selected
        )
        if not overlaps:
            w_copy = dict(cand)
            w_copy["rank"] = len(selected) + 1
            selected.append(w_copy)

    # Extract contiguous avoid_intervals where sats < 4 OR pdop > 5.0
    avoid_sl: list[str] = []
    avoid_en: list[str] = []
    run_s: int | None = None
    run_has_outage = False
    for i in range(n):
        is_bad = (sats[i] < 4) or (not math.isfinite(pdops[i])) or (pdops[i] > 5.0)
        if is_bad:
            if run_s is None:
                run_s = i
                run_has_outage = sats[i] < 4
            elif sats[i] < 4:
                run_has_outage = True
        else:
            if run_s is not None:
                s_lbl = _fmt_min_hhmm(mins[run_s])
                e_lbl = _fmt_min_hhmm(mins[i - 1] + dt_min)
                avoid_sl.append(f"{s_lbl}–{e_lbl} ({'< 4 sat.' if run_has_outage else 'PDOP > 5'})")
                avoid_en.append(f"{s_lbl}–{e_lbl} ({'< 4 sats' if run_has_outage else 'PDOP > 5'})")
                run_s = None
                run_has_outage = False
    if run_s is not None:
        s_lbl = _fmt_min_hhmm(mins[run_s])
        e_lbl = _fmt_min_hhmm(mins[n - 1] + dt_min)
        avoid_sl.append(f"{s_lbl}–{e_lbl} ({'< 4 sat.' if run_has_outage else 'PDOP > 5'})")
        avoid_en.append(f"{s_lbl}–{e_lbl} ({'< 4 sats' if run_has_outage else 'PDOP > 5'})")

    return {
        "ok": True,
        "target_date": date_iso,
        "duration_min": k * dt_min,
        "dt_min": dt_min,
        "windows": selected,
        "avoid_intervals": avoid_sl,
        "avoid_intervals_en": avoid_en,
    }


def _ics_escape(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def build_survey_window_ics(
    window: dict[str, Any],
    *,
    station_name: str = "GNSS stojišče",
    lat: float,
    lon: float,
    d96_e: float | None = None,
    d96_n: float | None = None,
    svf_pct: float | None = None,
    nearest_signal: dict[str, Any] | None = None,
    tz_name: str = "Europe/Ljubljana",
) -> bytes:
    """Generate a valid RFC 5545 (.ics) calendar event with UTC timestamps, GEO & 30-min VALARM."""
    from zoneinfo import ZoneInfo

    try:
        tz = timezone.utc if str(tz_name).upper() == "UTC" else ZoneInfo(str(tz_name))
    except Exception:
        tz = timezone.utc

    d_iso = str(window.get("target_date") or datetime.now(timezone.utc).date().isoformat())[:10]
    base_d = _coerce_date(d_iso)
    s_min = int(window.get("start_min", _parse_time_to_min(window.get("start_time", "08:00"), 0)))
    e_min = int(window.get("end_min", s_min + int(window.get("duration_min", 60))))

    dt_start_local = datetime(base_d.year, base_d.month, base_d.day, 0, 0, tzinfo=tz) + timedelta(minutes=s_min)
    dt_end_local = datetime(base_d.year, base_d.month, base_d.day, 0, 0, tzinfo=tz) + timedelta(minutes=e_min)
    dt_start_utc = dt_start_local.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dt_end_utc = dt_end_local.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dt_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    uid = f"geosatplan-{d_iso}-{s_min}-{abs(hash((station_name, round(lat, 5), round(lon, 5)))) % 1000000}@geosatplan"
    pdop_v = window.get("mean_pdop")
    pdop_lbl = f"{float(pdop_v):.2f}" if (pdop_v is not None and math.isfinite(float(pdop_v))) else "N/A"
    summary = f"GNSS izmera – {station_name} (PDOP {pdop_lbl})"

    loc_parts = [f"WGS84 {float(lat):.6f}, {float(lon):.6f}"]
    if d96_e is not None and d96_n is not None:
        loc_parts.append(f"D96/TM E={float(d96_e):.1f} m, N={float(d96_n):.1f} m")
    location_str = " | ".join(loc_parts)

    desc_lines = [
        f"GeoSat Plan — Optimalni GNSS termin (#{window.get('rank', 1)})",
        f"Stojisce: {station_name}",
        f"Termin ({tz_name}): {window.get('start_time', '')} - {window.get('end_time', '')} ({window.get('duration_min', 60)} min)",
        f"Ocena termina: {window.get('score_0_100', '—')}/100",
        f"PDOP: povp. {pdop_lbl} (maks. {window.get('max_pdop', '—')})",
        f"Sateliti: min {window.get('min_sats', '—')} / povp. {window.get('mean_sats', '—')}",
    ]
    if svf_pct is not None and math.isfinite(float(svf_pct)):
        desc_lines.append(f"Odprto nebo (SVF): {float(svf_pct):.1f} %")
    if window.get("precip_mm") is not None:
        desc_lines.append(f"Vreme: padavine {window['precip_mm']} mm, veter {window.get('wind_kmh', '—')} km/h")
    if window.get("kp_val") is not None:
        desc_lines.append(f"Ionosfera (Kp): {window['kp_val']}")
    if isinstance(nearest_signal, dict) and nearest_signal.get("name"):
        desc_lines.append(f"Najblizja postaja SIGNAL: {nearest_signal['name']} ({nearest_signal.get('distance_km', '—')} km)")
    desc_lines.append(f"Navigacija (Google Maps): https://maps.google.com/?q={float(lat):.6f},{float(lon):.6f}")

    ics_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//GeoSat Plan//GNSS Mission Planner//SL",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{dt_stamp}",
        f"DTSTART:{dt_start_utc}",
        f"DTEND:{dt_end_utc}",
        f"SUMMARY:{_ics_escape(summary)}",
        f"LOCATION:{_ics_escape(location_str)}",
        f"GEO:{float(lat):.6f};{float(lon):.6f}",
        f"DESCRIPTION:{_ics_escape(chr(10).join(desc_lines))}",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "DESCRIPTION:Opomnik za zacetek GNSS izmere (GeoSat Plan)",
        "TRIGGER:-PT30M",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return ("\r\n".join(ics_lines) + "\r\n").encode("utf-8")

