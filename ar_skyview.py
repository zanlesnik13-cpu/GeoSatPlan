"""Terenski AR SkyView component + persistent field capture storage & ZIP export helpers.

Designed for strict 1 GB RAM hygiene on Streamlit Community Cloud:
- Client-side canvas compression caps captured photos to max 1280 px wide, JPEG q=0.82 (~120–220 KB).
- Persistent captures are capped at <= 20 per user/project (`MAX_FIELD_CAPTURES = 20`).
- AR video recording runs 100% client-side in the browser via `MediaRecorder` and downloads
  directly to the user's phone — zero video blobs ever enter server RAM.
"""

from __future__ import annotations

import base64
import csv
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
from typing import Any
import zipfile

from geodezija_crs import EPSG_D96TM, EPSG_WGS84, transform_coords
from github_sync import github_push_file, is_github_sync_configured

_REPO_ROOT = Path(__file__).resolve().parent
_AR_COMPONENT_DIR = _REPO_ROOT / "components" / "ar_skyview"
USERS_DIR = _REPO_ROOT / "data" / "users"

MAX_FIELD_CAPTURES = 20
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")

_ar_component_func = None


def _get_ar_component():
    """Lazily declare the Streamlit custom component pointing to ``components/ar_skyview``."""
    global _ar_component_func
    if _ar_component_func is None:
        import streamlit.components.v1 as components

        _ar_component_func = components.declare_component(
            "geosat_ar_skyview",
            path=str(_AR_COMPONENT_DIR),
        )
    return _ar_component_func


def render_ar_skyview(
    *,
    lat: float,
    lon: float,
    planned_date: str,
    sim_time_min: int,
    satellites: list[dict[str, Any]],
    horizon_deg: list[float] | None = None,
    ar_svf_pct: float = 100.0,
    hfov_deg: float = 68.0,
    elev_mask_deg: float = 10.0,
    init_azimuth_deg: float = 180.0,
    init_pitch_deg: float = 35.0,
    lang: str = "sl",
    key: str = "ws4_ar_skyview",
) -> dict[str, Any] | None:
    """Render the live AR SkyView component and return any capture event dict."""
    comp = _get_ar_component()
    return comp(
        lat=float(lat),
        lon=float(lon),
        planned_date=str(planned_date or ""),
        sim_time_min=int(sim_time_min),
        satellites=satellites,
        horizon_deg=[round(float(x), 1) for x in (horizon_deg or [])],
        ar_svf_pct=round(float(ar_svf_pct), 1),
        hfov_deg=round(float(hfov_deg), 1),
        elev_mask_deg=round(float(elev_mask_deg), 1),
        init_azimuth_deg=round(float(init_azimuth_deg), 1),
        init_pitch_deg=round(float(init_pitch_deg), 1),
        lang="en" if str(lang).lower() == "en" else "sl",
        key=key,
        default=None,
    )


def _sanitize_id(raw: str) -> str:
    clean = _SAFE_ID_RE.sub("_", str(raw or "").strip()).strip("_.")
    if not clean:
        clean = "ar_" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return clean[:64]


def _get_user_captures_dir(username: str, *, base_users_dir: Path | None = None) -> Path:
    safe_user = _sanitize_id(str(username or "").lower())
    root = base_users_dir if base_users_dir is not None else USERS_DIR
    return root / safe_user / "field_captures"


def _decode_b64_jpeg(b64_str: str | None) -> bytes:
    if not b64_str:
        return b""
    s = str(b64_str).strip()
    if "," in s and s.lower().startswith("data:"):
        s = s.split(",", 1)[1]
    try:
        return base64.b64decode(s)
    except Exception:
        return b""


def _compute_d96(lat: float, lon: float) -> tuple[float | None, float | None]:
    try:
        e_val, n_val = transform_coords(float(lon), float(lat), EPSG_WGS84, EPSG_D96TM)
        return round(float(e_val), 2), round(float(n_val), 2)
    except Exception:
        return None, None


def _build_capture_metadata(payload: dict[str, Any], *, note: str = "") -> dict[str, Any]:
    cid = _sanitize_id(str(payload.get("capture_id") or ""))
    lat = float(payload.get("lat", 0.0))
    lon = float(payload.get("lon", 0.0))
    d96_e, d96_n = _compute_d96(lat, lon)
    return {
        "capture_id": cid,
        "timestamp_utc": str(payload.get("timestamp_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        "planned_date": str(payload.get("planned_date") or ""),
        "sim_time_min": int(payload.get("sim_time_min", 720)),
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "d96_e": d96_e,
        "d96_n": d96_n,
        "azimuth_deg": round(float(payload.get("azimuth_deg", 0.0)) % 360.0, 1),
        "pitch_deg": round(max(0.0, min(89.0, float(payload.get("pitch_deg", 35.0)))), 1),
        "hfov_deg": round(max(20.0, min(140.0, float(payload.get("hfov_deg", 68.0)))), 1),
        "ar_svf_pct": round(max(0.0, min(100.0, float(payload.get("ar_svf_pct", 0.0)))), 1),
        "visible_sat_count": int(payload.get("visible_sat_count", 0)),
        "total_sat_count": int(payload.get("total_sat_count", 0)),
        "note": str(note or payload.get("note") or "").strip()[:160],
    }


def save_field_capture(
    payload: dict[str, Any],
    *,
    username: str | None = None,
    guest_store: list[dict[str, Any]] | None = None,
    note: str = "",
    base_users_dir: Path | None = None,
    sync_github: bool = True,
    max_captures: int = MAX_FIELD_CAPTURES,
) -> dict[str, Any]:
    """Save a captured AR field photo pair (clean + annotated JPEG + JSON telemetry).

    Guards against duplicate saves on Streamlit reruns by checking ``capture_id``.
    Returns ``{"ok": bool, "status": str, "capture_id": str, "meta": dict, "message": str}``.
    """
    meta = _build_capture_metadata(payload, note=note)
    cid = meta["capture_id"]
    clean_bytes = _decode_b64_jpeg(payload.get("clean_jpg_b64")) or bytes(payload.get("clean_bytes") or b"")
    ar_bytes = _decode_b64_jpeg(payload.get("ar_jpg_b64")) or bytes(payload.get("ar_bytes") or b"")
    if not ar_bytes and clean_bytes:
        ar_bytes = clean_bytes
    if not clean_bytes and ar_bytes:
        clean_bytes = ar_bytes
    if not clean_bytes:
        return {"ok": False, "status": "empty", "capture_id": cid, "meta": meta, "message": "Empty image payload."}

    # Logged-in persistent storage: data/users/<username>/field_captures/
    if username and str(username).strip():
        cap_dir = _get_user_captures_dir(username, base_users_dir=base_users_dir)
        cap_dir.mkdir(parents=True, exist_ok=True)
        meta_path = cap_dir / f"{cid}.json"
        if meta_path.is_file():
            return {"ok": True, "status": "duplicate", "capture_id": cid, "meta": meta, "message": "Already saved."}
        existing = sorted(cap_dir.glob("*.json"))
        if len(existing) >= int(max_captures):
            return {
                "ok": False,
                "status": "limit_reached",
                "capture_id": cid,
                "meta": meta,
                "message": f"Capture limit reached ({max_captures}). Delete older captures to save new ones.",
            }
        clean_path = cap_dir / f"{cid}_clean.jpg"
        ar_path = cap_dir / f"{cid}_ar.jpg"
        clean_path.write_bytes(clean_bytes)
        ar_path.write_bytes(ar_bytes)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        if sync_github and base_users_dir is None and is_github_sync_configured():
            for p in (meta_path, clean_path, ar_path):
                try:
                    rel = p.resolve().relative_to(_REPO_ROOT.resolve()).as_posix()
                    github_push_file(rel, f"feat(ar-capture): save {p.name}", show_toast=False)
                except Exception:
                    pass

        return {"ok": True, "status": "saved", "capture_id": cid, "meta": meta, "message": "Saved to user profile."}

    # Guest session-state storage
    store = guest_store if guest_store is not None else []
    if any(str(item.get("capture_id")) == cid for item in store):
        return {"ok": True, "status": "duplicate", "capture_id": cid, "meta": meta, "message": "Already saved."}
    if len(store) >= int(max_captures):
        return {
            "ok": False,
            "status": "limit_reached",
            "capture_id": cid,
            "meta": meta,
            "message": f"Capture limit reached ({max_captures}). Delete older captures to save new ones.",
        }
    rec = dict(meta)
    rec["clean_bytes"] = clean_bytes
    rec["ar_bytes"] = ar_bytes
    store.insert(0, rec)
    return {"ok": True, "status": "saved", "capture_id": cid, "meta": meta, "message": "Saved to guest session."}


def list_field_captures(
    *,
    username: str | None = None,
    guest_store: list[dict[str, Any]] | None = None,
    base_users_dir: Path | None = None,
    include_bytes: bool = True,
) -> list[dict[str, Any]]:
    """Return saved field captures sorted newest-first."""
    if username and str(username).strip():
        cap_dir = _get_user_captures_dir(username, base_users_dir=base_users_dir)
        if not cap_dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for mp in sorted(cap_dir.glob("*.json"), reverse=True):
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
                cid = str(meta.get("capture_id") or mp.stem)
                rec = dict(meta)
                rec["capture_id"] = cid
                if include_bytes:
                    cp = cap_dir / f"{cid}_clean.jpg"
                    ap = cap_dir / f"{cid}_ar.jpg"
                    rec["clean_bytes"] = cp.read_bytes() if cp.is_file() else b""
                    rec["ar_bytes"] = ap.read_bytes() if ap.is_file() else b""
                items.append(rec)
            except Exception:
                continue
        items.sort(key=lambda r: str(r.get("timestamp_utc") or ""), reverse=True)
        return items

    store = guest_store if guest_store is not None else []
    out: list[dict[str, Any]] = []
    for r in store:
        if not isinstance(r, dict):
            continue
        rec = dict(r)
        if not include_bytes:
            rec.pop("clean_bytes", None)
            rec.pop("ar_bytes", None)
        out.append(rec)
    out.sort(key=lambda r: str(r.get("timestamp_utc") or ""), reverse=True)
    return out


def update_field_capture_note(
    capture_id: str,
    note: str,
    *,
    username: str | None = None,
    guest_store: list[dict[str, Any]] | None = None,
    base_users_dir: Path | None = None,
    sync_github: bool = False,
) -> bool:
    """Update the short user note for a saved capture."""
    cid = _sanitize_id(capture_id)
    clean_note = str(note or "").strip()[:160]
    if username and str(username).strip():
        cap_dir = _get_user_captures_dir(username, base_users_dir=base_users_dir)
        mp = cap_dir / f"{cid}.json"
        if not mp.is_file():
            return False
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
            if str(meta.get("note") or "") == clean_note:
                return True
            meta["note"] = clean_note
            mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            if sync_github and base_users_dir is None and is_github_sync_configured():
                rel = mp.resolve().relative_to(_REPO_ROOT.resolve()).as_posix()
                github_push_file(rel, f"chore(ar-capture): update note {cid}", show_toast=False)
            return True
        except Exception:
            return False

    store = guest_store if guest_store is not None else []
    for rec in store:
        if str(rec.get("capture_id")) == cid:
            rec["note"] = clean_note
            return True
    return False


def delete_field_capture(
    capture_id: str,
    *,
    username: str | None = None,
    guest_store: list[dict[str, Any]] | None = None,
    base_users_dir: Path | None = None,
) -> bool:
    """Delete a saved field capture (JSON + clean JPEG + AR JPEG)."""
    cid = _sanitize_id(capture_id)
    if username and str(username).strip():
        cap_dir = _get_user_captures_dir(username, base_users_dir=base_users_dir)
        removed = False
        for suffix in (".json", "_clean.jpg", "_ar.jpg"):
            fp = cap_dir / f"{cid}{suffix}"
            if fp.is_file():
                try:
                    fp.unlink()
                    removed = True
                except OSError:
                    pass
        return removed

    if guest_store is not None:
        before = len(guest_store)
        guest_store[:] = [r for r in guest_store if str(r.get("capture_id")) != cid]
        return len(guest_store) < before
    return False


def build_field_captures_zip(captures: list[dict[str, Any]]) -> bytes:
    """Build an in-memory ZIP with clean JPEGs, AR JPEGs, and ``telemetry.csv`` for thesis appendices."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        csv_buf = io.StringIO()
        writer = csv.writer(csv_buf)
        writer.writerow(
            [
                "capture_id",
                "timestamp",
                "D96_E",
                "D96_N",
                "lat",
                "lon",
                "azimuth_deg",
                "pitch_deg",
                "ar_svf_pct",
                "note",
            ]
        )
        for rec in captures:
            cid = _sanitize_id(str(rec.get("capture_id") or ""))
            writer.writerow(
                [
                    cid,
                    rec.get("timestamp_utc", ""),
                    rec.get("d96_e", ""),
                    rec.get("d96_n", ""),
                    rec.get("lat", ""),
                    rec.get("lon", ""),
                    rec.get("azimuth_deg", ""),
                    rec.get("pitch_deg", ""),
                    rec.get("ar_svf_pct", ""),
                    rec.get("note", ""),
                ]
            )
            cb = rec.get("clean_bytes") or b""
            ab = rec.get("ar_bytes") or b""
            if cb:
                zf.writestr(f"{cid}_clean.jpg", cb)
            if ab:
                zf.writestr(f"{cid}_ar.jpg", ab)
        zf.writestr("telemetry.csv", csv_buf.getvalue().encode("utf-8"))
    return buf.getvalue()


def build_ar_satellites_payload(
    gnss_res: dict[str, Any] | None,
    epoch_idx: int | None = None,
) -> tuple[list[dict[str, Any]], list[float], float]:
    """Extract AR SkyView satellites + 360° horizon mask + SVF from an existing ``gnss_res`` dict."""
    if not isinstance(gnss_res, dict):
        return [], [], 100.0
    all_ep = gnss_res.get("all_epoch_sats") or []
    horizon_raw = gnss_res.get("horizon_deg")
    hor_list = [float(x) for x in horizon_raw] if horizon_raw is not None else []
    svf_val = float((gnss_res.get("summary") or {}).get("svf_pct", 100.0))

    if not all_ep:
        return [], hor_list, svf_val

    idx = max(0, min(len(all_ep) - 1, int(epoch_idx if epoch_idx is not None else len(all_ep) // 2)))
    ep_sats = all_ep[idx] or []

    # Build short orbit arcs (±4 epochs around current epoch) per PRN
    arc_map: dict[str, list[list[float]]] = {}
    lo = max(0, idx - 4)
    hi = min(len(all_ep), idx + 5)
    for k in range(lo, hi):
        for s in all_ep[k] or []:
            prn = str(s.get("prn") or "")
            if not prn:
                continue
            el_d = float(s.get("el_deg", -1.0))
            if el_d >= 0.0:
                arc_map.setdefault(prn, []).append([round(float(s.get("az_deg", 0.0)), 1), round(el_d, 1)])

    out_sats: list[dict[str, Any]] = []
    for s in ep_sats:
        el_d = float(s.get("el_deg", -1.0))
        if el_d < 0.0:
            continue
        prn = str(s.get("prn") or "")
        out_sats.append(
            {
                "prn": prn,
                "constellation": str(s.get("constellation") or "GPS"),
                "az_deg": round(float(s.get("az_deg", 0.0)), 1),
                "el_deg": round(el_d, 1),
                "visible": bool(s.get("visible_real", True)),
                "arc": arc_map.get(prn, []),
            }
        )
    return out_sats, hor_list, svf_val


def process_guided_360_capture_batch(
    batch_payload: dict[str, Any],
    user_dir: Path | str | None = None,
    *,
    username: str | None = None,
    guest_store: list[dict[str, Any]] | None = None,
    base_users_dir: Path | None = None,
    sync_github: bool = False,
    sensitivity: float = 0.0,
) -> dict[str, Any]:
    """Save guided 360° AR sector captures and immediately stitch a 360° obstacle mask & polar Skyplot.

    Memory-safe for Streamlit Cloud (1 GB RAM): operates on client-compressed ``<= 960 px`` JPEGs
    and delegates to ``sky_photo.stitch_multi_sky_photos`` with exact guided sensor orientations.
    """
    if not isinstance(batch_payload, dict):
        return {"ok": False, "message": "Neveljaven paket 360° zajema."}

    batch_id = _sanitize_id(str(batch_payload.get("batch_id") or ""))
    ts_iso = str(batch_payload.get("timestamp_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    lat = float(batch_payload.get("lat", 46.0569))
    lon = float(batch_payload.get("lon", 14.5058))
    hfov_deg = max(35.0, min(125.0, float(batch_payload.get("hfov_deg", 68.0))))
    planned_date = str(batch_payload.get("planned_date") or "")
    sim_time_min = int(batch_payload.get("sim_time_min", 720))

    raw_captures = batch_payload.get("captures") or []
    if not isinstance(raw_captures, list) or len(raw_captures) < 3:
        return {"ok": False, "message": "Za sestavo 360° maske so potrebni vsaj 3 zajeti sektorji."}

    photo_bytes_list: list[bytes] = []
    az_overrides: dict[int, float] = {}
    exif_overrides: list[dict[str, Any]] = []
    filenames: list[str] = []
    pitches: list[float] = []
    capture_ids: list[str] = []
    photos_for_office: list[dict[str, Any]] = []

    target_dir: Path | None = None
    if user_dir is not None:
        target_dir = Path(user_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

    for idx, item in enumerate(raw_captures):
        if not isinstance(item, dict):
            continue
        jpg_bytes = _decode_b64_jpeg(item.get("jpg_b64") or item.get("clean_jpg_b64"))
        if not jpg_bytes:
            continue

        sec_idx = int(item.get("sector_idx", idx))
        az_val = float(item.get("azimuth_deg", (idx * 360.0) / max(1, len(raw_captures)))) % 360.0
        pitch_val = max(0.0, min(85.0, float(item.get("pitch_deg", 34.0))))
        cid = _sanitize_id(f"{batch_id}_s{sec_idx + 1}")
        fname = f"{cid}_clean.jpg"
        note_str = f"360° #{sec_idx + 1} (AZ {az_val:.0f}°)"

        # Persist individual capture (either to explicit user_dir, logged-in user folder, or guest_store)
        single_payload = {
            "capture_id": cid,
            "timestamp_utc": ts_iso,
            "planned_date": planned_date,
            "sim_time_min": sim_time_min,
            "lat": lat,
            "lon": lon,
            "azimuth_deg": round(az_val, 1),
            "pitch_deg": round(pitch_val, 1),
            "hfov_deg": round(hfov_deg, 1),
            "ar_svf_pct": 100.0,
            "clean_jpg_b64": item.get("jpg_b64") or item.get("clean_jpg_b64") or "",
            "ar_jpg_b64": item.get("jpg_b64") or item.get("clean_jpg_b64") or "",
        }
        if target_dir is not None:
            meta = _build_capture_metadata(single_payload, note=note_str)
            (target_dir / f"{cid}_clean.jpg").write_bytes(jpg_bytes)
            (target_dir / f"{cid}.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            save_field_capture(
                single_payload,
                username=username,
                guest_store=guest_store,
                note=note_str,
                base_users_dir=base_users_dir,
                sync_github=sync_github,
            )

        out_i = len(photo_bytes_list)
        photo_bytes_list.append(jpg_bytes)
        az_overrides[out_i] = round(az_val, 1)
        exif_overrides.append(
            {
                "has_gps": True,
                "lat": lat,
                "lon": lon,
                "altitude_m": None,
                "heading_deg": round(az_val, 1),
            }
        )
        filenames.append(fname)
        pitches.append(pitch_val)
        capture_ids.append(cid)
        photos_for_office.append(
            {
                "capture_id": cid,
                "name": fname,
                "bytes": jpg_bytes,
                "azimuth_deg": round(az_val, 1),
                "pitch_deg": round(pitch_val, 1),
                "hfov_deg": round(hfov_deg, 1),
                "lat": lat,
                "lon": lon,
                "note": note_str,
            }
        )

    if len(photo_bytes_list) < 3:
        return {"ok": False, "message": "Premalo veljavnih JPEG slik za sestavo 360° maske."}

    pitches_sorted = sorted(pitches)
    median_pitch = float(pitches_sorted[len(pitches_sorted) // 2])

    from sky_photo import stitch_multi_sky_photos

    stitch_res = stitch_multi_sky_photos(
        photo_bytes_list,
        sensitivity=float(sensitivity),
        pitch_deg=median_pitch,
        lens_preset="custom",
        custom_hfov_deg=hfov_deg,
        photo_azimuth_overrides=az_overrides,
        exif_overrides=exif_overrides,
        filenames=filenames,
    )

    hor_raw = stitch_res.get("horizon_deg")
    horizon_list = [round(float(x), 1) for x in hor_raw] if hor_raw is not None else [0.0] * 360
    pano_ov = stitch_res.get("stitched_panorama_overlay_jpeg") or b""
    polar_ov = stitch_res.get("overlay_jpeg_bytes") or stitch_res.get("polar_jpeg_bytes") or b""

    return {
        "ok": True,
        "batch_id": batch_id,
        "timestamp_utc": ts_iso,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "hfov_deg": round(hfov_deg, 1),
        "pitch_deg": round(median_pitch, 1),
        "photo_count": len(photo_bytes_list),
        "capture_ids": capture_ids,
        "stitched_panorama_overlay": pano_ov,
        "polar_skyplot_img": polar_ov,
        "horizon_deg": horizon_list,
        "svf_pct": round(float(stitch_res.get("svf_pct", 0.0)), 1),
        "mean_obstacle_elev_deg": round(float(stitch_res.get("mean_obstacle_elev_deg", 0.0)), 1),
        "covered_azimuth_deg": round(float(stitch_res.get("covered_azimuth_deg", 0.0)), 1),
        "alignment_label_sl": str(stitch_res.get("alignment_label_sl") or ""),
        "alignment_label_en": str(stitch_res.get("alignment_label_en") or ""),
        "photos_for_office": photos_for_office,
    }

