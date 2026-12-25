"""RINEX 2/3/4 Observation vs. Predicted GNSS Visibility Validation Engine.

Pure-Python, memory-safe module (NumPy + pyproj + sgp4 + gnss_ephemerides) providing:
1. Streaming RINEX 2.xx / 3.xx / 4.xx observation parser (supports .obs, .rnx, .20o-.29o, .gz, .zip)
   with automatic high-rate decimation (up to max_epochs), ECEF -> WGS84 / D96/TM conversion,
   and per-satellite SNR (C/N0) extraction.
2. Automatic historical orbit computation via official multi-GNSS SP3 files (CODE/GFZ/ESOC/IGS
   through gnss_ephemerides.py) using 9th-order Lagrange polynomial interpolation, with clean
   SGP4 CelesTrak TLE fallback when SP3 is unavailable.
3. Comprehensive prediction-vs-RINEX validation engine computing confusion matrix (TP/TN/FP/FN),
   accuracy/precision/recall/F1 overall & per constellation, satellite-count RMSE/MAE/bias,
   predicted vs. actual RINEX PDOP time series, per-PRN breakdown table, and 8-sector azimuthal
   discrepancy profile.
"""

from __future__ import annotations

import gzip
import io
import math
import re
import zipfile
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Sequence

import numpy as np
import pandas as pd

from geodezija_crs import CRS_D96TM, EPSG_WGS84, transform_coords

__all__ = [
    "CONST_PREFIX_TO_NAME",
    "CONST_NAME_TO_PREFIX",
    "ecef_to_geodetic_wgs84",
    "geodetic_to_ecef_wgs84",
    "parse_rinex_obs",
    "parse_sp3_bytes",
    "interpolate_sp3_lagrange",
    "compute_orbits_for_rinex_epochs",
    "compare_prediction_with_rinex",
]

CONST_PREFIX_TO_NAME: dict[str, str] = {
    "G": "GPS",
    "R": "GLONASS",
    "E": "Galileo",
    "C": "BeiDou",
}
CONST_NAME_TO_PREFIX: dict[str, str] = {v: k for k, v in CONST_PREFIX_TO_NAME.items()}

# WGS84 ellipsoid constants
_WGS84_A = 6378137.0
_WGS84_F = 1.0 / 298.257223563
_WGS84_E2 = _WGS84_F * (2.0 - _WGS84_F)


# ---------------------------------------------------------------------------
# 1. Geodetic / ECEF Coordinate Conversions
# ---------------------------------------------------------------------------
def ecef_to_geodetic_wgs84(x_m: float, y_m: float, z_m: float) -> tuple[float, float, float]:
    """Convert ECEF (X, Y, Z) in meters to WGS84 (lat_deg, lon_deg, h_ell_m) using Bowring's iterative method."""
    x, y, z = float(x_m), float(y_m), float(z_m)
    r = math.hypot(x, y)
    if r < 1e-6 and abs(z) < 1e-6:
        return (0.0, 0.0, 0.0)
    lon = math.atan2(y, x)
    lat = math.atan2(z, r * (1.0 - _WGS84_E2))
    for _ in range(8):
        sin_lat = math.sin(lat)
        n_val = _WGS84_A / math.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
        h = r / max(1e-12, math.cos(lat)) - n_val if abs(math.cos(lat)) > 1e-10 else abs(z) / max(1e-12, abs(sin_lat)) - n_val * (1.0 - _WGS84_E2)
        lat_new = math.atan2(z, r * (1.0 - _WGS84_E2 * n_val / max(1e-6, n_val + h)))
        if abs(lat_new - lat) < 1e-13:
            lat = lat_new
            break
        lat = lat_new
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    n_val = _WGS84_A / math.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
    if abs(cos_lat) > 1e-10:
        h = r / cos_lat - n_val
    else:
        h = abs(z) / max(1e-12, abs(sin_lat)) - n_val * (1.0 - _WGS84_E2)
    return (math.degrees(lat), math.degrees(lon), float(h))


def geodetic_to_ecef_wgs84(lat_deg: float, lon_deg: float, h_ell_m: float) -> np.ndarray:
    """Convert WGS84 (lat_deg, lon_deg, h_ell_m) to ECEF [X, Y, Z] in meters."""
    lat = math.radians(float(lat_deg))
    lon = math.radians(float(lon_deg))
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    n_val = _WGS84_A / math.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
    x = (n_val + float(h_ell_m)) * cos_lat * math.cos(lon)
    y = (n_val + float(h_ell_m)) * cos_lat * math.sin(lon)
    z = (n_val * (1.0 - _WGS84_E2) + float(h_ell_m)) * sin_lat
    return np.array([x, y, z], dtype=np.float64)


def _ecef_to_enu_matrix(lat_deg: float, lon_deg: float) -> np.ndarray:
    lat = math.radians(float(lat_deg))
    lon = math.radians(float(lon_deg))
    sl, cl = math.sin(lat), math.cos(lat)
    so, co = math.sin(lon), math.cos(lon)
    return np.array(
        [
            [-so, co, 0.0],
            [-sl * co, -sl * so, cl],
            [cl * co, cl * so, sl],
        ],
        dtype=np.float64,
    )


# ---------------------------------------------------------------------------
# 2. Decompression & Streaming RINEX 2/3/4 Observation Parser
# ---------------------------------------------------------------------------
def _unwrap_rinex_bytes(file_bytes: bytes, filename: str) -> tuple[bytes, str]:
    """Transparently decompress .gz or .zip (extracting first RINEX obs file inside)."""
    fname = str(filename or "observation.obs").strip()
    low = fname.lower()
    raw = bytes(file_bytes)

    if low.endswith(".zip") or raw[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            members = [
                m
                for m in zf.namelist()
                if not m.endswith("/") and "__MACOSX" not in m and not m.rsplit("/", 1)[-1].startswith(".")
            ]
            if not members:
                raise ValueError("ZIP arhiv ne vsebuje nobene RINEX datoteke.")
            # Prefer obvious RINEX observation filenames (.obs, .rnx, .??o)
            obs_re = re.compile(r"\.(obs|rnx|\d\do|o)(\.gz)?$", re.IGNORECASE)
            chosen = next((m for m in members if obs_re.search(m)), members[0])
            inner_bytes = zf.read(chosen)
            return _unwrap_rinex_bytes(inner_bytes, chosen.rsplit("/", 1)[-1])

    if low.endswith(".gz") or raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
            if low.endswith(".gz"):
                fname = fname[:-3]
        except Exception as exc:
            raise ValueError(f"Napaka pri razpakiranju .gz datoteke: {exc}") from exc

    return raw, fname


def _pick_preferred_snr_index(obs_types: list[str]) -> list[int]:
    """Return ordered list of C/N0 (S*) column indices (S1C > S1X > S1W > S1P > S2I > S1L / S1 > S2 > any S*)."""
    if not obs_types:
        return []
    preferred_prefixes = ("S1C", "S1X", "S1W", "S1P", "S2I", "S1L", "S1", "S2", "S2X", "S1D")
    picked: list[int] = []
    for pref in preferred_prefixes:
        for i, code in enumerate(obs_types):
            if code.upper() == pref and i not in picked:
                picked.append(i)
    for i, code in enumerate(obs_types):
        if code.upper().startswith("S") and i not in picked:
            picked.append(i)
    return picked


_C_LIGHT_MPS = 299_792_458.0

# Carrier frequencies [Hz] by (constellation_char, rinex_band_digit)
_GNSS_BAND_FREQ_HZ: dict[tuple[str, str], float] = {
    ("G", "1"): 1575.42e6,
    ("G", "2"): 1227.60e6,
    ("G", "5"): 1176.45e6,
    ("E", "1"): 1575.42e6,
    ("E", "5"): 1176.45e6,
    ("E", "7"): 1207.14e6,
    ("E", "8"): 1191.795e6,
    ("E", "6"): 1278.75e6,
    ("C", "2"): 1561.098e6,
    ("C", "1"): 1575.42e6,
    ("C", "7"): 1207.14e6,
    ("C", "5"): 1176.45e6,
    ("C", "6"): 1268.52e6,
    ("R", "1"): 1602.0e6,   # Nominal G1
    ("R", "2"): 1246.0e6,   # Nominal G2
    ("R", "3"): 1202.025e6,
}

# Preferred (P1_codes, L1_codes, L2_codes) per constellation for RINEX 3/4
_MP1_PREFS_V3: dict[str, list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]]] = {
    "G": [
        (("C1C", "C1W", "C1X", "C1P", "C1S", "C1L"), ("L1C", "L1W", "L1X", "L1P", "L1S", "L1L"), ("L2W", "L2X", "L2C", "L2S", "L2L", "L2P", "L2D", "L5X", "L5Q", "L5I")),
    ],
    "E": [
        (("C1X", "C1C", "C1B", "C1A", "C1Z"), ("L1X", "L1C", "L1B", "L1A", "L1Z"), ("L5X", "L5Q", "L5I", "L7X", "L7Q", "L7I", "L8X", "L8Q", "L6X")),
    ],
    "C": [
        (("C2I", "C2X", "C2Q"), ("L2I", "L2X", "L2Q"), ("L7I", "L7X", "L7Q", "L6I", "L6X", "L5X", "L5P")),
        (("C1X", "C1P", "C1D"), ("L1X", "L1P", "L1D"), ("L5X", "L5P", "L7I", "L7X", "L6I")),
    ],
    "R": [
        (("C1C", "C1P"), ("L1C", "L1P"), ("L2C", "L2P", "L3X", "L3Q", "L3I")),
    ],
}


def _pick_mp1_triplet_v3(sys_ch: str, obs_types: list[str]) -> tuple[int, int, int, float, float] | None:
    """Select (idx_p1, idx_l1, idx_l2, f1_hz, f2_hz) for RINEX 3/4 constellation or None if single-frequency."""
    if not obs_types or sys_ch not in _MP1_PREFS_V3:
        return None
    idx_map = {code.upper(): i for i, code in enumerate(obs_types)}
    for p1_opts, l1_opts, l2_opts in _MP1_PREFS_V3[sys_ch]:
        i_p1 = next((idx_map[c] for c in p1_opts if c in idx_map), None)
        i_l1 = next((idx_map[c] for c in l1_opts if c in idx_map), None)
        i_l2 = next((idx_map[c] for c in l2_opts if c in idx_map), None)
        if i_p1 is not None and i_l1 is not None and i_l2 is not None:
            b1 = obs_types[i_l1][1:2]
            b2 = obs_types[i_l2][1:2]
            f1 = _GNSS_BAND_FREQ_HZ.get((sys_ch, b1))
            f2 = _GNSS_BAND_FREQ_HZ.get((sys_ch, b2))
            if f1 and f2 and abs(f1 - f2) > 1e6:
                return (i_p1, i_l1, i_l2, f1, f2)
    return None


def _pick_mp1_triplet_v2(obs_types: list[str]) -> tuple[int, int, int] | None:
    """Select (idx_p1, idx_l1, idx_l2) for RINEX 2 or None if single-frequency."""
    if not obs_types:
        return None
    idx_map = {code.upper(): i for i, code in enumerate(obs_types)}
    i_p1 = idx_map.get("C1") if "C1" in idx_map else idx_map.get("P1")
    i_l1 = idx_map.get("L1")
    i_l2 = idx_map.get("L2")
    if i_p1 is not None and i_l1 is not None and i_l2 is not None:
        return (i_p1, i_l1, i_l2)
    return None


def _compute_raw_mp1_m(p1: float, l1_cyc: float, l2_cyc: float, f1_hz: float, f2_hz: float) -> float | None:
    """Compute standard TEQC code-minus-carrier multipath linear combination MP1 [m]."""
    if not (math.isfinite(p1) and math.isfinite(l1_cyc) and math.isfinite(l2_cyc)):
        return None
    if p1 < 1.0e6 or p1 > 5.0e7 or abs(l1_cyc) < 1.0 or abs(l2_cyc) < 1.0:
        return None
    alpha = (f1_hz / f2_hz) ** 2
    if abs(alpha - 1.0) < 1e-6:
        return None
    phi1 = (_C_LIGHT_MPS / f1_hz) * l1_cyc
    phi2 = (_C_LIGHT_MPS / f2_hz) * l2_cyc
    mp1 = p1 - phi1 - (2.0 / (alpha - 1.0)) * (phi1 - phi2)
    return float(mp1) if math.isfinite(mp1) else None


def _detrend_mp1_arcs(
    raw_mp1_by_prn: dict[str, list[tuple[int, datetime, float]]],
    eff_step_s: float = 30.0,
    max_gap_s: float = 60.0,
    slip_jump_m: float = 5.0,
    min_arc_epochs: int = 5,
) -> dict[tuple[int, str], float]:
    """Split per-satellite MP1 time series into continuous arcs and remove per-arc mean ambiguity."""
    eff_gap_s = max(float(max_gap_s), 1.5 * float(eff_step_s))
    detrended: dict[tuple[int, str], float] = {}

    for prn, series in raw_mp1_by_prn.items():
        if len(series) < min_arc_epochs:
            continue
        arcs: list[list[tuple[int, float]]] = []
        cur_arc: list[tuple[int, float]] = [(series[0][0], series[0][2])]
        prev_dt = series[0][1]
        prev_val = series[0][2]

        for ep_i, dt_ep, val in series[1:]:
            dt_gap = (dt_ep - prev_dt).total_seconds()
            if dt_gap > eff_gap_s or dt_gap < 0.0 or abs(val - prev_val) > slip_jump_m:
                if len(cur_arc) >= min_arc_epochs:
                    arcs.append(cur_arc)
                cur_arc = [(ep_i, val)]
            else:
                cur_arc.append((ep_i, val))
            prev_dt = dt_ep
            prev_val = val

        if len(cur_arc) >= min_arc_epochs:
            arcs.append(cur_arc)

        for arc in arcs:
            vals_a = np.asarray([v for _, v in arc], dtype=np.float64)
            mean_a = float(np.mean(vals_a))
            for ep_i, v in arc:
                dv = float(v - mean_a)
                if math.isfinite(dv) and abs(dv) <= 15.0:
                    detrended[(ep_i, prn)] = round(dv, 4)

    return detrended



def _normalize_prn(raw_sat: str, default_sys: str = "G") -> str | None:
    """Normalize a 3-char RINEX satellite ID (e.g. 'G 1', ' 5', 'E07', 'C21') -> 'G01'/'E07'/'C21'."""
    s = raw_sat.strip().upper()
    if not s:
        return None
    if s[0].isalpha():
        sys_ch = s[0]
        num_s = s[1:].strip()
    else:
        sys_ch = default_sys if default_sys in CONST_PREFIX_TO_NAME else "G"
        num_s = s
    if sys_ch not in CONST_PREFIX_TO_NAME:
        return None
    try:
        prn_n = int(num_s)
    except ValueError:
        return None
    if prn_n <= 0 or prn_n > 99:
        return None
    return f"{sys_ch}{prn_n:02d}"


def _parse_float_field(field: str) -> float | None:
    s = field.strip()
    if not s:
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def parse_rinex_obs(
    file_bytes: bytes,
    filename: str = "observation.obs",
    *,
    max_epochs: int = 360,
) -> dict[str, Any]:
    """Parse RINEX 2.xx / 3.xx / 4.xx observation file cleanly with automatic high-rate decimation."""
    raw, eff_name = _unwrap_rinex_bytes(file_bytes, filename)
    low_name = eff_name.lower()

    # Peek first 512 bytes for Hatanaka compact RINEX detection
    head_preview = raw[:512].decode("ascii", errors="ignore").upper()
    if (
        "COMPACT RINEX FORMAT" in head_preview
        or "CRINEX" in head_preview
        or low_name.endswith(".crx")
        or bool(re.search(r"\.\d\dd$", low_name))
    ):
        raise ValueError(
            "Naložena datoteka je v stisnjenem Hatanaka formatu (CRX / .??d). "
            "Prosimo, pretvorite jo v standardni RINEX (.rnx / .obs / .??o) z orodjem CRX2RNX ali RTKCONV in poskusite znova."
        )

    text_stream = io.TextIOWrapper(io.BytesIO(raw), encoding="latin-1", errors="replace")

    header: dict[str, Any] = {
        "filename": eff_name,
        "version": 0.0,
        "file_type": "",
        "sat_system": "M",
        "marker_name": "",
        "receiver_type": "",
        "antenna_type": "",
        "approx_xyz": None,
        "interval_s": None,
        "time_first_obs": None,
        "time_last_obs": None,
    }
    obs_types_v2: list[str] = []
    obs_types_v3: dict[str, list[str]] = {}
    last_v3_sys: str | None = None
    found_end_header = False

    # --- Parse Header ---
    for line in text_stream:
        label = line[60:80].strip().upper()
        content = line[:60]
        if label == "RINEX VERSION / TYPE":
            v_str = content[:9].strip()
            try:
                header["version"] = float(v_str)
            except ValueError:
                header["version"] = 0.0
            header["file_type"] = content[20:21].strip().upper()
            sys_c = content[40:41].strip().upper()
            header["sat_system"] = sys_c if sys_c else "M"
            if header["file_type"] and header["file_type"] not in ("O",):
                raise ValueError(
                    f"Datoteka '{eff_name}' ni RINEX opazovalna datoteka (tip '{header['file_type']}', pričakovan 'O')."
                )
        elif label == "MARKER NAME":
            header["marker_name"] = content.strip()
        elif label == "REC # / TYPE / VERS":
            parts = [content[0:20].strip(), content[20:40].strip(), content[40:60].strip()]
            header["receiver_type"] = " · ".join(p for p in parts[1:] if p) or parts[0]
        elif label == "ANT # / TYPE":
            parts = [content[0:20].strip(), content[20:40].strip()]
            header["antenna_type"] = parts[1] or parts[0]
        elif label == "APPROX POSITION XYZ":
            try:
                xs = [float(content[0:14]), float(content[14:28]), float(content[28:42])]
                if all(math.isfinite(v) for v in xs) and (abs(xs[0]) + abs(xs[1]) + abs(xs[2])) > 1000.0:
                    header["approx_xyz"] = tuple(xs)
            except ValueError:
                pass
        elif label == "INTERVAL":
            val_i = _parse_float_field(content[:12])
            if val_i is not None and val_i > 0:
                header["interval_s"] = float(val_i)
        elif label == "TIME OF FIRST OBS":
            try:
                yr = int(content[0:6])
                mo = int(content[6:12])
                dy = int(content[12:18])
                hr = int(content[18:24])
                mn = int(content[24:30])
                sc = float(content[30:43])
                header["time_first_obs"] = datetime(
                    yr, mo, dy, hr, mn, int(sc), int(round((sc - int(sc)) * 1e6)) % 1_000_000, tzinfo=timezone.utc
                )
            except Exception:
                pass
        elif label == "TIME OF LAST OBS":
            try:
                yr = int(content[0:6])
                mo = int(content[6:12])
                dy = int(content[12:18])
                hr = int(content[18:24])
                mn = int(content[24:30])
                sc = float(content[30:43])
                header["time_last_obs"] = datetime(
                    yr, mo, dy, hr, mn, int(sc), int(round((sc - int(sc)) * 1e6)) % 1_000_000, tzinfo=timezone.utc
                )
            except Exception:
                pass
        elif label == "# / TYPES OF OBSERV":
            toks = content[6:60].split()
            obs_types_v2.extend(toks)
        elif label == "SYS / # / OBS TYPES":
            sys_ch = content[0:1].strip().upper()
            if sys_ch:
                last_v3_sys = sys_ch
                obs_types_v3.setdefault(sys_ch, [])
            if last_v3_sys:
                toks = content[7:60].split()
                obs_types_v3[last_v3_sys].extend(toks)
        elif label == "END OF HEADER":
            found_end_header = True
            break

    if not found_end_header or header["version"] <= 0.0:
        raise ValueError(
            f"Datoteka '{eff_name}' nima veljavne RINEX glave ('RINEX VERSION / TYPE' / 'END OF HEADER')."
        )

    is_v3 = float(header["version"]) >= 3.0
    snr_indices_v2 = _pick_preferred_snr_index(obs_types_v2)
    snr_indices_v3 = {sys_k: _pick_preferred_snr_index(codes) for sys_k, codes in obs_types_v3.items()}
    mp1_triplet_v2 = _pick_mp1_triplet_v2(obs_types_v2)
    mp1_triplets_v3 = {sys_k: _pick_mp1_triplet_v3(sys_k, codes) for sys_k, codes in obs_types_v3.items()}
    default_sys = header["sat_system"] if header["sat_system"] in CONST_PREFIX_TO_NAME else "G"

    # Estimate stride for high-rate files so we stay fast & memory-safe
    stride = 1
    if (
        header["time_first_obs"] is not None
        and header["time_last_obs"] is not None
        and header["interval_s"] is not None
        and header["interval_s"] > 0
    ):
        span_s = max(0.0, (header["time_last_obs"] - header["time_first_obs"]).total_seconds())
        est_epochs = int(span_s / float(header["interval_s"])) + 1
        if est_epochs > max_epochs:
            stride = max(1, int(math.ceil(est_epochs / float(max_epochs))))

    raw_epochs: list[tuple[datetime, set[str], dict[str, float], dict[str, float]]] = []
    epoch_counter = 0

    if is_v3:
        # --- RINEX 3.xx / 4.xx Epoch Loop ---
        while True:
            line = text_stream.readline()
            if not line:
                break
            if not line.startswith(">"):
                continue
            parts = line[1:].split()
            if len(parts) < 8:
                continue
            try:
                yr, mo, dy, hr, mn = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])
                sc = float(parts[5])
                flag = int(parts[6])
                n_sats = int(parts[7])
            except ValueError:
                continue

            if flag > 1:
                # Skip special event / header insertion lines
                for _ in range(max(0, n_sats)):
                    text_stream.readline()
                continue

            keep_ep = (epoch_counter % stride) == 0
            epoch_counter += 1

            if not keep_ep:
                for _ in range(max(0, n_sats)):
                    text_stream.readline()
                continue

            sec_int = int(sc)
            usec = int(round((sc - sec_int) * 1e6))
            dt_ep = datetime(yr, mo, dy, hr, mn, 0, tzinfo=timezone.utc) + timedelta(seconds=sec_int, microseconds=usec)

            obs_sats: set[str] = set()
            ep_snr: dict[str, float] = {}
            ep_mp1: dict[str, float] = {}
            for _ in range(max(0, n_sats)):
                sline = text_stream.readline()
                if not sline:
                    break
                prn = _normalize_prn(sline[:3], default_sys=default_sys)
                if prn is None:
                    continue
                sys_ch = prn[0]
                n_obs_sys = len(obs_types_v3.get(sys_ch, []))
                data_part = sline[3:]
                # Verify at least one non-zero observation value exists
                has_valid_obs = False
                n_fields = max(n_obs_sys, (len(data_part) + 15) // 16)
                for f_i in range(min(n_fields, 40)):
                    seg = data_part[f_i * 16 : f_i * 16 + 14]
                    val = _parse_float_field(seg)
                    if val is not None and abs(val) > 1e-6:
                        has_valid_obs = True
                        break
                if not has_valid_obs:
                    continue
                obs_sats.add(prn)
                for snr_i in snr_indices_v3.get(sys_ch, []):
                    seg = data_part[snr_i * 16 : snr_i * 16 + 14]
                    sv = _parse_float_field(seg)
                    if sv is not None and 5.0 <= sv <= 65.0:
                        ep_snr[prn] = round(sv, 1)
                        break
                trip = mp1_triplets_v3.get(sys_ch)
                if trip is not None:
                    i_p1, i_l1, i_l2, f1_hz, f2_hz = trip
                    v_p1 = _parse_float_field(data_part[i_p1 * 16 : i_p1 * 16 + 14])
                    v_l1 = _parse_float_field(data_part[i_l1 * 16 : i_l1 * 16 + 14])
                    v_l2 = _parse_float_field(data_part[i_l2 * 16 : i_l2 * 16 + 14])
                    if v_p1 is not None and v_l1 is not None and v_l2 is not None:
                        mp_raw = _compute_raw_mp1_m(v_p1, v_l1, v_l2, f1_hz, f2_hz)
                        if mp_raw is not None:
                            ep_mp1[prn] = mp_raw

            raw_epochs.append((dt_ep, obs_sats, ep_snr, ep_mp1))
    else:
        # --- RINEX 2.xx Epoch Loop ---
        n_obs_v2 = max(1, len(obs_types_v2))
        lines_per_sat = int(math.ceil(n_obs_v2 / 5.0))
        v2_ep_re = re.compile(r"^\s*(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+(\d{1,2})\s+([\d\.]+)\s+(\d)\s+(\d+)")
        while True:
            line = text_stream.readline()
            if not line:
                break
            m = v2_ep_re.match(line[:33])
            if not m:
                continue
            try:
                yy = int(m.group(1))
                yr = 2000 + yy if yy < 80 else 1900 + yy
                mo, dy, hr, mn = int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
                sc = float(m.group(6))
                flag = int(m.group(7))
                n_sats = int(m.group(8))
            except ValueError:
                continue

            if flag > 1:
                for _ in range(max(0, n_sats)):
                    text_stream.readline()
                continue

            # Collect satellite list (up to 12 per line starting at col 32)
            sat_chunks = line[32:68]
            prn_list: list[str | None] = []
            for k in range(min(12, n_sats)):
                prn_list.append(_normalize_prn(sat_chunks[k * 3 : k * 3 + 3], default_sys=default_sys))
            rem = n_sats - 12
            while rem > 0:
                cont = text_stream.readline()
                if not cont:
                    break
                c_chunk = cont[32:68]
                take = min(12, rem)
                for k in range(take):
                    prn_list.append(_normalize_prn(c_chunk[k * 3 : k * 3 + 3], default_sys=default_sys))
                rem -= take

            keep_ep = (epoch_counter % stride) == 0
            epoch_counter += 1

            if not keep_ep:
                for _ in range(n_sats * lines_per_sat):
                    text_stream.readline()
                continue

            sec_int = int(sc)
            usec = int(round((sc - sec_int) * 1e6))
            dt_ep = datetime(yr, mo, dy, hr, mn, 0, tzinfo=timezone.utc) + timedelta(seconds=sec_int, microseconds=usec)

            obs_sats = set()
            ep_snr = {}
            ep_mp1 = {}
            for prn in prn_list:
                sat_lines = [text_stream.readline() for _ in range(lines_per_sat)]
                if prn is None:
                    continue
                vals: list[float | None] = []
                for sl in sat_lines:
                    for col_i in range(5):
                        if len(vals) >= n_obs_v2:
                            break
                        vals.append(_parse_float_field(sl[col_i * 16 : col_i * 16 + 14]))
                if not any(v is not None and abs(v) > 1e-6 for v in vals):
                    continue
                obs_sats.add(prn)
                for snr_i in snr_indices_v2:
                    if snr_i < len(vals) and vals[snr_i] is not None and 5.0 <= float(vals[snr_i]) <= 65.0:
                        ep_snr[prn] = round(float(vals[snr_i]), 1)
                        break
                if mp1_triplet_v2 is not None:
                    i_p1, i_l1, i_l2 = mp1_triplet_v2
                    if max(i_p1, i_l1, i_l2) < len(vals):
                        v_p1, v_l1, v_l2 = vals[i_p1], vals[i_l1], vals[i_l2]
                        if v_p1 is not None and v_l1 is not None and v_l2 is not None:
                            sys_c2 = prn[0]
                            f1_v2 = _GNSS_BAND_FREQ_HZ.get((sys_c2, "1"), 1575.42e6)
                            f2_v2 = _GNSS_BAND_FREQ_HZ.get((sys_c2, "2"), 1227.60e6)
                            mp_raw = _compute_raw_mp1_m(float(v_p1), float(v_l1), float(v_l2), f1_v2, f2_v2)
                            if mp_raw is not None:
                                ep_mp1[prn] = mp_raw

            raw_epochs.append((dt_ep, obs_sats, ep_snr, ep_mp1))

    if not raw_epochs:
        raise ValueError(f"V RINEX datoteki '{eff_name}' ni bilo najdenih veljavnih opazovalnih epoh.")

    # Secondary uniform decimation if header lacked TIME OF LAST OBS / INTERVAL
    if len(raw_epochs) > max_epochs:
        idx_sel = np.linspace(0, len(raw_epochs) - 1, max_epochs).round().astype(int)
        idx_sel = np.unique(idx_sel)
        raw_epochs = [raw_epochs[int(i)] for i in idx_sel]

    epoch_times_utc: list[datetime] = []
    observed_sats_by_epoch: dict[int, set[str]] = {}
    snr_by_sat_epoch: dict[tuple[int, str], float] = {}
    raw_mp1_by_prn: dict[str, list[tuple[int, datetime, float]]] = {}
    unique_sats_set: set[str] = set()
    const_set: set[str] = set()

    for ep_i, (dt_ep, s_set, snr_d, mp1_d) in enumerate(raw_epochs):
        epoch_times_utc.append(dt_ep)
        observed_sats_by_epoch[ep_i] = s_set
        unique_sats_set.update(s_set)
        for prn in s_set:
            if prn[0] in CONST_PREFIX_TO_NAME:
                const_set.add(CONST_PREFIX_TO_NAME[prn[0]])
        for prn, sv in snr_d.items():
            snr_by_sat_epoch[(ep_i, prn)] = sv
        for prn, mv in mp1_d.items():
            raw_mp1_by_prn.setdefault(prn, []).append((ep_i, dt_ep, mv))

    # Compute WGS84 & D96/TM from APPROX POSITION XYZ
    lat_deg: float | None = None
    lon_deg: float | None = None
    h_ell_m: float | None = None
    e_d96: float | None = None
    n_d96: float | None = None
    if header["approx_xyz"] is not None:
        lat_deg, lon_deg, h_ell_m = ecef_to_geodetic_wgs84(*header["approx_xyz"])
        try:
            e_d96, n_d96 = transform_coords(lon_deg, lat_deg, EPSG_WGS84, CRS_D96TM)
        except Exception:
            e_d96, n_d96 = None, None

    t_start_utc = epoch_times_utc[0]
    t_end_utc = epoch_times_utc[-1]
    duration_min = round(max(0.0, (t_end_utc - t_start_utc).total_seconds() / 60.0), 1)
    if len(epoch_times_utc) >= 2:
        diffs_s = [
            (epoch_times_utc[i + 1] - epoch_times_utc[i]).total_seconds()
            for i in range(len(epoch_times_utc) - 1)
            if (epoch_times_utc[i + 1] - epoch_times_utc[i]).total_seconds() > 0
        ]
        eff_step_s = float(np.median(diffs_s)) if diffs_s else float(header["interval_s"] or 30.0)
    else:
        eff_step_s = float(header["interval_s"] or 30.0)

    mp1_by_sat_epoch = _detrend_mp1_arcs(raw_mp1_by_prn, eff_step_s=eff_step_s)
    ordered_consts = [c for c in ("GPS", "GLONASS", "Galileo", "BeiDou") if c in const_set]

    return {
        "header": header,
        "lat": round(lat_deg, 6) if lat_deg is not None else None,
        "lon": round(lon_deg, 6) if lon_deg is not None else None,
        "h_ell": round(h_ell_m, 2) if h_ell_m is not None else None,
        "e_d96": round(e_d96, 2) if e_d96 is not None else None,
        "n_d96": round(n_d96, 2) if n_d96 is not None else None,
        "t_start_utc": t_start_utc,
        "t_end_utc": t_end_utc,
        "duration_min": duration_min,
        "total_raw_epochs": epoch_counter,
        "sampled_epochs": len(epoch_times_utc),
        "eff_step_s": round(eff_step_s, 1),
        "epoch_times_utc": epoch_times_utc,
        "observed_sats_by_epoch": observed_sats_by_epoch,
        "snr_by_sat_epoch": snr_by_sat_epoch,
        "has_cn0": bool(len(snr_by_sat_epoch) > 0),
        "mp1_by_sat_epoch": mp1_by_sat_epoch,
        "has_multipath": bool(len(mp1_by_sat_epoch) > 0),
        "observed_constellations": ordered_consts,
        "unique_sats": sorted(unique_sats_set),
    }


# ---------------------------------------------------------------------------
# 3. SP3 Precise Orbit Parser & 9th-Order Lagrange Interpolator
# ---------------------------------------------------------------------------
def parse_sp3_bytes(sp3_bytes: bytes) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Parse an SP3-c / SP3-d text payload into ``{prn: (unix_times_s, xyz_km_Nx3)}``."""
    raw = sp3_bytes
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    text = raw.decode("latin-1", errors="replace")

    per_prn_t: dict[str, list[float]] = {}
    per_prn_xyz: dict[str, list[tuple[float, float, float]]] = {}
    cur_t_s: float | None = None

    for line in text.splitlines():
        if not line:
            continue
        if line.startswith("*"):
            parts = line[1:].split()
            if len(parts) >= 6:
                try:
                    yr, mo, dy, hr, mn = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])
                    sc = float(parts[5])
                    dt = datetime(yr, mo, dy, hr, mn, int(sc), int(round((sc - int(sc)) * 1e6)) % 1_000_000, tzinfo=timezone.utc)
                    cur_t_s = dt.timestamp()
                except Exception:
                    cur_t_s = None
        elif line.startswith("P") and cur_t_s is not None and len(line) >= 46:
            prn = _normalize_prn(line[1:4])
            if prn is None:
                continue
            x_km = _parse_float_field(line[4:18])
            y_km = _parse_float_field(line[18:32])
            z_km = _parse_float_field(line[32:46])
            if x_km is None or y_km is None or z_km is None:
                continue
            if abs(x_km) > 900000.0 or (abs(x_km) < 1.0 and abs(y_km) < 1.0 and abs(z_km) < 1.0):
                continue
            per_prn_t.setdefault(prn, []).append(cur_t_s)
            per_prn_xyz.setdefault(prn, []).append((x_km, y_km, z_km))

    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for prn, t_list in per_prn_t.items():
        t_arr = np.asarray(t_list, dtype=np.float64)
        xyz_arr = np.asarray(per_prn_xyz[prn], dtype=np.float64)
        # Sort and deduplicate timestamps (in case 2 consecutive SP3 days were merged)
        order_idx = np.argsort(t_arr)
        t_arr = t_arr[order_idx]
        xyz_arr = xyz_arr[order_idx]
        _, uniq_idx = np.unique(t_arr, return_index=True)
        out[prn] = (t_arr[uniq_idx], xyz_arr[uniq_idx])
    return out


def interpolate_sp3_lagrange(
    t_nodes_s: np.ndarray,
    pos_km: np.ndarray,
    target_times_s: np.ndarray,
    *,
    order: int = 9,
    max_extrap_s: float = 1800.0,
) -> np.ndarray:
    """9th-order (10-point) Lagrange polynomial interpolation of SP3 ECEF coordinates [km].

    Returns an ``(M, 3)`` array in km with ``NaN`` where ``target_times_s`` is outside
    the valid SP3 span beyond ``max_extrap_s``.
    """
    n_nodes = int(t_nodes_s.size)
    m_t = int(target_times_s.size)
    out = np.full((m_t, 3), np.nan, dtype=np.float64)
    if n_nodes < 2 or m_t == 0:
        return out

    win_n = min(n_nodes, max(2, int(order) + 1))
    half_w = win_n // 2
    t_min, t_max = float(t_nodes_s[0]) - float(max_extrap_s), float(t_nodes_s[-1]) + float(max_extrap_s)

    for i in range(m_t):
        t_q = float(target_times_s[i])
        if t_q < t_min or t_q > t_max:
            continue
        pos = int(np.searchsorted(t_nodes_s, t_q))
        start = max(0, min(n_nodes - win_n, pos - half_w))
        end = start + win_n
        tn = t_nodes_s[start:end]
        yn = pos_km[start:end]  # (win_n, 3)

        # Exact node hit shortcut
        exact = np.nonzero(np.abs(tn - t_q) < 1e-6)[0]
        if exact.size:
            out[i] = yn[int(exact[0])]
            continue

        # Shift times for numerical stability
        dt_n = tn - t_q
        # Lagrange basis weights L_j(0) = prod_{k!=j} (-dt_k) / (dt_j - dt_k)
        diff_mat = tn[:, None] - tn[None, :]  # (win_n, win_n)
        np.fill_diagonal(diff_mat, 1.0)
        denom = np.prod(diff_mat, axis=1)
        if np.any(np.abs(denom) < 1e-20):
            continue
        # Numerator for each j is prod_{k!=j} (-dt_k)
        prod_all = float(np.prod(-dt_n))
        w = (prod_all / (-dt_n)) / denom  # (win_n,)
        out[i] = w @ yn

    return out


def _fetch_sp3_for_dates(
    target_dates: list[date],
    *,
    need_beidou: bool = False,
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]], list[str]]:
    """Fetch official multi-GNSS SP3 files for ``target_dates`` (prioritizing 4-constellation MGEX when BeiDou is present)."""
    import requests
    from gnss_ephemerides import _download_single_ephemeris_item, date_to_gnss_calendar

    merged_t: dict[str, list[np.ndarray]] = {}
    merged_xyz: dict[str, list[np.ndarray]] = {}
    loaded_files: list[str] = []

    today_utc = datetime.now(timezone.utc).date()

    def _merge_parsed(parsed: dict[str, tuple[np.ndarray, np.ndarray]]) -> None:
        for prn, (ta, xyza) in parsed.items():
            merged_t.setdefault(prn, []).append(ta)
            merged_xyz.setdefault(prn, []).append(xyza)

    for d in sorted(set(target_dates)):
        cal = date_to_gnss_calendar(d)
        wwww = str(cal["gps_week"])
        ydoy = f"{cal['year']}{int(cal['doy']):03d}"
        age_days = (today_utc - d).days
        got_day = False

        # When BeiDou (C) is present, try direct 4-constellation MGEX SP3 mirrors FIRST (verified live: G+R+E+C!)
        if need_beidou:
            mgex_names = [
                f"COD0MGXFIN_{ydoy}0000_01D_05M_ORB.SP3.gz",
                f"GFZ0MGXRAP_{ydoy}0000_01D_05M_ORB.SP3.gz",
                f"WUM0MGXFIN_{ydoy}0000_01D_05M_ORB.SP3.gz",
                f"WUM0MGXRAP_{ydoy}0000_01D_05M_ORB.SP3.gz",
                f"GBM0MGXRAP_{ydoy}0000_01D_05M_ORB.SP3.gz",
            ]
            mgex_bases = [
                ("SOPAC MGEX", f"https://garner.ucsd.edu/pub/products/{wwww}/"),
                ("GSSC ESA", f"https://gssc.esa.int/gnss/products/{wwww}/"),
                ("BKG IGS", f"https://igs.bkg.bund.de/root_ftp/IGS/products/{wwww}/"),
            ]
            for fn in mgex_names:
                if got_day:
                    break
                for m_lbl, base_u in mgex_bases:
                    try:
                        if progress_cb:
                            progress_cb(f"Prenašam 4-konstelacijske MGEX SP3 orbite ({fn}, {m_lbl})...")
                        resp = requests.get(base_u + fn, timeout=(4.5, 14.0))
                        if resp.status_code == 200 and len(resp.content) > 8000:
                            parsed = parse_sp3_bytes(resp.content)
                            if parsed and any(p.startswith("C") for p in parsed):
                                loaded_files.append(f"MGEX {fn.replace('.gz', '')}")
                                _merge_parsed(parsed)
                                got_day = True
                                break
                    except Exception:
                        continue

        if got_day:
            continue

        # Standard CODE / GFZ / ESOC fallback via gnss_ephemerides.py
        if age_days >= 14:
            attempts = [
                ("SP3_FIN", "CODE"),
                ("SP3_FIN", "GFZ"),
                ("SP3_FIN", "ESOC"),
                ("SP3_RAP", "CODE"),
                ("SP3_RAP", "GFZ"),
            ]
        elif age_days >= 2:
            attempts = [
                ("SP3_RAP", "GFZ"),
                ("SP3_RAP", "CODE"),
                ("SP3_RAP", "ESOC"),
                ("SP3_ULT", "CODE"),
                ("SP3_ULT", "GFZ"),
            ]
        else:
            attempts = [
                ("SP3_ULT", "CODE"),
                ("SP3_ULT", "GFZ"),
                ("SP3_ULT", "ESOC"),
                ("SP3_RAP", "CODE"),
            ]

        for prod_type, center in attempts:
            if progress_cb:
                progress_cb(f"Prenašam uradne SP3 orbite ({center} {prod_type}, {d.isoformat()})...")
            try:
                rec = _download_single_ephemeris_item(
                    d,
                    prod_type,
                    center,
                    decompress_gz=True,
                    timeout=(5.0, 18.0),
                )
                if rec.get("status") == "ok" and rec.get("payload_bytes"):
                    parsed = parse_sp3_bytes(rec["payload_bytes"])
                    if parsed:
                        loaded_files.append(f"{center} {rec.get('filename') or prod_type}")
                        _merge_parsed(parsed)
                        break
            except Exception:
                continue

    combined: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for prn, t_parts in merged_t.items():
        t_all = np.concatenate(t_parts)
        xyz_all = np.concatenate(merged_xyz[prn], axis=0)
        order_idx = np.argsort(t_all)
        t_all = t_all[order_idx]
        xyz_all = xyz_all[order_idx]
        _, uniq_idx = np.unique(t_all, return_index=True)
        combined[prn] = (t_all[uniq_idx], xyz_all[uniq_idx])

    return combined, loaded_files


def _extract_prn_from_tle_name(sat_name: str, const_name: str) -> str | None:
    """Map CelesTrak GNSS TLE satellite name (e.g. 'GPS BIIR-2 (PRN 13)', 'GSAT0207 (GALILEO 9)') to 'G13'/'E09'."""
    prefix = CONST_NAME_TO_PREFIX.get(const_name)
    if not prefix:
        return None
    up = sat_name.upper()
    m = re.search(r"PRN\s*([A-Z]?)(\d{1,2})", up)
    if m:
        num = int(m.group(2))
        if 1 <= num <= 63:
            return f"{prefix}{num:02d}"
    if const_name == "GLONASS":
        m2 = re.search(r"\((\d{3})\)", up)
        if m2:
            num = int(m2.group(1)) % 24 or 24
            return f"R{num:02d}"
    if const_name == "BeiDou":
        m3 = re.search(r"BEIDOU[-\s]*\d*[A-Z]?\s*\(?C?(\d{1,2})\)?", up)
        if m3:
            num = int(m3.group(1))
            if 1 <= num <= 63:
                return f"C{num:02d}"
    return None


def _teme_to_ecef_matrix(jd_ut1: float) -> np.ndarray:
    """Compute 3x3 TEME-to-ECEF rotation matrix using IAU-82 Greenwich Mean Sidereal Time."""
    t_ut1 = (float(jd_ut1) - 2451545.0) / 36525.0
    gmst_sec = (
        67310.54841
        + (876600.0 * 3600.0 + 8640184.812866) * t_ut1
        + 0.093104 * (t_ut1 ** 2)
        - 6.2e-6 * (t_ut1 ** 3)
    )
    gmst_rad = ((gmst_sec % 86400.0) / 86400.0) * (2.0 * math.pi)
    c_g = math.cos(gmst_rad)
    s_g = math.sin(gmst_rad)
    return np.array(
        [[c_g, s_g, 0.0], [-s_g, c_g, 0.0], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )


def _compute_orbits_via_sgp4_fallback(
    lat_deg: float,
    lon_deg: float,
    h_ell_m: float,
    epoch_times_utc: list[datetime],
    constellations: Sequence[str],
) -> dict[int, dict[str, tuple[float, float]]]:
    """Fallback SGP4 TLE orbit propagation to (Az, El) for RINEX epochs."""
    from sgp4.api import Satrec, jday
    from gnss_plan import fetch_celestrak_tles

    tle_map = fetch_celestrak_tles(tuple(constellations))
    rec_ecef = geodetic_to_ecef_wgs84(lat_deg, lon_deg, h_ell_m)
    rot_enu = _ecef_to_enu_matrix(lat_deg, lon_deg)

    sat_az_el: dict[int, dict[str, tuple[float, float]]] = {i: {} for i in range(len(epoch_times_utc))}
    jds = [jday(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second + dt.microsecond * 1e-6) for dt in epoch_times_utc]
    gmst_mats = [_teme_to_ecef_matrix(jd + fr) for jd, fr in jds]

    for const_name in constellations:
        for sat_name, l1, l2 in tle_map.get(const_name, []):
            prn = _extract_prn_from_tle_name(sat_name, const_name)
            if not prn:
                continue
            try:
                sat = Satrec.twoline2rv(l1, l2)
            except Exception:
                continue
            for ep_i, ((jd, fr), r_mat) in enumerate(zip(jds, gmst_mats)):
                e_code, r_teme_km, _ = sat.sgp4(jd, fr)
                if e_code != 0 or r_teme_km is None:
                    continue
                r_ecef_m = (r_mat @ np.asarray(r_teme_km, dtype=np.float64)) * 1000.0
                dx = r_ecef_m - rec_ecef
                enu = rot_enu @ dx
                horiz = math.hypot(enu[0], enu[1])
                el_deg = math.degrees(math.atan2(enu[2], max(1e-6, horiz)))
                az_deg = math.degrees(math.atan2(enu[0], enu[1])) % 360.0
                if el_deg > -5.0:
                    sat_az_el[ep_i][prn] = (round(az_deg, 2), round(el_deg, 2))

    return sat_az_el


def compute_orbits_for_rinex_epochs(
    rinex_data: dict[str, Any],
    *,
    lat_deg: float | None = None,
    lon_deg: float | None = None,
    h_ell_m: float | None = None,
    constellations: Sequence[str] | None = None,
    sp3_bytes_override: bytes | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Compute exact topocentric ``(Az, El)`` for every RINEX epoch using official SP3 (MGEX 4-constellation primary) or SGP4 TLE."""
    lat = float(lat_deg if lat_deg is not None else (rinex_data.get("lat") or 46.0569))
    lon = float(lon_deg if lon_deg is not None else (rinex_data.get("lon") or 14.5058))
    h_ell = float(h_ell_m if h_ell_m is not None else (rinex_data.get("h_ell") or 300.0))

    epoch_times_utc: list[datetime] = list(rinex_data["epoch_times_utc"])
    target_times_s = np.asarray([dt.timestamp() for dt in epoch_times_utc], dtype=np.float64)
    active_consts = list(constellations or rinex_data.get("observed_constellations") or ["GPS", "GLONASS", "Galileo", "BeiDou"])
    allowed_prefixes = {CONST_NAME_TO_PREFIX[c] for c in active_consts if c in CONST_NAME_TO_PREFIX}
    need_beidou = "C" in allowed_prefixes

    sp3_orbits: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    sp3_files: list[str] = []

    if sp3_bytes_override:
        sp3_orbits = parse_sp3_bytes(sp3_bytes_override)
        sp3_files = ["SP3 (ročni / testni)"]
    else:
        obs_dates = sorted({dt.date() for dt in epoch_times_utc})
        if epoch_times_utc[0].hour == 0 and epoch_times_utc[0].minute < 45:
            obs_dates = sorted(set(obs_dates) | {epoch_times_utc[0].date() - timedelta(days=1)})
        if epoch_times_utc[-1].hour == 23 and epoch_times_utc[-1].minute >= 15:
            obs_dates = sorted(set(obs_dates) | {epoch_times_utc[-1].date() + timedelta(days=1)})
        sp3_orbits, sp3_files = _fetch_sp3_for_dates(obs_dates, need_beidou=need_beidou, progress_cb=progress_cb)

    sp3_filtered = {prn: val for prn, val in sp3_orbits.items() if prn[0] in allowed_prefixes}

    if sp3_filtered:
        rec_ecef = geodetic_to_ecef_wgs84(lat, lon, h_ell)
        rot_enu = _ecef_to_enu_matrix(lat, lon)
        sat_az_el: dict[int, dict[str, tuple[float, float]]] = {i: {} for i in range(len(epoch_times_utc))}
        present_prefixes = {prn[0] for prn in sp3_filtered}
        missing_consts = [
            CONST_PREFIX_TO_NAME[p] for p in sorted(allowed_prefixes - present_prefixes) if p in CONST_PREFIX_TO_NAME
        ]

        for prn, (t_nodes, pos_km) in sp3_filtered.items():
            interp_km = interpolate_sp3_lagrange(t_nodes, pos_km, target_times_s, order=9)
            valid = np.all(np.isfinite(interp_km), axis=1)
            if not np.any(valid):
                continue
            dx_m = interp_km[valid] * 1000.0 - rec_ecef[None, :]
            enu = dx_m @ rot_enu.T
            horiz = np.hypot(enu[:, 0], enu[:, 1])
            el_arr = np.degrees(np.arctan2(enu[:, 2], np.maximum(1e-6, horiz)))
            az_arr = np.degrees(np.arctan2(enu[:, 0], enu[:, 1])) % 360.0
            valid_indices = np.nonzero(valid)[0]
            for idx_k, ep_i in enumerate(valid_indices):
                el_v = float(el_arr[idx_k])
                if el_v > -5.0:
                    sat_az_el[int(ep_i)][prn] = (round(float(az_arr[idx_k]), 2), round(el_v, 2))

        miss_note_sl = f" (opomba: {', '.join(missing_consts)} ni v tej SP3 datoteki)" if missing_consts else ""
        miss_note_en = f" (note: {', '.join(missing_consts)} not present in this SP3 file)" if missing_consts else ""
        return {
            "sat_az_el": sat_az_el,
            "orbit_source": "Precizne efemeride SP3 (MGEX)" if need_beidou and not missing_consts else "Precizne efemeride SP3 (uradne)",
            "orbit_source_en": "Official MGEX SP3 Orbits" if need_beidou and not missing_consts else "Official Precise SP3 Orbits",
            "orbit_is_sp3": True,
            "sp3_files": sp3_files,
            "missing_constellations": missing_consts,
            "orbit_note_sl": f"Uporabljene uradne SP3 efemeride ({', '.join(sp3_files)}) z 9. stopnjo Lagrangeove interpolacije.{miss_note_sl}",
            "orbit_note_en": f"Using official SP3 precise orbits ({', '.join(sp3_files)}) with 9th-order Lagrange interpolation.{miss_note_en}",
        }

    # Fallback to SGP4 CelesTrak TLE
    if progress_cb:
        progress_cb("SP3 ni na voljo — uporabljam SGP4 CelesTrak TLE (nadomestne orbite)...")
    sat_az_el_tle = _compute_orbits_via_sgp4_fallback(lat, lon, h_ell, epoch_times_utc, active_consts)
    age_days = abs((datetime.now(timezone.utc).date() - epoch_times_utc[0].date()).days)
    note_sl = (
        f"SP3 za datum {epoch_times_utc[0].date().isoformat()} ni bil dosegljiv — uporabljene SGP4 TLE orbite."
        + (" Opozorilo: TLE za datume starejše od 10 dni imajo lahko večjo napako." if age_days > 10 else "")
    )
    note_en = (
        f"SP3 for {epoch_times_utc[0].date().isoformat()} was unavailable — using SGP4 TLE orbits."
        + (" Warning: TLE orbits > 10 days from epoch may have larger position drift." if age_days > 10 else "")
    )
    return {
        "sat_az_el": sat_az_el_tle,
        "orbit_source": "SGP4 TLE (napovedne orbite)",
        "orbit_source_en": "SGP4 TLE (Predicted Orbits)",
        "orbit_is_sp3": False,
        "sp3_files": [],
        "missing_constellations": [],
        "orbit_note_sl": note_sl,
        "orbit_note_en": note_en,
    }


# ---------------------------------------------------------------------------
# 4. Prediction vs. RINEX Validation & Metrics Engine
# ---------------------------------------------------------------------------
def _horizon_at_azimuth(horizon_mask: np.ndarray, az_deg: float) -> float:
    """Lookup obstacle horizon elevation [°] for any azimuth [0, 360) from a 72-sector or 360-bin mask."""
    n = int(horizon_mask.size)
    if n == 0:
        return 0.0
    az = float(az_deg) % 360.0
    if n == 360:
        return float(horizon_mask[int(az) % 360])
    step = 360.0 / float(n)
    return float(horizon_mask[int(az // step) % n])


def _is_polar_sky_clear(polar_sky_mask: np.ndarray, az_deg: float, el_deg: float) -> bool:
    """Check 2D equidistant polar sky mask at (az_deg, el_deg)."""
    ps = int(polar_sky_mask.shape[0])
    c_p = (ps - 1) * 0.5
    r_p = ps * 0.48
    r = r_p * (1.0 - max(0.0, min(90.0, float(el_deg))) / 90.0)
    rad = math.radians(float(az_deg))
    x = int(round(c_p + r * math.sin(rad)))
    y = int(round(c_p - r * math.cos(rad)))
    if 0 <= x < ps and 0 <= y < ps:
        return bool(polar_sky_mask[y, x])
    return True


def _confusion_metrics(tp: int, tn: int, fp: int, fn: int) -> dict[str, Any]:
    total = tp + tn + fp + fn
    acc = (100.0 * (tp + tn) / total) if total > 0 else 0.0
    prec = (100.0 * tp / (tp + fp)) if (tp + fp) > 0 else 0.0
    rec = (100.0 * tp / (tp + fn)) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "tp": int(tp),
        "tn": int(tn),
        "fp": int(fp),
        "fn": int(fn),
        "total": int(total),
        "accuracy_pct": round(acc, 1),
        "precision_pct": round(prec, 1),
        "recall_pct": round(rec, 1),
        "f1_pct": round(f1, 1),
    }


def compare_prediction_with_rinex(
    rinex_data: dict[str, Any],
    orbits_data: dict[str, Any],
    horizon_mask_deg: Sequence[float] | np.ndarray,
    *,
    elev_mask_deg: float = 10.0,
    filter_below_cutoff: bool = True,
    exclude_unhealthy_prns: bool = True,
    polar_sky_mask: np.ndarray | None = None,
    use_polar_sky_mask: bool = False,
    model_label_sl: str = "3D model ovir",
    model_label_en: str = "3D obstacle model",
) -> dict[str, Any]:
    """Compare predicted GNSS satellite visibility against actual RINEX observations across all epochs."""
    from gnss_plan import compute_dop_from_az_el

    hor_arr = np.asarray(horizon_mask_deg, dtype=np.float64)
    cutoff = float(elev_mask_deg) if filter_below_cutoff else 0.0
    epoch_times_utc: list[datetime] = list(rinex_data["epoch_times_utc"])
    obs_by_ep: dict[int, set[str]] = rinex_data["observed_sats_by_epoch"]
    snr_map: dict[tuple[int, str], float] = rinex_data.get("snr_by_sat_epoch") or {}
    mp1_map: dict[tuple[int, str], float] = rinex_data.get("mp1_by_sat_epoch") or {}
    sat_az_el: dict[int, dict[str, tuple[float, float]]] = orbits_data["sat_az_el"]
    active_consts = set(rinex_data.get("observed_constellations") or ["GPS", "GLONASS", "Galileo", "BeiDou"])
    missing_consts = set(orbits_data.get("missing_constellations") or [])
    step_min = float(rinex_data.get("eff_step_s", 30.0)) / 60.0

    # Pre-scan: detect min observed elevation in RINEX + unhealthy/receiver-excluded high-elevation PRNs (0 obs & >=15 min above 45°)
    obs_els_all: list[float] = []
    prn_obs_count: dict[str, int] = {}
    prn_high_el_epochs: dict[str, int] = {}
    prn_high_el_max: dict[str, float] = {}
    prn_all_els: dict[str, list[float]] = {}
    for ep_i in range(len(epoch_times_utc)):
        obs_s = obs_by_ep.get(ep_i, set())
        ep_o = sat_az_el.get(ep_i, {})
        for prn, (_az, el_d) in ep_o.items():
            if CONST_PREFIX_TO_NAME.get(prn[0]) not in active_consts:
                continue
            prn_all_els.setdefault(prn, []).append(el_d)
            if prn in obs_s:
                prn_obs_count[prn] = prn_obs_count.get(prn, 0) + 1
                if el_d > 0.0:
                    obs_els_all.append(el_d)
            if el_d >= 45.0:
                prn_high_el_epochs[prn] = prn_high_el_epochs.get(prn, 0) + 1
                if el_d > prn_high_el_max.get(prn, 0.0):
                    prn_high_el_max[prn] = el_d

    min_rinex_el_deg = round(float(np.min(obs_els_all)), 1) if obs_els_all else None
    min_high_epochs = max(2, int(round(15.0 / max(0.2, step_min)))) if len(epoch_times_utc) >= 6 else 2
    unhealthy_prns: set[str] = {
        prn
        for prn, hi_cnt in prn_high_el_epochs.items()
        if prn_obs_count.get(prn, 0) == 0 and hi_cnt >= min_high_epochs and prn_high_el_max.get(prn, 0.0) >= 45.0
    }
    excluded_prns = unhealthy_prns if exclude_unhealthy_prns else set()

    # Counters
    tot_tp = tot_tn = tot_fp = tot_fn = 0
    const_counts: dict[str, list[int]] = {c: [0, 0, 0, 0] for c in ("GPS", "GLONASS", "Galileo", "BeiDou")}
    az_sector_names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    az_counts: dict[str, list[int]] = {s: [0, 0, 0, 0] for s in az_sector_names}

    per_prn: dict[str, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    sens_ep: list[int] = []
    sens_az: list[float] = []
    sens_el: list[float] = []
    sens_pred: list[bool] = []
    sens_obs: list[bool] = []
    sens_snr: list[float] = []
    timeline_rows: list[dict[str, Any]] = []

    for ep_i, dt_ep in enumerate(epoch_times_utc):
        t_str = dt_ep.strftime("%H:%M")
        obs_sats = obs_by_ep.get(ep_i, set())
        ep_orbits = sat_az_el.get(ep_i, {})

        ep_tp = ep_tn = ep_fp = ep_fn = 0
        pred_az_l: list[float] = []
        pred_el_l: list[float] = []
        rnx_az_l: list[float] = []
        rnx_el_l: list[float] = []

        for prn, (az_d, el_d) in ep_orbits.items():
            const_name = CONST_PREFIX_TO_NAME.get(prn[0])
            if const_name not in active_consts:
                continue
            in_rinex = prn in obs_sats

            # Compact >=5 deg sensitivity capture (single pass, ~400 KB max, skips unhealthy PRNs)
            if el_d >= 5.0 and prn not in excluded_prns:
                _hor_s = _horizon_at_azimuth(hor_arr, az_d)
                _pvis_s = el_d >= _hor_s
                if use_polar_sky_mask and polar_sky_mask is not None and _pvis_s:
                    _pvis_s = _is_polar_sky_clear(polar_sky_mask, az_d, el_d)
                _snr_s = snr_map.get((ep_i, prn))
                sens_ep.append(ep_i)
                sens_az.append(az_d)
                sens_el.append(el_d)
                sens_pred.append(bool(_pvis_s))
                sens_obs.append(bool(in_rinex))
                sens_snr.append(float(_snr_s) if _snr_s is not None else float("nan"))

            # Strictly respect cutoff filter when filter_below_cutoff=True (never count < cutoff RINEX obs as FN!)
            if filter_below_cutoff:
                if el_d < cutoff:
                    continue
            else:
                if el_d <= 0.0 and not in_rinex:
                    continue

            # Track unhealthy/excluded PRNs in per_prn for transparency, but skip from confusion/PDOP stats
            if prn in excluded_prns:
                p_ex = per_prn.setdefault(
                    prn,
                    {"prn": prn, "constellation": const_name, "tp": 0, "tn": 0, "fp": 0, "fn": 0, "els": [], "snrs": [], "unhealthy": True},
                )
                p_ex["fp"] += 1
                p_ex["els"].append(el_d)
                continue

            hor_el = _horizon_at_azimuth(hor_arr, az_d)
            eff_mask = max(cutoff, hor_el)
            pred_vis = el_d >= eff_mask
            if use_polar_sky_mask and polar_sky_mask is not None and pred_vis:
                pred_vis = _is_polar_sky_clear(polar_sky_mask, az_d, el_d)

            if pred_vis:
                pred_az_l.append(az_d)
                pred_el_l.append(el_d)
            if in_rinex:
                rnx_az_l.append(az_d)
                rnx_el_l.append(el_d)

            if pred_vis and in_rinex:
                state = "TP"
                ep_tp += 1
                tot_tp += 1
                c_idx = 0
            elif (not pred_vis) and (not in_rinex):
                state = "TN"
                ep_tn += 1
                tot_tn += 1
                c_idx = 1
            elif pred_vis and (not in_rinex):
                state = "FP"
                ep_fp += 1
                tot_fp += 1
                c_idx = 2
            else:
                state = "FN"
                ep_fn += 1
                tot_fn += 1
                c_idx = 3

            const_counts[const_name][c_idx] += 1
            sec_i = int(((az_d + 22.5) % 360.0) // 45.0) % 8
            az_counts[az_sector_names[sec_i]][c_idx] += 1

            snr_v = snr_map.get((ep_i, prn))
            mp1_v = mp1_map.get((ep_i, prn))
            records.append(
                {
                    "epoch_idx": ep_i,
                    "time_utc": dt_ep,
                    "time_str": t_str,
                    "prn": prn,
                    "constellation": const_name,
                    "az_deg": az_d,
                    "el_deg": el_d,
                    "horizon_deg": round(hor_el, 1),
                    "state": state,
                    "snr_dbhz": snr_v,
                    "mp1_m": mp1_v,
                }
            )

            p_acc = per_prn.setdefault(
                prn,
                {"prn": prn, "constellation": const_name, "tp": 0, "tn": 0, "fp": 0, "fn": 0, "els": [], "snrs": [], "unhealthy": False},
            )
            p_acc[state.lower()] += 1
            p_acc["els"].append(el_d)
            if snr_v is not None:
                p_acc["snrs"].append(snr_v)

        p_hdop, p_vdop, p_pdop, _ = compute_dop_from_az_el(pred_az_l, pred_el_l)
        r_hdop, r_vdop, r_pdop, _ = compute_dop_from_az_el(rnx_az_l, rnx_el_l)

        timeline_rows.append(
            {
                "epoch_idx": ep_i,
                "time_utc": dt_ep,
                "time_str": t_str,
                "pred_count": len(pred_az_l),
                "rinex_count": len(rnx_az_l),
                "tp": ep_tp,
                "tn": ep_tn,
                "fp": ep_fp,
                "fn": ep_fn,
                "pred_pdop": p_pdop,
                "rinex_pdop": r_pdop,
                "pred_hdop": p_hdop,
                "rinex_hdop": r_hdop,
                "pred_vdop": p_vdop,
                "rinex_vdop": r_vdop,
            }
        )

    timeline_df = pd.DataFrame(timeline_rows)
    overall = _confusion_metrics(tot_tp, tot_tn, tot_fp, tot_fn)

    per_constellation: dict[str, dict[str, Any]] = {}
    for c_name in ("GPS", "GLONASS", "Galileo", "BeiDou"):
        if c_name in active_consts:
            m_c = _confusion_metrics(*const_counts[c_name])
            m_c["missing_in_sp3"] = bool(c_name in missing_consts or m_c["total"] == 0)
            per_constellation[c_name] = m_c

    if not timeline_df.empty:
        diff_cnt = timeline_df["rinex_count"].to_numpy(dtype=np.float64) - timeline_df["pred_count"].to_numpy(dtype=np.float64)
        count_rmse = round(float(np.sqrt(np.mean(diff_cnt * diff_cnt))), 2)
        count_mae = round(float(np.mean(np.abs(diff_cnt))), 2)
        count_bias = round(float(np.mean(diff_cnt)), 2)
        mean_pred_cnt = round(float(timeline_df["pred_count"].mean()), 1)
        mean_rnx_cnt = round(float(timeline_df["rinex_count"].mean()), 1)

        p_pd_arr = timeline_df["pred_pdop"].to_numpy(dtype=np.float64)
        r_pd_arr = timeline_df["rinex_pdop"].to_numpy(dtype=np.float64)
        fin_p = p_pd_arr[np.isfinite(p_pd_arr)]
        fin_r = r_pd_arr[np.isfinite(r_pd_arr)]
        both_fin = np.isfinite(p_pd_arr) & np.isfinite(r_pd_arr)
        mean_pred_pdop = round(float(np.mean(fin_p)), 2) if fin_p.size else float("nan")
        mean_rnx_pdop = round(float(np.mean(fin_r)), 2) if fin_r.size else float("nan")
        pdop_mae = round(float(np.mean(np.abs(r_pd_arr[both_fin] - p_pd_arr[both_fin]))), 2) if np.any(both_fin) else float("nan")
    else:
        count_rmse = count_mae = count_bias = mean_pred_cnt = mean_rnx_cnt = 0.0
        mean_pred_pdop = mean_rnx_pdop = pdop_mae = float("nan")

    per_sat_rows: list[dict[str, Any]] = []
    for prn in sorted(per_prn.keys()):
        d = per_prn[prn]
        tp_p, tn_p, fp_p, fn_p = d["tp"], d["tn"], d["fp"], d["fn"]
        tot_p = tp_p + tn_p + fp_p + fn_p
        match_pct = round(100.0 * (tp_p + tn_p) / max(1, tot_p), 1)
        pred_min = round((tp_p + fp_p) * step_min, 1)
        rnx_min = round((tp_p + fn_p) * step_min, 1)
        fn_min = round(fn_p * step_min, 1)
        fp_min = round(fp_p * step_min, 1)
        mean_el = round(float(np.mean(d["els"])), 1) if d["els"] else 0.0
        mean_snr = round(float(np.mean(d["snrs"])), 1) if d["snrs"] else None

        if d.get("unhealthy") or prn in unhealthy_prns:
            status_lbl = "⚠️ Izklopljen v sprejemniku (0 min pri >45°)"
        elif match_pct >= 90.0:
            status_lbl = "✅ Popolno ujemanje"
        elif fn_p > fp_p and fn_p >= 2:
            status_lbl = "🔵 Dodaten v RINEX"
        elif fp_p > fn_p and fp_p >= 2:
            status_lbl = "🟠 Delno manjka"
        else:
            status_lbl = "🟡 Mešano ujemanje"

        per_sat_rows.append(
            {
                "PRN": prn,
                "Konstelacija": d["constellation"],
                "Napovedano [min]": pred_min,
                "Dejansko RINEX [min]": rnx_min,
                "Pravilno ujeto [%]": match_pct,
                "Dodatno v RINEX [min]": fn_min,
                "Manjkalo v RINEX [min]": fp_min,
                "Povp. elevacija [°]": mean_el,
                "Povp. SNR [dB-Hz]": mean_snr,
                "Status": status_lbl,
            }
        )
    per_sat_df = pd.DataFrame(per_sat_rows)

    az_rows: list[dict[str, Any]] = []
    for sec in az_sector_names:
        m_s = _confusion_metrics(*az_counts[sec])
        note = "Dobro ujemanje"
        if m_s["fn"] >= 3 and m_s["fn"] > m_s["fp"] * 1.5:
            note = "Model preveč zakrit (dodatni sateliti v RINEX)"
        elif m_s["fp"] >= 3 and m_s["fp"] > m_s["fn"] * 1.5:
            note = "Nezaznana lokalna ovira (manjkajoči sateliti v RINEX)"
        az_rows.append(
            {
                "Sektor": sec,
                "TP": m_s["tp"],
                "TN": m_s["tn"],
                "Dodatni RINEX (FN)": m_s["fn"],
                "Manjkajoči (FP)": m_s["fp"],
                "Točnost [%]": m_s["accuracy_pct"],
                "Interpretacija": note,
            }
        )
    azimuth_summary_df = pd.DataFrame(az_rows)

    cn0_analysis = compute_cn0_analysis(
        records,
        hor_arr,
        polar_sky_mask=polar_sky_mask,
        use_polar_sky_mask=use_polar_sky_mask,
    )
    multipath_analysis = compute_multipath_analysis(
        records,
        hor_arr,
    )

    return {
        "overall": overall,
        "per_constellation": per_constellation,
        "timeline_df": timeline_df,
        "per_sat_df": per_sat_df,
        "azimuth_summary_df": azimuth_summary_df,
        "records": records,
        "sensitivity_arrays": {
            "epoch_idx": np.asarray(sens_ep, dtype=np.int32),
            "az_deg": np.asarray(sens_az, dtype=np.float32),
            "el_deg": np.asarray(sens_el, dtype=np.float32),
            "predicted_visible": np.asarray(sens_pred, dtype=bool),
            "observed": np.asarray(sens_obs, dtype=bool),
            "cn0_dbhz": np.asarray(sens_snr, dtype=np.float32),
            "n_epochs": len(epoch_times_utc),
        },
        "cn0_analysis": cn0_analysis,
        "has_cn0": bool(cn0_analysis.get("has_cn0", False)),
        "multipath_analysis": multipath_analysis,
        "has_multipath": bool(multipath_analysis.get("has_multipath", False)),
        "count_rmse": count_rmse,
        "count_mae": count_mae,
        "count_bias": count_bias,
        "mean_pred_count": mean_pred_cnt,
        "mean_rinex_count": mean_rnx_cnt,
        "mean_pred_pdop": mean_pred_pdop,
        "mean_rinex_pdop": mean_rnx_pdop,
        "pdop_mae": pdop_mae,
        "elev_mask_deg": cutoff,
        "filter_below_cutoff": bool(filter_below_cutoff),
        "exclude_unhealthy_prns": bool(exclude_unhealthy_prns),
        "min_rinex_el_deg": min_rinex_el_deg,
        "unhealthy_prns": sorted(unhealthy_prns),
        "excluded_prns": sorted(excluded_prns),
        "missing_constellations": sorted(missing_consts),
        "horizon_mask_deg": hor_arr.tolist(),
        "orbit_source": orbits_data.get("orbit_source", ""),
        "orbit_source_en": orbits_data.get("orbit_source_en", ""),
        "orbit_note_sl": orbits_data.get("orbit_note_sl", ""),
        "orbit_note_en": orbits_data.get("orbit_note_en", ""),
        "model_label_sl": model_label_sl,
        "model_label_en": model_label_en,
    }


def compute_cn0_analysis(
    records: Sequence[dict[str, Any]],
    horizon_mask_deg: Sequence[float] | np.ndarray,
    *,
    polar_sky_mask: np.ndarray | None = None,
    use_polar_sky_mask: bool = False,
    max_scatter_points: int = 12000,
) -> dict[str, Any]:
    """Compute RINEX C/N0 (SNR) signal attenuation statistics across 3 obstacle zones.

    Zones relative to 3D obstacle horizon ``clearance_deg = el_deg - horizon_deg[az]``:
      1. ``clear_sky`` (``clearance_deg > +5.0°``)
      2. ``edge_diffraction`` (``-5.0° <= clearance_deg <= +5.0°``)
      3. ``behind_obstacle`` (``clearance_deg < -5.0°``)

    Memory-safe for Streamlit Cloud (1 GB RAM): stores compact float32 arrays and
    uniformly decimates scatter points if total exceeds ``max_scatter_points`` (12,000).
    """
    hor_arr = np.asarray(horizon_mask_deg, dtype=np.float64)
    if hor_arr.size == 0:
        hor_arr = np.zeros(360, dtype=np.float64)

    prns: list[str] = []
    consts: list[str] = []
    azs: list[float] = []
    els: list[float] = []
    cn0s: list[float] = []
    clearances: list[float] = []
    zones: list[str] = []

    for rec in records or []:
        sv = rec.get("snr_dbhz")
        if sv is None:
            continue
        try:
            cn0_v = float(sv)
            az_v = float(rec.get("az_deg", 0.0)) % 360.0
            el_v = float(rec.get("el_deg", 0.0))
        except Exception:
            continue
        if not (math.isfinite(cn0_v) and 5.0 <= cn0_v <= 65.0 and math.isfinite(az_v) and math.isfinite(el_v)):
            continue

        hor_el = _horizon_at_azimuth(hor_arr, az_v)
        clr = el_v - hor_el
        if use_polar_sky_mask and polar_sky_mask is not None and clr > -5.0:
            if not _is_polar_sky_clear(polar_sky_mask, az_v, el_v):
                clr = min(clr, -6.0)

        if clr > 5.0:
            z_key = "clear_sky"
        elif clr >= -5.0:
            z_key = "edge_diffraction"
        else:
            z_key = "behind_obstacle"

        prns.append(str(rec.get("prn") or ""))
        consts.append(str(rec.get("constellation") or "GPS"))
        azs.append(az_v)
        els.append(el_v)
        cn0s.append(cn0_v)
        clearances.append(clr)
        zones.append(z_key)

    n_total = len(cn0s)
    if n_total == 0:
        return {
            "has_cn0": False,
            "count": 0,
            "mean_cn0_all": None,
            "median_cn0_all": None,
            "weak_signal_pct": 0.0,
            "strong_signal_pct": 0.0,
            "zones": {},
            "attenuation_edge_db": None,
            "attenuation_behind_db": None,
            "elevation_profile_df": pd.DataFrame(),
            "azimuth_profile_df": pd.DataFrame(),
            "constellation_df": pd.DataFrame(),
            "scatter_points": {},
        }

    az_np = np.asarray(azs, dtype=np.float32)
    el_np = np.asarray(els, dtype=np.float32)
    cn0_np = np.asarray(cn0s, dtype=np.float32)
    clr_np = np.asarray(clearances, dtype=np.float32)
    zone_np = np.asarray(zones)
    const_np = np.asarray(consts)

    mean_all = round(float(np.mean(cn0_np)), 1)
    median_all = round(float(np.median(cn0_np)), 1)
    weak_pct = round(100.0 * float(np.mean(cn0_np < 32.0)), 1)
    strong_pct = round(100.0 * float(np.mean(cn0_np >= 42.0)), 1)

    zone_stats: dict[str, dict[str, Any]] = {}
    for zk in ("clear_sky", "edge_diffraction", "behind_obstacle"):
        m_z = zone_np == zk
        cnt_z = int(np.sum(m_z))
        if cnt_z > 0:
            vals_z = cn0_np[m_z]
            zone_stats[zk] = {
                "count": cnt_z,
                "mean_cn0": round(float(np.mean(vals_z)), 1),
                "median_cn0": round(float(np.median(vals_z)), 1),
                "weak_pct": round(100.0 * float(np.mean(vals_z < 32.0)), 1),
            }
        else:
            zone_stats[zk] = {"count": 0, "mean_cn0": None, "median_cn0": None, "weak_pct": 0.0}

    m_clear = zone_stats["clear_sky"]["mean_cn0"]
    m_edge = zone_stats["edge_diffraction"]["mean_cn0"]
    m_behind = zone_stats["behind_obstacle"]["mean_cn0"]
    atten_edge = round(float(m_clear - m_edge), 1) if (m_clear is not None and m_edge is not None) else None
    atten_behind = round(float(m_clear - m_behind), 1) if (m_clear is not None and m_behind is not None) else None

    # Elevation-binned C/N0 profile (5° bins from 0° to 90°): Clear sky vs. Obstructed (Edge + Behind)
    el_rows: list[dict[str, Any]] = []
    for b_lo in range(0, 90, 5):
        b_hi = b_lo + 5
        in_bin = (el_np >= b_lo) & (el_np < b_hi if b_hi < 90 else el_np <= 90.0)
        m_bc = in_bin & (zone_np == "clear_sky")
        m_bo = in_bin & (zone_np != "clear_sky")
        n_bc = int(np.sum(m_bc))
        n_bo = int(np.sum(m_bo))
        if n_bc == 0 and n_bo == 0:
            continue
        el_rows.append(
            {
                "el_bin_deg": float(b_lo + 2.5),
                "clear_mean_cn0": round(float(np.mean(cn0_np[m_bc])), 1) if n_bc > 0 else np.nan,
                "clear_n": n_bc,
                "obstructed_mean_cn0": round(float(np.mean(cn0_np[m_bo])), 1) if n_bo > 0 else np.nan,
                "obstructed_n": n_bo,
            }
        )
    elevation_profile_df = pd.DataFrame(el_rows)

    # Azimuthal C/N0 profile (15° sectors around 0°–360°) aligned with obstacle horizon height
    az_rows: list[dict[str, Any]] = []
    for a_lo in range(0, 360, 15):
        a_hi = a_lo + 15
        a_mid = float(a_lo + 7.5)
        in_sec = (az_np >= a_lo) & (az_np < a_hi)
        n_s = int(np.sum(in_sec))
        hor_sec = float(np.mean([_horizon_at_azimuth(hor_arr, float(a_lo + k)) for k in range(15)]))
        az_rows.append(
            {
                "az_center_deg": a_mid,
                "az_label": f"{a_lo}°–{a_hi}°",
                "mean_cn0": round(float(np.mean(cn0_np[in_sec])), 1) if n_s > 0 else np.nan,
                "n_obs": n_s,
                "horizon_el_deg": round(hor_sec, 1),
            }
        )
    azimuth_profile_df = pd.DataFrame(az_rows)

    # Per-constellation summary table
    c_rows: list[dict[str, Any]] = []
    for c_name in ("GPS", "GLONASS", "Galileo", "BeiDou"):
        m_c = const_np == c_name
        n_c = int(np.sum(m_c))
        if n_c == 0:
            continue
        vals_c = cn0_np[m_c]
        m_cc = m_c & (zone_np == "clear_sky")
        m_cb = m_c & (zone_np == "behind_obstacle")
        c_rows.append(
            {
                "Konstelacija": c_name,
                "N opazovanj": n_c,
                "Povp. C/N0 [dB-Hz]": round(float(np.mean(vals_c)), 1),
                "Prosto nebo [dB-Hz]": round(float(np.mean(cn0_np[m_cc])), 1) if np.any(m_cc) else None,
                "Za oviro [dB-Hz]": round(float(np.mean(cn0_np[m_cb])), 1) if np.any(m_cb) else None,
                "Šibki <32 dB-Hz [%]": round(100.0 * float(np.mean(vals_c < 32.0)), 1),
            }
        )
    constellation_df = pd.DataFrame(c_rows)

    # Compact scatter payload (uniformly decimated if > max_scatter_points for 1 GB RAM safety)
    if n_total > int(max_scatter_points):
        sel_idx = np.linspace(0, n_total - 1, int(max_scatter_points)).round().astype(int)
        sel_idx = np.unique(sel_idx)
    else:
        sel_idx = np.arange(n_total, dtype=int)

    scatter_points = {
        "prn": [prns[int(i)] for i in sel_idx],
        "constellation": [consts[int(i)] for i in sel_idx],
        "az_deg": az_np[sel_idx].tolist(),
        "el_deg": el_np[sel_idx].tolist(),
        "cn0_dbhz": cn0_np[sel_idx].tolist(),
        "clearance_deg": np.round(clr_np[sel_idx], 1).tolist(),
        "zone": [zones[int(i)] for i in sel_idx],
    }

    return {
        "has_cn0": True,
        "count": n_total,
        "mean_cn0_all": mean_all,
        "median_cn0_all": median_all,
        "weak_signal_pct": weak_pct,
        "strong_signal_pct": strong_pct,
        "zones": zone_stats,
        "attenuation_edge_db": atten_edge,
        "attenuation_behind_db": atten_behind,
        "elevation_profile_df": elevation_profile_df,
        "azimuth_profile_df": azimuth_profile_df,
        "constellation_df": constellation_df,
        "scatter_points": scatter_points,
    }


# ---------------------------------------------------------------------------
# 6. Vectorized Elevation Cutoff Sensitivity Analysis (5°–30°) & LaTeX/CSV Export
# ---------------------------------------------------------------------------
def _fast_pdop_np(az_deg: np.ndarray, el_deg: np.ndarray) -> float | None:
    """Fast pure-NumPy 4x4 PDOP from azimuth and elevation arrays (degrees)."""
    if az_deg.size < 4:
        return None
    az_r = np.deg2rad(az_deg.astype(np.float64, copy=False))
    el_r = np.deg2rad(el_deg.astype(np.float64, copy=False))
    cos_e = np.cos(el_r)
    h_mat = np.column_stack((cos_e * np.sin(az_r), cos_e * np.cos(az_r), np.sin(el_r), np.ones_like(el_r)))
    try:
        q_mat = np.linalg.inv(h_mat.T @ h_mat)
        tr = float(q_mat[0, 0] + q_mat[1, 1] + q_mat[2, 2])
        if tr <= 0.0 or not math.isfinite(tr):
            return None
        pdop = math.sqrt(tr)
        return pdop if pdop < 100.0 else None
    except np.linalg.LinAlgError:
        return None


def compute_cutoff_sensitivity_analysis(
    val_result: dict[str, Any],
    cutoffs: Sequence[int | float] = (5, 10, 15, 20, 25, 30),
) -> dict[str, Any]:
    """Run a fast vectorized elevation cutoff sweep directly over in-memory RINEX validation arrays."""
    empty_res = {
        "ok": False,
        "has_cn0": False,
        "rows": [],
        "df": pd.DataFrame(),
        "recommended_cutoff_deg": None,
        "reason_sl": "Ni dovolj podatkov za analizo občutljivosti kota odseka.",
        "reason_en": "Insufficient data for elevation cutoff sensitivity analysis.",
    }
    if not isinstance(val_result, dict):
        return empty_res

    sa = val_result.get("sensitivity_arrays")
    if isinstance(sa, dict) and sa.get("el_deg") is not None and len(sa["el_deg"]) > 0:
        ep_arr = np.asarray(sa["epoch_idx"], dtype=np.int32)
        az_arr = np.asarray(sa["az_deg"], dtype=np.float32)
        el_arr = np.asarray(sa["el_deg"], dtype=np.float32)
        pred_arr = np.asarray(sa["predicted_visible"], dtype=bool)
        obs_arr = np.asarray(sa["observed"], dtype=bool)
        cn0_arr = np.asarray(sa["cn0_dbhz"], dtype=np.float32)
        n_epochs_total = int(sa.get("n_epochs") or (int(np.max(ep_arr)) + 1 if ep_arr.size else 0))
    else:
        recs = val_result.get("records") or []
        if not recs:
            return empty_res
        ep_l: list[int] = []
        az_l: list[float] = []
        el_l: list[float] = []
        pred_l: list[bool] = []
        obs_l: list[bool] = []
        cn0_l: list[float] = []
        for r in recs:
            if not isinstance(r, dict):
                continue
            ep_l.append(int(r.get("epoch_idx", 0)))
            az_l.append(float(r.get("az_deg", 0.0)))
            el_l.append(float(r.get("el_deg", 0.0)))
            if "observed" in r and "predicted_visible" in r:
                obs_l.append(bool(r["observed"]))
                pred_l.append(bool(r["predicted_visible"]))
            else:
                st_s = str(r.get("state") or "")
                obs_l.append(st_s in ("TP", "FN"))
                pred_l.append(st_s in ("TP", "FP"))
            sv = r.get("cn0_dbhz") if r.get("cn0_dbhz") is not None else r.get("snr_dbhz")
            cn0_l.append(float(sv) if (sv is not None and math.isfinite(float(sv))) else float("nan"))
        if not el_l:
            return empty_res
        ep_arr = np.asarray(ep_l, dtype=np.int32)
        az_arr = np.asarray(az_l, dtype=np.float32)
        el_arr = np.asarray(el_l, dtype=np.float32)
        pred_arr = np.asarray(pred_l, dtype=bool)
        obs_arr = np.asarray(obs_l, dtype=bool)
        cn0_arr = np.asarray(cn0_l, dtype=np.float32)
        n_epochs_total = int(len(np.unique(ep_arr)))

    if el_arr.size == 0 or n_epochs_total <= 0:
        return empty_res

    valid_cn0_all = np.isfinite(cn0_arr) & (cn0_arr >= 5.0) & (cn0_arr <= 65.0)
    has_cn0 = bool(np.any(valid_cn0_all & obs_arr))

    # Build contiguous epoch mapping [0..n_ep-1] and select <=180 evenly spaced epochs for fast DOP
    uniq_eps, ep_inv = np.unique(ep_arr, return_inverse=True)
    n_ep = int(uniq_eps.size)
    if n_ep > 180:
        dop_ep_indices = np.unique(np.linspace(0, n_ep - 1, 180).round().astype(int))
    else:
        dop_ep_indices = np.arange(n_ep, dtype=int)

    rows: list[dict[str, Any]] = []
    for c_raw in cutoffs:
        c_deg = float(c_raw)
        m = el_arr >= c_deg
        p_m = pred_arr[m]
        o_m = obs_arr[m]

        tp = int(np.sum(p_m & o_m))
        tn = int(np.sum((~p_m) & (~o_m)))
        fp = int(np.sum(p_m & (~o_m)))
        fn = int(np.sum((~p_m) & o_m))
        cm = _confusion_metrics(tp, tn, fp, fn)

        # Per-epoch tracked satellite counts (vectorized bincount)
        m_obs = m & obs_arr
        if np.any(m_obs):
            ep_counts = np.bincount(ep_inv[m_obs], minlength=n_ep)
        else:
            ep_counts = np.zeros(n_ep, dtype=np.int32)
        mean_sats = round(float(np.mean(ep_counts)), 1)
        min_sats = int(np.min(ep_counts)) if ep_counts.size else 0
        outage_pct = round(100.0 * float(np.mean(ep_counts < 4)), 1)

        # Per-epoch PDOP on tracked satellites above cutoff
        pdop_vals: list[float] = []
        if np.any(m_obs):
            ep_obs_idx = ep_inv[m_obs]
            az_obs = az_arr[m_obs]
            el_obs = el_arr[m_obs]
            order = np.argsort(ep_obs_idx, kind="mergesort")
            ep_sorted = ep_obs_idx[order]
            az_sorted = az_obs[order]
            el_sorted = el_obs[order]
            starts = np.searchsorted(ep_sorted, dop_ep_indices, side="left")
            ends = np.searchsorted(ep_sorted, dop_ep_indices, side="right")
            for st_i, en_i in zip(starts, ends):
                if (en_i - st_i) >= 4:
                    pd_v = _fast_pdop_np(az_sorted[st_i:en_i], el_sorted[st_i:en_i])
                    if pd_v is not None:
                        pdop_vals.append(pd_v)

        mean_pdop = round(float(np.mean(pdop_vals)), 2) if pdop_vals else None
        pdop_le3_pct = round(100.0 * float(np.mean(np.asarray(pdop_vals) <= 3.0)), 1) if pdop_vals else 0.0

        mean_cn0 = None
        weak_cn0_pct = None
        if has_cn0:
            m_c = m_obs & valid_cn0_all
            if np.any(m_c):
                c_vals = cn0_arr[m_c]
                mean_cn0 = round(float(np.mean(c_vals)), 1)
                weak_cn0_pct = round(100.0 * float(np.mean(c_vals < 32.0)), 1)

        rows.append(
            {
                "cutoff_deg": int(round(c_deg)) if abs(c_deg - round(c_deg)) < 1e-6 else round(c_deg, 1),
                "tp": cm["tp"],
                "tn": cm["tn"],
                "fp": cm["fp"],
                "fn": cm["fn"],
                "total": cm["total"],
                "accuracy_pct": cm["accuracy_pct"],
                "precision_pct": cm["precision_pct"],
                "recall_pct": cm["recall_pct"],
                "f1_pct": cm["f1_pct"],
                "mean_sats": mean_sats,
                "min_sats": min_sats,
                "outage_pct": outage_pct,
                "mean_pdop": mean_pdop,
                "pdop_le3_pct": pdop_le3_pct,
                "mean_cn0_dbhz": mean_cn0,
                "weak_cn0_pct": weak_cn0_pct,
            }
        )

    # Optimal cutoff selection: highest F1 among cutoffs with mean_sats >= 6.0 and outage_pct < 5.0
    eligible = [r for r in rows if r["total"] > 0 and r["mean_sats"] >= 6.0 and r["outage_pct"] < 5.0]
    pool = eligible if eligible else [r for r in rows if r["total"] > 0]
    if pool:
        best = max(
            pool,
            key=lambda r: (
                float(r["f1_pct"]),
                -(float(r["mean_pdop"]) if r["mean_pdop"] is not None else 99.0),
                -float(r["cutoff_deg"]),
            ),
        )
        rec_c = best["cutoff_deg"]
        pd_txt = f"{best['mean_pdop']:.2f}" if best["mean_pdop"] is not None else "—"
        cn0_sfx_sl = f", delež šibkih signalov = {best['weak_cn0_pct']:.1f} %" if best["weak_cn0_pct"] is not None else ""
        cn0_sfx_en = f", weak signals = {best['weak_cn0_pct']:.1f}%" if best["weak_cn0_pct"] is not None else ""
        reason_sl = (
            f"Priporočeni optimalni kot odseka je {rec_c}° (F1 = {best['f1_pct']:.1f} %, "
            f"povp. {best['mean_sats']:.1f} satelitov, PDOP = {pd_txt}{cn0_sfx_sl})."
        )
        reason_en = (
            f"Recommended optimal cutoff angle is {rec_c}° (F1 = {best['f1_pct']:.1f}%, "
            f"mean {best['mean_sats']:.1f} satellites, PDOP = {pd_txt}{cn0_sfx_en})."
        )
    else:
        rec_c = None
        reason_sl = "Ni zadostnih opazovanj za določitev optimalnega kota odseka."
        reason_en = "Insufficient observations to determine an optimal cutoff angle."

    return {
        "ok": True,
        "has_cn0": has_cn0,
        "rows": rows,
        "df": pd.DataFrame(rows),
        "recommended_cutoff_deg": rec_c,
        "reason_sl": reason_sl,
        "reason_en": reason_en,
    }


def build_sensitivity_csv(sens_result: dict[str, Any]) -> bytes:
    """Export cutoff sensitivity metrics as UTF-8-BOM CSV."""
    df = sens_result.get("df")
    if df is None or getattr(df, "empty", True):
        return b""
    return df.to_csv(index=False).encode("utf-8-sig")


def build_sensitivity_latex(
    sens_result: dict[str, Any],
    *,
    caption: str = "Analiza občutljivosti kota odseka (5°–30°) pri validaciji 3D modela ovir z meritvami RINEX.",
    label: str = "tab:cutoff_sensitivity",
) -> str:
    """Generate a publication-ready LaTeX booktabs table, bolding the recommended optimal row."""
    rows = sens_result.get("rows") or []
    has_cn0 = bool(sens_result.get("has_cn0", False))
    rec_c = sens_result.get("recommended_cutoff_deg")

    def _fmt(val: Any, fmt: str, bold: bool = False) -> str:
        s = "--" if (val is None or (isinstance(val, float) and not math.isfinite(val))) else fmt.format(val)
        return f"\\textbf{{{s}}}" if bold else s

    if has_cn0:
        col_spec = "r r r r r r r"
        header = (
            r"Cutoff [$^\circ$] & Točnost [\%] & $F_1$ [\%] & Povp.\ sat. & PDOP & "
            r"Povp.\ $C/N_0$ [dB-Hz] & Šibki $<32$ [\%] \\"
        )
    else:
        col_spec = "r r r r r r"
        header = r"Cutoff [$^\circ$] & Točnost [\%] & $F_1$ [\%] & Povp.\ sat. & PDOP & Izpad $<4$ [\%] \\"

    lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        f"\\caption{{{caption}}}",
        f"\\label{{{label}}}",
        f"\\begin{{tabular}}{{{col_spec}}}",
        r"\toprule",
        header,
        r"\midrule",
    ]
    for r in rows:
        is_rec = (rec_c is not None) and (r.get("cutoff_deg") == rec_c)
        c_s = _fmt(r.get("cutoff_deg"), "{}$^\\circ$", bold=is_rec)
        acc_s = _fmt(r.get("accuracy_pct"), "{:.1f}", bold=is_rec)
        f1_s = _fmt(r.get("f1_pct"), "{:.1f}", bold=is_rec)
        sat_s = _fmt(r.get("mean_sats"), "{:.1f}", bold=is_rec)
        pd_s = _fmt(r.get("mean_pdop"), "{:.2f}", bold=is_rec)
        if has_cn0:
            cn0_s = _fmt(r.get("mean_cn0_dbhz"), "{:.1f}", bold=is_rec)
            wk_s = _fmt(r.get("weak_cn0_pct"), "{:.1f}", bold=is_rec)
            lines.append(f"{c_s} & {acc_s} & {f1_s} & {sat_s} & {pd_s} & {cn0_s} & {wk_s} \\\\")
        else:
            out_s = _fmt(r.get("outage_pct"), "{:.1f}", bold=is_rec)
            lines.append(f"{c_s} & {acc_s} & {f1_s} & {sat_s} & {pd_s} & {out_s} \\\\")
    lines.extend(
        [
            r"\bottomrule",
            r"\end{tabular}",
            r"\end{table}",
        ]
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 7. Dual-Frequency Code Multipath (MP1) Analysis Engine
# ---------------------------------------------------------------------------
def compute_multipath_analysis(
    records: Sequence[dict[str, Any]],
    horizon_mask_deg: Sequence[float] | np.ndarray,
    *,
    max_scatter_points: int = 12000,
) -> dict[str, Any]:
    """Compute dual-frequency MP1 multipath RMS across 3 obstacle zones, elevation/azimuth profiles & constellations."""
    hor_arr = np.asarray(horizon_mask_deg, dtype=np.float64) if horizon_mask_deg is not None else np.zeros(72, dtype=np.float64)

    az_l: list[float] = []
    el_l: list[float] = []
    mp_l: list[float] = []
    clr_l: list[float] = []
    zones: list[str] = []
    prns: list[str] = []
    consts: list[str] = []

    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        mv = rec.get("mp1_m")
        if mv is None:
            continue
        try:
            mv_f = float(mv)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(mv_f) or abs(mv_f) > 15.0:
            continue

        az_d = float(rec.get("az_deg", 0.0)) % 360.0
        el_d = float(rec.get("el_deg", 0.0))
        hor_d = float(rec["horizon_deg"]) if rec.get("horizon_deg") is not None else _horizon_at_azimuth(hor_arr, az_d)
        clr = el_d - hor_d
        if clr > 5.0:
            z_k = "clear_sky"
        elif clr >= -5.0:
            z_k = "edge_diffraction"
        else:
            z_k = "behind_obstacle"

        az_l.append(az_d)
        el_l.append(el_d)
        mp_l.append(mv_f)
        clr_l.append(clr)
        zones.append(z_k)
        prns.append(str(rec.get("prn") or ""))
        consts.append(str(rec.get("constellation") or ""))

    if not mp_l:
        return {
            "has_multipath": False,
            "count": 0,
            "mp1_rms_all_m": None,
            "mp1_p95_m": None,
            "high_mp_pct": 0.0,
            "mp1_rms_clear_m": None,
            "mp1_rms_edge_m": None,
            "mp1_rms_behind_m": None,
            "mp1_rms_obstacle_m": None,
            "zones": {},
            "elevation_profile_df": pd.DataFrame(),
            "azimuth_profile_df": pd.DataFrame(),
            "constellation_df": pd.DataFrame(),
            "scatter_points": {},
        }

    az_np = np.asarray(az_l, dtype=np.float32)
    el_np = np.asarray(el_l, dtype=np.float32)
    mp_np = np.asarray(mp_l, dtype=np.float32)
    abs_np = np.abs(mp_np)
    clr_np = np.asarray(clr_l, dtype=np.float32)
    zone_np = np.asarray(zones)
    const_np = np.asarray(consts)
    n_total = int(mp_np.size)

    def _rms(arr: np.ndarray) -> float | None:
        return round(float(np.sqrt(np.mean(arr.astype(np.float64) ** 2))), 3) if arr.size > 0 else None

    mp1_rms_all = _rms(mp_np)
    mp1_p95 = round(float(np.percentile(abs_np, 95)), 3)
    high_mp_pct = round(100.0 * float(np.mean(abs_np > 0.50)), 1)

    zone_stats: dict[str, dict[str, Any]] = {}
    for zk in ("clear_sky", "edge_diffraction", "behind_obstacle"):
        m_z = zone_np == zk
        vals_z = mp_np[m_z]
        zone_stats[zk] = {
            "count": int(vals_z.size),
            "rms_m": _rms(vals_z),
            "p95_m": round(float(np.percentile(np.abs(vals_z), 95)), 3) if vals_z.size else None,
            "high_mp_pct": round(100.0 * float(np.mean(np.abs(vals_z) > 0.50)), 1) if vals_z.size else None,
        }

    m_obst = zone_np != "clear_sky"
    mp1_rms_clear = zone_stats["clear_sky"]["rms_m"]
    mp1_rms_edge = zone_stats["edge_diffraction"]["rms_m"]
    mp1_rms_behind = zone_stats["behind_obstacle"]["rms_m"]
    mp1_rms_obstacle = _rms(mp_np[m_obst])

    # Elevation-binned MP1 RMS (5° bins, 0°–90°)
    el_rows: list[dict[str, Any]] = []
    for b0 in range(0, 90, 5):
        m_b = (el_np >= b0) & (el_np < b0 + 5)
        if np.any(m_b):
            vb = mp_np[m_b]
            el_rows.append(
                {
                    "el_center_deg": b0 + 2.5,
                    "mp1_rms_m": _rms(vb),
                    "count": int(vb.size),
                }
            )
    elevation_profile_df = pd.DataFrame(el_rows)

    # Azimuthal MP1 RMS profile (15° sectors, 0°–360°)
    az_rows: list[dict[str, Any]] = []
    for a0 in range(0, 360, 15):
        a_mid = a0 + 7.5
        m_a = (az_np >= a0) & (az_np < a0 + 15)
        hor_mid = _horizon_at_azimuth(hor_arr, a_mid) if hor_arr.size else 0.0
        va = mp_np[m_a]
        az_rows.append(
            {
                "az_center_deg": a_mid,
                "mp1_rms_m": _rms(va),
                "horizon_el_deg": round(float(hor_mid), 1),
                "count": int(va.size),
            }
        )
    azimuth_profile_df = pd.DataFrame(az_rows)

    # Per-constellation table
    c_rows: list[dict[str, Any]] = []
    for c_name in ("GPS", "GLONASS", "Galileo", "BeiDou"):
        m_c = const_np == c_name
        n_c = int(np.sum(m_c))
        if n_c == 0:
            continue
        vc = mp_np[m_c]
        m_cc = m_c & (zone_np == "clear_sky")
        m_co = m_c & (zone_np != "clear_sky")
        c_rows.append(
            {
                "Konstelacija": c_name,
                "N opazovanj": n_c,
                "MP1 RMS [m]": _rms(vc),
                "Prosto nebo [m]": _rms(mp_np[m_cc]),
                "Ob/za oviro [m]": _rms(mp_np[m_co]),
                ">0.5 m [%]": round(100.0 * float(np.mean(np.abs(vc) > 0.50)), 1),
            }
        )
    constellation_df = pd.DataFrame(c_rows)

    # Compact decimated scatter payload (<= 12,000 points)
    if n_total > int(max_scatter_points):
        sel_idx = np.unique(np.linspace(0, n_total - 1, int(max_scatter_points)).round().astype(int))
    else:
        sel_idx = np.arange(n_total, dtype=int)

    scatter_points = {
        "prn": [prns[int(i)] for i in sel_idx],
        "constellation": [consts[int(i)] for i in sel_idx],
        "az_deg": az_np[sel_idx].tolist(),
        "el_deg": el_np[sel_idx].tolist(),
        "mp1_m": np.round(mp_np[sel_idx], 3).tolist(),
        "mp1_abs_m": np.round(abs_np[sel_idx], 3).tolist(),
        "clearance_deg": np.round(clr_np[sel_idx], 1).tolist(),
        "zone": [zones[int(i)] for i in sel_idx],
    }

    return {
        "has_multipath": True,
        "count": n_total,
        "mp1_rms_all_m": mp1_rms_all,
        "mp1_p95_m": mp1_p95,
        "high_mp_pct": high_mp_pct,
        "mp1_rms_clear_m": mp1_rms_clear,
        "mp1_rms_edge_m": mp1_rms_edge,
        "mp1_rms_behind_m": mp1_rms_behind,
        "mp1_rms_obstacle_m": mp1_rms_obstacle,
        "zones": zone_stats,
        "elevation_profile_df": elevation_profile_df,
        "azimuth_profile_df": azimuth_profile_df,
        "constellation_df": constellation_df,
        "scatter_points": scatter_points,
    }


# ---------------------------------------------------------------------------
# 8. Multi-Station Comparative Benchmark (CSV & LaTeX booktabs Exporters)
# ---------------------------------------------------------------------------
def _clean_opt_float(val: Any, ndigits: int = 2) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return round(f, ndigits) if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def extract_station_benchmark_record(
    *,
    label: str,
    lat: float | None,
    lon: float | None,
    svf_pct: float | None,
    mean_obst_deg: float | None,
    mean_pdop: float | None,
    val_result: dict[str, Any] | None = None,
    cutoff_deg: float | None = None,
) -> dict[str, Any]:
    """Build a lightweight (< 1 KB) flat JSON-safe benchmark snapshot for one GNSS/RINEX station."""
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    clean_lbl = str(label or "Stojišče").strip()[:64] or "Stojišče"
    rec_id = f"st_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')[:18]}"

    accuracy_pct = None
    f1_pct = None
    mean_cn0_clear_db = None
    attenuation_edge_db = None
    weak_cn0_pct = None
    mp1_rms_all_m = None
    mp1_rms_obst_m = None
    eff_cutoff = _clean_opt_float(cutoff_deg, 1)
    eff_pdop = _clean_opt_float(mean_pdop, 2)

    if isinstance(val_result, dict):
        ov = val_result.get("overall") or {}
        accuracy_pct = _clean_opt_float(ov.get("accuracy_pct"), 1)
        f1_pct = _clean_opt_float(ov.get("f1_pct"), 1)
        if eff_cutoff is None:
            eff_cutoff = _clean_opt_float(val_result.get("elev_mask_deg"), 1)
        if eff_pdop is None:
            eff_pdop = _clean_opt_float(val_result.get("mean_rinex_pdop") or val_result.get("mean_pred_pdop"), 2)

        cn0 = val_result.get("cn0_analysis")
        if isinstance(cn0, dict) and cn0.get("has_cn0"):
            z_clr = (cn0.get("zones") or {}).get("clear_sky") or {}
            mean_cn0_clear_db = _clean_opt_float(z_clr.get("mean_cn0") or cn0.get("mean_cn0_all"), 1)
            attenuation_edge_db = _clean_opt_float(cn0.get("attenuation_edge_db"), 1)
            weak_cn0_pct = _clean_opt_float(cn0.get("weak_signal_pct"), 1)

        mp1 = val_result.get("multipath_analysis")
        if isinstance(mp1, dict) and mp1.get("has_multipath"):
            mp1_rms_all_m = _clean_opt_float(mp1.get("mp1_rms_all_m"), 3)
            mp1_rms_obst_m = _clean_opt_float(mp1.get("mp1_rms_obstacle_m"), 3)

    return {
        "id": rec_id,
        "label": clean_lbl,
        "lat": _clean_opt_float(lat, 6),
        "lon": _clean_opt_float(lon, 6),
        "svf_pct": _clean_opt_float(svf_pct, 1),
        "mean_obst_deg": _clean_opt_float(mean_obst_deg, 1),
        "mean_pdop": eff_pdop,
        "accuracy_pct": accuracy_pct,
        "f1_pct": f1_pct,
        "mean_cn0_clear_db": mean_cn0_clear_db,
        "attenuation_edge_db": attenuation_edge_db,
        "weak_cn0_pct": weak_cn0_pct,
        "mp1_rms_all_m": mp1_rms_all_m,
        "mp1_rms_obst_m": mp1_rms_obst_m,
        "cutoff_deg": eff_cutoff,
        "timestamp": now_iso,
    }


_BENCHMARK_CSV_COLS = [
    "label",
    "lat",
    "lon",
    "svf_pct",
    "mean_obst_deg",
    "mean_pdop",
    "accuracy_pct",
    "f1_pct",
    "mean_cn0_clear_db",
    "attenuation_edge_db",
    "weak_cn0_pct",
    "mp1_rms_all_m",
    "mp1_rms_obst_m",
    "cutoff_deg",
    "timestamp",
]


def build_benchmark_csv(records: Sequence[dict[str, Any]]) -> bytes:
    """Export multi-station benchmark records as UTF-8-BOM CSV."""
    rows = [
        {c: (r.get(c) if r.get(c) is not None else "") for c in _BENCHMARK_CSV_COLS}
        for r in (records or [])
        if isinstance(r, dict)
    ]
    df = pd.DataFrame(rows, columns=_BENCHMARK_CSV_COLS)
    return df.to_csv(index=False).encode("utf-8-sig")


def _escape_latex_text(text: str) -> str:
    rep = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
    }
    out = str(text)
    for k, v in rep.items():
        out = out.replace(k, v)
    return out


def build_benchmark_latex(
    records: Sequence[dict[str, Any]],
    *,
    caption: str = "Primerjalna analiza GNSS kakovosti, validacije RINEX, jakosti signala ($C/N_0$) in večpotnosti ($\\text{MP}_1$) na več stojiščih.",
    label: str = "tab:station_benchmark",
) -> str:
    """Generate a thesis-ready LaTeX booktabs comparative table across multiple stations."""
    recs = [r for r in (records or []) if isinstance(r, dict)]
    if not recs:
        return ""

    # Identify best station by highest F1 (fallback: highest SVF) for subtle bold emphasis
    best_idx: int | None = None
    f1_cands = [(i, float(r["f1_pct"])) for i, r in enumerate(recs) if r.get("f1_pct") is not None]
    if f1_cands:
        best_idx = max(f1_cands, key=lambda x: x[1])[0]
    else:
        svf_cands = [(i, float(r["svf_pct"])) for i, r in enumerate(recs) if r.get("svf_pct") is not None]
        if svf_cands:
            best_idx = max(svf_cands, key=lambda x: x[1])[0]

    def _fmt(val: Any, fmt: str, bold: bool = False) -> str:
        if val is None or (isinstance(val, float) and not math.isfinite(val)):
            return "—"
        s = fmt.format(val)
        return f"\\textbf{{{s}}}" if bold else s

    lines = [
        r"\begin{table}[htbp]",
        r"\centering",
        r"\small",
        f"\\caption{{{caption}}}",
        f"\\label{{{label}}}",
        r"\begin{tabular}{l r r r r r r r r}",
        r"\toprule",
        r"Stojišče & SVF [\%] & Ovire [$^\circ$] & PDOP & Točnost [\%] & $F_1$ [\%] & $C/N_0$ [dB-Hz] & $\text{MP}_1$ [m] & $\text{MP}_{1,\text{ov}}$ [m] \\",
        r"\midrule",
    ]
    for idx, r in enumerate(recs):
        is_best = (best_idx is not None) and (idx == best_idx)
        lbl_tex = _escape_latex_text(str(r.get("label") or f"Stojišče {idx + 1}"))
        if is_best:
            lbl_tex = f"\\textbf{{{lbl_tex}}}"
        row_cells = [
            lbl_tex,
            _fmt(r.get("svf_pct"), "{:.1f}", bold=is_best),
            _fmt(r.get("mean_obst_deg"), "{:.1f}", bold=is_best),
            _fmt(r.get("mean_pdop"), "{:.2f}", bold=is_best),
            _fmt(r.get("accuracy_pct"), "{:.1f}", bold=is_best),
            _fmt(r.get("f1_pct"), "{:.1f}", bold=is_best),
            _fmt(r.get("mean_cn0_clear_db"), "{:.1f}", bold=is_best),
            _fmt(r.get("mp1_rms_all_m"), "{:.2f}", bold=is_best),
            _fmt(r.get("mp1_rms_obst_m"), "{:.2f}", bold=is_best),
        ]
        lines.append(" & ".join(row_cells) + r" \\")
    lines.extend(
        [
            r"\bottomrule",
            r"\end{tabular}",
            r"\end{table}",
        ]
    )
    return "\n".join(lines) + "\n"




