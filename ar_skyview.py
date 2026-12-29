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
    pitch_overrides: dict[int, float] = {}
    exif_overrides: list[dict[str, Any]] = []
    filenames: list[str] = []
    pitches: list[float] = []
    horizon_pitches: list[float] = []
    capture_ids: list[str] = []
    photos_for_office: list[dict[str, Any]] = []
    sector_records_pending: list[dict[str, Any]] = []

    target_dir: Path | None = None
    if user_dir is not None:
        target_dir = Path(user_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

    for idx, item in enumerate(raw_captures):
        if not isinstance(item, dict):
            continue
        clean_b64_raw = item.get("clean_jpg_b64") or item.get("jpg_b64") or ""
        ar_b64_raw = item.get("ar_jpg_b64") or ""
        jpg_bytes = _decode_b64_jpeg(clean_b64_raw)
        if not jpg_bytes:
            continue
        ar_jpg_bytes = _decode_b64_jpeg(ar_b64_raw) if ar_b64_raw else b""

        sec_idx = int(item.get("sector_idx", idx))
        az_val = float(item.get("azimuth_deg", (idx * 360.0) / max(1, len(raw_captures)))) % 360.0
        pitch_val = max(0.0, min(89.0, float(item.get("pitch_deg", 32.0))))
        raw_svf = item.get("ar_svf_pct")
        svf_val: float | None = None
        if raw_svf is not None:
            try:
                svf_f = float(raw_svf)
                if svf_f == svf_f:
                    svf_val = round(max(0.0, min(100.0, svf_f)), 1)
            except (TypeError, ValueError):
                svf_val = None

        cid = _sanitize_id(f"{batch_id}_s{sec_idx + 1}")
        fname = f"{cid}_clean.jpg"
        tier_lbl = "↑" if (str(item.get("tier") or "") == "upper" or pitch_val > 50.0) else ""
        note_str = f"360° #{sec_idx + 1} {tier_lbl}(AZ {az_val:.0f}°, EL {pitch_val:.0f}°)".strip()

        out_i = len(photo_bytes_list)
        photo_bytes_list.append(jpg_bytes)
        az_overrides[out_i] = round(az_val, 1)
        pitch_overrides[out_i] = round(pitch_val, 1)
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
        if pitch_val <= 50.0:
            horizon_pitches.append(pitch_val)
        capture_ids.append(cid)
        sector_records_pending.append(
            {
                "cid": cid,
                "note_str": note_str,
                "az_val": round(az_val, 1),
                "pitch_val": round(pitch_val, 1),
                "svf_val": svf_val,
                "clean_bytes": jpg_bytes,
                "ar_bytes": ar_jpg_bytes,
                "clean_b64": clean_b64_raw,
                "ar_b64": ar_b64_raw,
            }
        )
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

    pitches_ref = sorted(horizon_pitches) if horizon_pitches else sorted(pitches)
    median_pitch = float(pitches_ref[len(pitches_ref) // 2])

    from sky_photo import segment_sky_and_obstacles, stitch_multi_sky_photos

    stitch_res = stitch_multi_sky_photos(
        photo_bytes_list,
        sensitivity=float(sensitivity),
        pitch_deg=median_pitch,
        lens_preset="custom",
        custom_hfov_deg=hfov_deg,
        photo_azimuth_overrides=az_overrides,
        photo_pitch_overrides=pitch_overrides,
        exif_overrides=exif_overrides,
        filenames=filenames,
    )
    stitch_svf_fallback = round(float(stitch_res.get("svf_pct", 0.0)), 1)

    # Persist individual captures with DISTINCT clean + AR overlay JPEGs and real measured SVF
    for rec_p in sector_records_pending:
        cid = rec_p["cid"]
        clean_b = rec_p["clean_bytes"]
        ar_b = rec_p["ar_bytes"]
        eff_svf = rec_p["svf_val"] if rec_p["svf_val"] is not None else stitch_svf_fallback

        # If an older client batch lacked a distinct ar_jpg_b64, synthesize an obstacle overlay JPEG
        # rather than silently duplicating the raw clean image!
        if not ar_b or ar_b == clean_b:
            try:
                seg_fb = segment_sky_and_obstacles(
                    clean_b,
                    photo_mode="standard_phone",
                    sensitivity=float(sensitivity),
                    hfov_deg=hfov_deg,
                    pitch_deg=rec_p["pitch_val"],
                    out_size=480,
                )
                ov_fb = seg_fb.get("overlay_jpeg_bytes") or b""
                if ov_fb:
                    ar_b = ov_fb
                if rec_p["svf_val"] is None and seg_fb.get("svf_pct") is not None:
                    eff_svf = round(float(seg_fb["svf_pct"]), 1)
            except Exception:
                if not ar_b:
                    ar_b = clean_b

        single_payload = {
            "capture_id": cid,
            "timestamp_utc": ts_iso,
            "planned_date": planned_date,
            "sim_time_min": sim_time_min,
            "lat": lat,
            "lon": lon,
            "azimuth_deg": rec_p["az_val"],
            "pitch_deg": rec_p["pitch_val"],
            "hfov_deg": round(hfov_deg, 1),
            "ar_svf_pct": eff_svf,
            "clean_bytes": clean_b,
            "ar_bytes": ar_b,
        }
        if target_dir is not None:
            meta = _build_capture_metadata(single_payload, note=rec_p["note_str"])
            (target_dir / f"{cid}_clean.jpg").write_bytes(clean_b)
            (target_dir / f"{cid}_ar.jpg").write_bytes(ar_b)
            (target_dir / f"{cid}.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            save_field_capture(
                single_payload,
                username=username,
                guest_store=guest_store,
                note=rec_p["note_str"],
                base_users_dir=base_users_dir,
                sync_github=sync_github,
            )

    hor_raw = stitch_res.get("horizon_deg")
    horizon_list = [round(float(x), 1) for x in hor_raw] if hor_raw is not None else [0.0] * 360
    pano_ov = stitch_res.get("stitched_panorama_overlay_jpeg") or b""
    polar_ov = stitch_res.get("overlay_jpeg_bytes") or stitch_res.get("polar_jpeg_bytes") or b""

    # Encode clean stitched 360° equirectangular panorama JPEG for portable ZIP & Dome Viewer
    pano_clean = b""
    pano_rgb = stitch_res.get("stitched_panorama_rgb")
    if pano_rgb is not None:
        try:
            from PIL import Image as _PilImg

            _buf_clean = io.BytesIO()
            _PilImg.fromarray(pano_rgb, mode="RGB").save(_buf_clean, format="JPEG", quality=84)
            pano_clean = _buf_clean.getvalue()
        except Exception:
            pano_clean = pano_ov
    if not pano_clean:
        pano_clean = pano_ov

    return {
        "ok": True,
        "batch_id": batch_id,
        "timestamp_utc": ts_iso,
        "planned_date": planned_date,
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "alt_m": round(float(batch_payload.get("alt_m", 300.0)), 1),
        "hfov_deg": round(hfov_deg, 1),
        "pitch_deg": round(median_pitch, 1),
        "photo_count": len(photo_bytes_list),
        "capture_ids": capture_ids,
        "stitched_panorama_clean": pano_clean,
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


def export_360_field_package_zip(g360_res: dict[str, Any]) -> bytes:
    """Export a portable Field-to-Office 360° ZIP package (< 2 MB).

    Contents:
      - ``manifest.json`` (coordinates, timestamp, planned_date, HFOV, SVF, 360° horizon_deg, sectors)
      - ``panorama_360.jpg`` (clean stitched 360° panorama)
      - ``panorama_360_overlay.jpg`` (stitched 360° panorama with red/yellow obstacle mask)
      - ``polar_skyplot.jpg`` (polar Skyplot preview)
      - ``raw_sectors/sector_01.jpg ... sector_NN.jpg`` (individual clean sector photos)
    """
    if not isinstance(g360_res, dict):
        raise ValueError("Neveljaven slovar rezultatov 360° zajema.")

    hor_raw = g360_res.get("horizon_deg") or [0.0] * 360
    horizon_360 = [round(float(x), 1) for x in hor_raw]
    if len(horizon_360) < 360:
        horizon_360 = (horizon_360 + [0.0] * 360)[:360]
    elif len(horizon_360) > 360:
        horizon_360 = horizon_360[:360]

    photos_list = list(g360_res.get("photos_for_office") or [])
    sectors_meta: list[dict[str, Any]] = []

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i, p in enumerate(photos_list):
            if not isinstance(p, dict):
                continue
            b_img = p.get("bytes") or b""
            fname = f"raw_sectors/sector_{i + 1:02d}.jpg"
            if b_img:
                zf.writestr(fname, b_img)
            sectors_meta.append(
                {
                    "sector_idx": i,
                    "filename": fname,
                    "capture_id": str(p.get("capture_id") or f"sector_{i + 1:02d}"),
                    "azimuth_deg": round(float(p.get("azimuth_deg", (i * 360.0) / max(1, len(photos_list)))), 1),
                    "pitch_deg": round(float(p.get("pitch_deg", g360_res.get("pitch_deg", 34.0))), 1),
                    "hfov_deg": round(float(p.get("hfov_deg", g360_res.get("hfov_deg", 68.0))), 1),
                    "note": str(p.get("note") or ""),
                }
            )

        manifest = {
            "version": 1,
            "lat": round(float(g360_res.get("lat", 46.0569)), 6),
            "lon": round(float(g360_res.get("lon", 14.5058)), 6),
            "alt_m": round(float(g360_res.get("alt_m", 300.0)), 1),
            "captured_utc": str(g360_res.get("timestamp_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
            "planned_date": str(g360_res.get("planned_date") or ""),
            "hfov_deg": round(float(g360_res.get("hfov_deg", 68.0)), 1),
            "pitch_deg": round(float(g360_res.get("pitch_deg", 34.0)), 1),
            "svf_pct": round(float(g360_res.get("svf_pct", 0.0)), 1),
            "mean_obstacle_elev_deg": round(float(g360_res.get("mean_obstacle_elev_deg", 0.0)), 1),
            "covered_azimuth_deg": round(float(g360_res.get("covered_azimuth_deg", 360.0)), 1),
            "horizon_deg": horizon_360,
            "sectors": sectors_meta,
        }
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

        pano_clean = g360_res.get("stitched_panorama_clean") or g360_res.get("stitched_panorama_overlay") or b""
        pano_ov = g360_res.get("stitched_panorama_overlay") or pano_clean
        polar_img = g360_res.get("polar_skyplot_img") or b""

        if pano_clean:
            zf.writestr("panorama_360.jpg", pano_clean)
        if pano_ov:
            zf.writestr("panorama_360_overlay.jpg", pano_ov)
        if polar_img:
            zf.writestr("polar_skyplot.jpg", polar_img)

    return buf.getvalue()


def load_360_field_package_zip(zip_bytes: bytes) -> dict[str, Any]:
    """Load and validate a portable 360° Field Package (``.zip``) for instant office GNSS analysis."""
    if not zip_bytes:
        return {"ok": False, "message": "Prazna ZIP datoteka."}

    try:
        import numpy as np

        with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
            names = set(zf.namelist())
            if "manifest.json" not in names:
                return {"ok": False, "message": "ZIP paket ne vsebuje datoteke `manifest.json`."}
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))

            hor_raw = manifest.get("horizon_deg")
            if not isinstance(hor_raw, list) or len(hor_raw) < 36:
                return {"ok": False, "message": "Neveljavna maska obzorja (`horizon_deg`) v `manifest.json`."}
            hor_arr = np.asarray([float(x) for x in hor_raw[:360]], dtype=np.float32)
            if hor_arr.size < 360:
                hor_arr = np.resize(hor_arr, 360)
            hor_arr = np.clip(np.nan_to_num(hor_arr, nan=0.0), 0.0, 89.5)

            pano_clean = zf.read("panorama_360.jpg") if "panorama_360.jpg" in names else b""
            pano_ov = zf.read("panorama_360_overlay.jpg") if "panorama_360_overlay.jpg" in names else pano_clean
            polar_img = zf.read("polar_skyplot.jpg") if "polar_skyplot.jpg" in names else b""
            if not pano_clean:
                pano_clean = pano_ov

            raw_sectors: list[dict[str, Any]] = []
            for i, s_meta in enumerate(manifest.get("sectors") or []):
                if not isinstance(s_meta, dict):
                    continue
                fn = str(s_meta.get("filename") or f"raw_sectors/sector_{i + 1:02d}.jpg")
                b_sec = zf.read(fn) if fn in names else b""
                raw_sectors.append(
                    {
                        "sector_idx": int(s_meta.get("sector_idx", i)),
                        "filename": fn,
                        "name": Path(fn).name,
                        "bytes": b_sec,
                        "azimuth_deg": float(s_meta.get("azimuth_deg", 0.0)),
                        "pitch_deg": float(s_meta.get("pitch_deg", manifest.get("pitch_deg", 34.0))),
                        "hfov_deg": float(s_meta.get("hfov_deg", manifest.get("hfov_deg", 68.0))),
                        "note": str(s_meta.get("note") or ""),
                    }
                )

            lat = round(float(manifest.get("lat", 46.0569)), 6)
            lon = round(float(manifest.get("lon", 14.5058)), 6)
            alt_m = round(float(manifest.get("alt_m", 300.0)), 1)
            svf_pct = round(float(manifest.get("svf_pct", 0.0)), 1)
            mean_obs_el = round(float(manifest.get("mean_obstacle_elev_deg", float(np.mean(hor_arr)))), 1)
            cov_az = round(float(manifest.get("covered_azimuth_deg", 360.0)), 1)
            hfov_deg = round(float(manifest.get("hfov_deg", 68.0)), 1)
            pitch_deg = round(float(manifest.get("pitch_deg", 34.0)), 1)

            # Drop-in sky_photo result dict (ready for gnss_plan.py with ZERO re-stitching!)
            sky_photo_res = {
                "photo_mode": "multi_photo_360",
                "is_360": True,
                "photo_count": max(1, len(raw_sectors)),
                "horizon_deg": hor_arr,
                "observed_sector_mask": np.ones(360, dtype=bool),
                "svf_pct": svf_pct,
                "mean_obstacle_elev_deg": mean_obs_el,
                "covered_azimuth_deg": cov_az,
                "detected_hfov_deg": hfov_deg,
                "pitch_deg": pitch_deg,
                "overlay_jpeg_bytes": polar_img or pano_ov,
                "polar_jpeg_bytes": polar_img or pano_clean,
                "stitched_panorama_overlay_jpeg": pano_ov,
                "stitched_panorama_clean_jpeg": pano_clean,
                "alignment_label_sl": "Uvožen 360° terenski paket (.zip) — brez ponovnega sestavljanja",
                "alignment_label_en": "Imported 360° field package (.zip) — zero re-stitching",
                "source_package": True,
            }

            return {
                "ok": True,
                "manifest": manifest,
                "lat": lat,
                "lon": lon,
                "alt_m": alt_m,
                "captured_utc": str(manifest.get("captured_utc") or ""),
                "planned_date": str(manifest.get("planned_date") or ""),
                "hfov_deg": hfov_deg,
                "pitch_deg": pitch_deg,
                "svf_pct": svf_pct,
                "mean_obstacle_elev_deg": mean_obs_el,
                "covered_azimuth_deg": cov_az,
                "horizon_deg": [round(float(x), 1) for x in hor_arr.tolist()],
                "panorama_360_bytes": pano_clean,
                "panorama_360_overlay_bytes": pano_ov,
                "polar_skyplot_bytes": polar_img,
                "raw_sectors": raw_sectors,
                "sky_photo_res": sky_photo_res,
            }
    except Exception as exc:
        return {"ok": False, "message": f"Napaka pri branju 360° ZIP paketa: {exc}"}


load_360_field_package = load_360_field_package_zip


def build_dome_viewer_html(
    *,
    panorama_jpg_bytes: bytes,
    horizon_deg: list[float],
    epoch_satellites: list[list[dict[str, Any]]],
    svf_pct: float = 100.0,
    elev_mask_deg: float = 10.0,
    planned_date: str = "",
    init_time_min: int = 720,
    lang: str = "sl",
) -> str:
    """Build a self-contained 60 FPS Interactive 360° Panorama Dome Viewer HTML with animated GNSS satellites."""
    pano_b64 = base64.b64encode(panorama_jpg_bytes).decode("ascii") if panorama_jpg_bytes else ""
    hor_360 = [round(float(x), 1) for x in (horizon_deg or [0.0] * 360)]
    if len(hor_360) < 360:
        hor_360 = (hor_360 + [0.0] * 360)[:360]
    else:
        hor_360 = hor_360[:360]

    # Compact per-epoch satellite arrays: [[prn, const_code, az, el], ...] for lightweight HTML
    const_code_map = {"GPS": "G", "GLONASS": "R", "Galileo": "E", "BeiDou": "C"}
    compact_epochs: list[list[list[Any]]] = []
    for ep in epoch_satellites or []:
        row: list[list[Any]] = []
        for s in ep or []:
            el_v = float(s.get("el_deg", -1.0))
            if el_v < 0.0:
                continue
            prn = str(s.get("prn") or "")
            cc = const_code_map.get(str(s.get("constellation") or "GPS"), "G")
            row.append([prn, cc, round(float(s.get("az_deg", 0.0)), 1), round(el_v, 1)])
        compact_epochs.append(row)

    payload_json = json.dumps(
        {
            "lang": "en" if str(lang).lower() == "en" else "sl",
            "pano_b64": pano_b64,
            "horizon_deg": hor_360,
            "epochs": compact_epochs,
            "svf_pct": round(float(svf_pct), 1),
            "elev_mask_deg": round(float(elev_mask_deg), 1),
            "planned_date": str(planned_date or ""),
            "init_time_min": int(init_time_min) % 1440,
        },
        separators=(",", ":"),
    )

    return f"""<!DOCTYPE html>
<html lang="{ 'en' if str(lang).lower() == 'en' else 'sl' }">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
  * {{ box-sizing: border-box; user-select: none; }}
  html, body {{ margin:0; padding:0; background:#0b1220; color:#f8fafc; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; overflow:hidden; }}
  #dome-root {{ position:relative; width:100%; height:510px; border-radius:12px; overflow:hidden; border:1px solid rgba(148,163,184,0.3); background:#0f172a; touch-action:none; }}
  #dome-canvas {{ position:absolute; inset:0; width:100%; height:100%; display:block; cursor:grab; }}
  #dome-canvas:active {{ cursor:grabbing; }}
  .top-hud {{ position:absolute; top:8px; left:8px; right:8px; display:flex; justify-content:space-between; align-items:center; gap:6px; pointer-events:none; z-index:10; flex-wrap:wrap; }}
  .pill {{ background:rgba(15,23,42,0.82); backdrop-filter:blur(8px); border:1px solid rgba(148,163,184,0.3); border-radius:999px; padding:5px 11px; font-size:12px; font-weight:600; display:inline-flex; align-items:center; gap:6px; white-space:nowrap; }}
  .pill-btn {{ pointer-events:auto; cursor:pointer; color:#f8fafc; }}
  .pill-btn.on {{ background:rgba(153,27,27,0.86); border-color:rgba(248,113,113,0.8); }}
  .bot-bar {{ position:absolute; left:8px; right:8px; bottom:8px; height:44px; display:flex; align-items:center; gap:8px; background:rgba(15,23,42,0.86); backdrop-filter:blur(10px); border:1px solid rgba(148,163,184,0.32); border-radius:12px; padding:4px 10px; z-index:12; }}
  .b-btn {{ appearance:none; border:1px solid rgba(56,189,248,0.65); background:rgba(14,116,144,0.88); color:#f8fafc; border-radius:8px; padding:5px 11px; font-size:12px; font-weight:700; cursor:pointer; white-space:nowrap; }}
  .b-btn.playing {{ background:rgba(180,83,9,0.92); border-color:#fbbf24; }}
  .clock {{ min-width:44px; text-align:center; font-size:12.5px; font-weight:700; font-variant-numeric:tabular-nums; color:#bae6fd; }}
  input[type="range"] {{ flex:1; accent-color:#38bdf8; cursor:pointer; }}
  .dot {{ width:7px; height:7px; border-radius:50%; display:inline-block; margin-right:2px; }}
</style>
</head>
<body>
<div id="dome-root">
  <canvas id="dome-canvas"></canvas>
  <div class="top-hud">
    <div class="pill" id="hud-info">AZ 180° · EL +30° · 🛰️ 0/0 · SVF --%</div>
    <div style="display:flex;gap:6px;align-items:center;">
      <div class="pill" style="font-size:11px;">
        <span><i class="dot" style="background:#3b82f6"></i>GPS</span>
        <span><i class="dot" style="background:#ef4444"></i>GLO</span>
        <span><i class="dot" style="background:#f59e0b"></i>GAL</span>
        <span><i class="dot" style="background:#10b981"></i>BDS</span>
        <span style="color:#fca5a5;">✕</span>
      </div>
      <button type="button" class="pill pill-btn on" id="btn-shade">🚧 Maska</button>
    </div>
  </div>
  <div class="bot-bar">
    <button type="button" class="b-btn" id="btn-play">▶ Animiraj dan</button>
    <span class="clock" id="lbl-clock">12:00</span>
    <input type="range" id="slider-time" min="0" max="1435" step="5" value="720" />
    <span style="font-size:11px;color:#cbd5e1;white-space:nowrap;" id="lbl-date"></span>
  </div>
</div>
<script>
(function() {{
  "use strict";
  const DATA = {payload_json};
  const D2R = Math.PI / 180, R2D = 180 / Math.PI;
  const COLORS = {{ G:"#3b82f6", R:"#ef4444", E:"#f59e0b", C:"#10b981" }};
  const isEn = DATA.lang === "en";

  const root = document.getElementById("dome-root");
  const canvas = document.getElementById("dome-canvas");
  const ctx = canvas.getContext("2d");
  const hudInfo = document.getElementById("hud-info");
  const btnShade = document.getElementById("btn-shade");
  const btnPlay = document.getElementById("btn-play");
  const lblClock = document.getElementById("lbl-clock");
  const sliderTime = document.getElementById("slider-time");
  const lblDate = document.getElementById("lbl-date");

  lblDate.textContent = DATA.planned_date ? "📅 " + DATA.planned_date : "";
  btnShade.textContent = isEn ? "🚧 Mask" : "🚧 Maska";
  btnPlay.textContent = isEn ? "▶ Animate day" : "▶ Animiraj dan";

  let yaw = 180.0, pitch = 30.0, hfov = 78.0;
  let showShade = true, playing = false, timeMin = DATA.init_time_min || 720, lastMs = 0;
  let dragging = false, lastX = 0, lastY = 0;
  sliderTime.value = String(Math.floor(timeMin / 5) * 5);

  const panoImg = new Image();
  let panoReady = false;
  if (DATA.pano_b64) {{
    panoImg.onload = () => {{ panoReady = true; }};
    panoImg.src = "data:image/jpeg;base64," + DATA.pano_b64;
  }}

  function normAz(d) {{ let v = d % 360; return v < 0 ? v + 360 : v; }}
  function deltaAz(a, b) {{ return ((a - b + 540) % 360) - 180; }}
  function fmtClock(m) {{
    const w = ((Math.round(m) % 1440) + 1440) % 1440;
    return String(Math.floor(w / 60)).padStart(2, "0") + ":" + String(w % 60).padStart(2, "0");
  }}
  function getHor(az) {{
    const idx = Math.floor(normAz(az)) % 360;
    return Number(DATA.horizon_deg[idx] || 0);
  }}
  function vecNorm(v) {{ const l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0]/l, v[1]/l, v[2]/l]; }}
  function vecDot(a, b) {{ return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]; }}
  function vecCross(a, b) {{ return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]; }}
  function azElToENU(az, el) {{ const a = az*D2R, e = el*D2R, ce = Math.cos(e); return [ce*Math.sin(a), ce*Math.cos(a), Math.sin(e)]; }}

  function buildBasis() {{
    const f = azElToENU(yaw, pitch);
    const upRef = Math.abs(f[2]) > 0.985 ? [-Math.sin(yaw*D2R), -Math.cos(yaw*D2R), 0] : [0, 0, 1];
    const r = vecNorm(vecCross(f, upRef));
    const u = vecNorm(vecCross(r, f));
    return {{ f, r, u }};
  }}
  function project(az, el, W, H, basis) {{
    const s = azElToENU(az, el);
    const cz = vecDot(s, basis.f);
    if (cz <= 0.05) return null;
    const cx = vecDot(s, basis.r) / cz;
    const cy = vecDot(s, basis.u) / cz;
    const fPx = (W * 0.5) / Math.tan((hfov * 0.5) * D2R);
    return {{ x: W * 0.5 + cx * fPx, y: H * 0.5 - cy * fPx }};
  }}

  function getInterpolatedSats(curMin) {{
    const eps = DATA.epochs;
    if (!eps || eps.length === 0) return [];
    const step = 1440 / eps.length;
    const pos = ((curMin % 1440) + 1440) % 1440 / step;
    const i0 = Math.floor(pos) % eps.length;
    const i1 = (i0 + 1) % eps.length;
    const frac = pos - Math.floor(pos);
    const map1 = new Map();
    for (const s of eps[i1]) map1.set(s[0], s);
    const out = [];
    for (const s0 of eps[i0]) {{
      const s1 = map1.get(s0[0]);
      if (s1) {{
        out.push({{
          prn: s0[0], cc: s0[1],
          az: normAz(s0[2] + deltaAz(s1[2], s0[2]) * frac),
          el: s0[3] + (s1[3] - s0[3]) * frac,
        }});
      }} else {{
        out.push({{ prn: s0[0], cc: s0[1], az: s0[2], el: s0[3] }});
      }}
    }}
    return out;
  }}

  function render(nowMs) {{
    const rect = root.getBoundingClientRect();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const W = Math.max(300, Math.round(rect.width)), H = Math.max(320, Math.round(rect.height));
    if (canvas.width !== Math.round(W*dpr) || canvas.height !== Math.round(H*dpr)) {{
      canvas.width = Math.round(W*dpr); canvas.height = Math.round(H*dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }}

    if (playing) {{
      if (!lastMs) lastMs = nowMs;
      timeMin = (timeMin + ((nowMs - lastMs) / 1000) * 45.0) % 1440;
      lastMs = nowMs;
      sliderTime.value = String(Math.floor(timeMin / 5) * 5);
    }}
    lblClock.textContent = fmtClock(timeMin);

    const basis = buildBasis();
    ctx.clearRect(0, 0, W, H);

    // 1. Background sky gradient + cylindrical/equirectangular 360° panorama strips
    const gSky = ctx.createLinearGradient(0, 0, 0, H);
    gSky.addColorStop(0, "#0f172a"); gSky.addColorStop(0.6, "#1e3a8a"); gSky.addColorStop(1, "#334155");
    ctx.fillStyle = gSky; ctx.fillRect(0, 0, W, H);

    if (panoReady && panoImg.naturalWidth > 0) {{
      const pw = panoImg.naturalWidth, ph = panoImg.naturalHeight;
      const cols = 90;
      const colW = W / cols;
      const fPx = (W * 0.5) / Math.tan((hfov * 0.5) * D2R);
      for (let i = 0; i < cols; i++) {{
        const sx = (i + 0.5) * colW;
        const nx = (sx - W * 0.5) / fPx;
        const ray = vecNorm([
          basis.f[0] + nx * basis.r[0],
          basis.f[1] + nx * basis.r[1],
          basis.f[2] + nx * basis.r[2],
        ]);
        const az = normAz(Math.atan2(ray[0], ray[1]) * R2D);
        const pTop = project(az, 90, W, H, basis);
        const pBot = project(az, 0, W, H, basis);
        const y0 = pTop ? pTop.y : -H * 0.5;
        const y1 = pBot ? pBot.y : H * 1.4;
        if (y1 <= y0) continue;
        const srcX = (az / 360) * pw;
        const srcW = Math.max(1, pw / 180);
        ctx.drawImage(panoImg, Math.min(pw - srcW, srcX), 0, srcW, ph, i * colW, y0, colW + 1.2, y1 - y0);
      }}
    }}

    // 2. Translucent red obstacle shading + yellow 360° horizon line
    ctx.beginPath();
    let started = false;
    const horPts = [];
    for (let k = 0; k <= 120; k++) {{
      const az = normAz(yaw - hfov * 0.7 + (hfov * 1.4 * k) / 120);
      const p = project(az, getHor(az), W, H, basis);
      if (!p) continue;
      horPts.push(p);
      if (!started) {{ ctx.moveTo(p.x, p.y); started = true; }}
      else {{ ctx.lineTo(p.x, p.y); }}
    }}
    if (showShade && horPts.length > 1) {{
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(horPts[0].x, H);
      for (const p of horPts) ctx.lineTo(p.x, p.y);
      ctx.lineTo(horPts[horPts.length - 1].x, H);
      ctx.closePath();
      ctx.fillStyle = "rgba(220, 38, 38, 0.30)";
      ctx.fill();
      ctx.restore();
    }}
    if (horPts.length > 1) {{
      ctx.beginPath();
      ctx.moveTo(horPts[0].x, horPts[0].y);
      for (let i = 1; i < horPts.length; i++) ctx.lineTo(horPts[i].x, horPts[i].y);
      ctx.strokeStyle = "#FACC15"; ctx.lineWidth = 2.2; ctx.stroke();
    }}

    // 3. Elevation grid (0°, 15°, 30°, 45°, 60°, 75°) & Cardinal Labels
    ctx.font = "11px sans-serif"; ctx.textAlign = "left"; ctx.textBaseline = "middle";
    for (const el of [0, 15, 30, 45, 60, 75]) {{
      ctx.strokeStyle = el === 0 ? "rgba(250,204,21,0.55)" : "rgba(226,232,240,0.22)";
      ctx.setLineDash(el === 0 ? [] : [4, 4]);
      ctx.beginPath();
      let st = false, lblPt = null;
      for (let a = 0; a <= 360; a += 6) {{
        const p = project(a, el, W, H, basis);
        if (!p) {{ st = false; continue; }}
        if (!st) {{ ctx.moveTo(p.x, p.y); st = true; }} else {{ ctx.lineTo(p.x, p.y); }}
        if (!lblPt && p.x >= 8 && p.x <= 60 && p.y >= 46 && p.y <= H - 60) lblPt = p;
      }}
      ctx.stroke(); ctx.setLineDash([]);
      if (lblPt) {{ ctx.fillStyle = "#e2e8f0"; ctx.fillText(el + "°", 8, lblPt.y - 7); }}
    }}
    const cards = isEn ? [[0,"N"],[90,"E"],[180,"S"],[270,"W"]] : [[0,"S (0°)"],[90,"V"],[180,"J"],[270,"Z"]];
    ctx.textAlign = "center"; ctx.font = "bold 11.5px sans-serif";
    for (const [az, lbl] of cards) {{
      const p0 = project(az, 0, W, H, basis);
      if (p0 && p0.x >= 16 && p0.x <= W - 16 && p0.y >= 40 && p0.y <= H - 56) {{
        ctx.fillStyle = az === 0 ? "#f87171" : "#f8fafc";
        ctx.fillText(lbl, p0.x, p0.y + 13);
      }}
    }}

    // 4. Satellites (visible glowing vs blocked red X)
    const sats = getInterpolatedSats(timeMin);
    let visCount = 0, totCount = 0;
    for (const s of sats) {{
      const obsEl = Math.max(Number(DATA.elev_mask_deg || 10), getHor(s.az));
      const blocked = s.el < obsEl;
      totCount++;
      if (!blocked) visCount++;
      const pt = project(s.az, s.el, W, H, basis);
      if (!pt || pt.x < -20 || pt.x > W + 20 || pt.y < -20 || pt.y > H + 20) continue;
      const col = COLORS[s.cc] || "#38bdf8";
      if (!blocked) {{
        ctx.save(); ctx.shadowColor = col; ctx.shadowBlur = 10;
        ctx.beginPath(); ctx.arc(pt.x, pt.y, 11, 0, Math.PI * 2); ctx.fillStyle = col; ctx.fill();
        ctx.restore();
        ctx.lineWidth = 1.8; ctx.strokeStyle = "#fff"; ctx.stroke();
        ctx.fillStyle = "#fff"; ctx.font = "bold 9.5px sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillText(s.prn, pt.x, pt.y);
      }} else {{
        ctx.beginPath(); ctx.arc(pt.x, pt.y, 9, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(185,28,28,0.75)"; ctx.fill();
        ctx.lineWidth = 1.4; ctx.strokeStyle = "rgba(254,202,202,0.85)"; ctx.stroke();
        ctx.strokeStyle = "#fff"; ctx.lineWidth = 1.7;
        ctx.beginPath();
        ctx.moveTo(pt.x - 3.5, pt.y - 3.5); ctx.lineTo(pt.x + 3.5, pt.y + 3.5);
        ctx.moveTo(pt.x + 3.5, pt.y - 3.5); ctx.lineTo(pt.x - 3.5, pt.y + 3.5);
        ctx.stroke();
        ctx.fillStyle = "rgba(254,202,202,0.92)"; ctx.font = "bold 9px sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "top";
        ctx.fillText(s.prn, pt.x, pt.y + 10);
      }}
    }}

    hudInfo.textContent = `AZ ${{Math.round(yaw)}}° · EL +${{Math.round(pitch)}}° · 🛰️ ${{visCount}}/${{totCount}} · SVF ${{DATA.svf_pct.toFixed(1)}}%`;
    requestAnimationFrame(render);
  }}

  canvas.addEventListener("pointerdown", (e) => {{ dragging = true; lastX = e.clientX; lastY = e.clientY; canvas.setPointerCapture(e.pointerId); }});
  canvas.addEventListener("pointermove", (e) => {{
    if (!dragging) return;
    const dx = e.clientX - lastX, dy = e.clientY - lastY;
    lastX = e.clientX; lastY = e.clientY;
    yaw = normAz(yaw - dx * 0.28);
    pitch = Math.max(0, Math.min(89, pitch + dy * 0.22));
  }});
  canvas.addEventListener("pointerup", () => {{ dragging = false; }});
  canvas.addEventListener("pointercancel", () => {{ dragging = false; }});

  btnShade.addEventListener("click", () => {{
    showShade = !showShade;
    btnShade.classList.toggle("on", showShade);
  }});
  btnPlay.addEventListener("click", () => {{
    playing = !playing;
    lastMs = 0;
    btnPlay.classList.toggle("playing", playing);
    btnPlay.textContent = playing ? (isEn ? "⏸ Pause" : "⏸ Pavza") : (isEn ? "▶ Animate day" : "▶ Animiraj dan");
  }});
  sliderTime.addEventListener("input", () => {{
    playing = false;
    btnPlay.classList.remove("playing");
    btnPlay.textContent = isEn ? "▶ Animate day" : "▶ Animiraj dan";
    timeMin = parseFloat(sliderTime.value) || 0;
  }});

  requestAnimationFrame(render);
}})();
</script>
</body>
</html>"""


def _get_smtp_config() -> dict[str, Any] | None:
    """Read optional SMTP settings from environment variables or st.secrets."""
    def _read_key(k: str) -> str:
        val = os.environ.get(k, "")
        if val:
            return str(val).strip()
        try:
            import streamlit as _st
            if hasattr(_st, "secrets") and k in _st.secrets:
                return str(_st.secrets[k]).strip()
        except Exception:
            pass
        return ""

    host = _read_key("SMTP_HOST")
    user = _read_key("SMTP_USER")
    password = _read_key("SMTP_PASSWORD")
    port_raw = _read_key("SMTP_PORT") or "587"
    from_addr = _read_key("SMTP_FROM") or user
    if not (host and user and password):
        return None
    try:
        port = int(port_raw)
    except Exception:
        port = 587
    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "from_addr": from_addr,
    }


def is_smtp_configured() -> bool:
    """Return True if SMTP_HOST, SMTP_USER, and SMTP_PASSWORD are configured."""
    return _get_smtp_config() is not None


def build_360_package_email_message(
    to_email: str,
    zip_bytes: bytes,
    zip_filename: str,
    *,
    station_lat: float | None = None,
    station_lon: float | None = None,
    svf_pct: float | None = None,
    from_email: str | None = None,
    lang: str = "sl",
):
    """Build a standard MIME multipart EmailMessage with the 360° field .zip package attached."""
    from email.message import EmailMessage

    msg = EmailMessage()
    sender = str(from_email or "noreply@geosatplan.local").strip()
    recipient = str(to_email or "").strip()
    msg["From"] = sender
    msg["To"] = recipient
    if lang == "sl":
        msg["Subject"] = f"GeoSat Plan — 360° terenski paket ({zip_filename})"
        lines = [
            "Pozdravljeni,",
            "",
            f"v priponki je 360° terenski paket ({zip_filename}) iz aplikacije GeoSat Plan.",
        ]
        if station_lat is not None and station_lon is not None:
            lines.append(f"Koordinate stojišča (WGS84): {station_lat:.6f}°, {station_lon:.6f}°")
        if svf_pct is not None:
            lines.append(f"Odprtost neba (SVF): {svf_pct:.1f} %")
        lines.extend(
            [
                "",
                "Paket lahko v pisarni uvozite neposredno v GeoSat Plan (GNSS planiranje -> Terenski AR SkyView -> Uvozi 360° terenski paket .zip).",
            ]
        )
    else:
        msg["Subject"] = f"GeoSat Plan — 360° Field Package ({zip_filename})"
        lines = [
            "Hello,",
            "",
            f"Attached is your 360° field package ({zip_filename}) from GeoSat Plan.",
        ]
        if station_lat is not None and station_lon is not None:
            lines.append(f"Station coordinates (WGS84): {station_lat:.6f}°, {station_lon:.6f}°")
        if svf_pct is not None:
            lines.append(f"Sky View Factor (SVF): {svf_pct:.1f}%")
        lines.extend(
            [
                "",
                "You can import this package directly in GeoSat Plan (GNSS Planning -> Field AR SkyView -> Import 360° field package .zip).",
            ]
        )
    msg.set_content("\n".join(lines))
    msg.add_attachment(
        bytes(zip_bytes),
        maintype="application",
        subtype="zip",
        filename=str(zip_filename or "geosat_360_package.zip"),
    )
    return msg


def send_360_package_email_smtp(
    to_email: str,
    zip_bytes: bytes,
    zip_filename: str,
    *,
    station_lat: float | None = None,
    station_lon: float | None = None,
    svf_pct: float | None = None,
    lang: str = "sl",
) -> dict[str, Any]:
    """Send the 360° .zip package as a real MIME attachment using configured SMTP credentials."""
    import smtplib

    cfg = _get_smtp_config()
    if not cfg:
        return {
            "ok": False,
            "message": (
                "SMTP strežnik ni nastavljen (manjkajo SMTP_HOST, SMTP_USER, SMTP_PASSWORD v Secrets)."
                if lang == "sl"
                else "SMTP server is not configured (missing SMTP_HOST, SMTP_USER, SMTP_PASSWORD in Secrets)."
            ),
        }
    recipient = str(to_email or "").strip()
    if "@" not in recipient or "." not in recipient.split("@")[-1]:
        return {
            "ok": False,
            "message": ("Vnesite veljaven e-poštni naslov." if lang == "sl" else "Please enter a valid email address."),
        }
    if not zip_bytes:
        return {
            "ok": False,
            "message": ("ZIP paket je prazen." if lang == "sl" else "ZIP package is empty."),
        }
    try:
        msg = build_360_package_email_message(
            to_email=recipient,
            zip_bytes=zip_bytes,
            zip_filename=zip_filename,
            station_lat=station_lat,
            station_lon=station_lon,
            svf_pct=svf_pct,
            from_email=cfg["from_addr"],
            lang=lang,
        )
        if int(cfg["port"]) == 465:
            with smtplib.SMTP_SSL(cfg["host"], int(cfg["port"]), timeout=15) as srv:
                srv.login(cfg["user"], cfg["password"])
                srv.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=15) as srv:
                srv.starttls()
                srv.login(cfg["user"], cfg["password"])
                srv.send_message(msg)
        return {
            "ok": True,
            "message": (
                f"Paket {zip_filename} je bil uspešno poslan na {recipient}."
                if lang == "sl"
                else f"Package {zip_filename} was sent to {recipient}."
            ),
        }
    except Exception as exc:
        return {
            "ok": False,
            "message": (
                f"Pošiljanje e-pošte ni uspelo: {exc}"
                if lang == "sl"
                else f"Failed to send email: {exc}"
            ),
        }



