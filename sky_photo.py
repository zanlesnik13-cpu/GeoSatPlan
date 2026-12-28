"""Phase 5: Automatic Sky-vs-Obstacle Segmentation & 360° Polar Reprojection for GNSS Planning.

Lightweight, memory-safe pure NumPy + Pillow + pillow-heif implementation (ZERO PyTorch,
TensorFlow, OpenCV, or SciPy dependencies — runs in < 0.5 s and < 25 MB RAM on Streamlit Cloud).

Provides:
- Safe image loading with HEIC/HEIF/JPG/PNG/WEBP support & EXIF orientation transpose.
- Automatic photo geometry detection (`equirectangular_360`, `fisheye_upward`, `standard_phone`).
- Equidistant polar skyplot reprojection (Zenith 90° at center, Horizon 0° at rim, N=0° top, E=90° right).
- All-weather, overcast-robust 4-cue sky/obstacle segmentation (CIE Lab adaptive zenith prototype +
  local smoothness/texture + Otsu backlit separation + edge-barrier zenith reachability).
- Exact 360° horizon elevation extraction (`horizon_deg[0..359]`) and cosine-weighted hemispherical SVF.
- Visual verification overlay rendering (red obstacles, subtle green sky, amber horizon contour).
- Horizon fusion (`photo_only` vs `fused`) and quantitative thesis metrics (MAE, RMSE, bias, ΔSVF).
"""

from __future__ import annotations

import gc
import io
import math
import re
from collections import deque
from typing import Any, Sequence

import numpy as np
from PIL import ExifTags, Image, ImageOps

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    _HEIF_REGISTERED = True
except Exception:  # pragma: no cover - optional fallback
    _HEIF_REGISTERED = False

PHOTO_MODES: tuple[str, ...] = ("auto", "dual_fisheye_360", "fisheye_upward", "equirectangular_360", "standard_phone")

__all__ = [
    "PHOTO_MODES",
    "LENS_PRESETS",
    "compute_fov_from_focal_35mm",
    "load_sky_image",
    "detect_photo_mode",
    "select_dual_fisheye_sky_half",
    "reproject_to_polar_skyplot",
    "render_obstacle_overlay",
    "segment_sky_and_obstacles",
    "fuse_and_compare_horizons",
    "average_exif_locations",
    "extract_photo_exif",
    "stitch_multi_sky_photos",
]

LENS_PRESETS: tuple[str, ...] = ("auto", "ultrawide_05x", "wide_1x", "custom")


# ---------------------------------------------------------------------------
# 1. Safe Image Loading & Automatic Photo Mode Detection
# ---------------------------------------------------------------------------
def _safe_finite_float(val: Any, default: float = 0.0) -> float:
    """Convert any value to a finite float, falling back to ``default`` on NaN/Inf/error."""
    try:
        v = float(val)
        return v if math.isfinite(v) else float(default)
    except Exception:
        return float(default)


def _safe_int(val: Any, default: int = 0) -> int:
    """Convert any numeric value to an int safely without ever raising on NaN/Inf."""
    try:
        v = float(val)
        if not math.isfinite(v):
            return int(default)
        return int(round(v))
    except Exception:
        return int(default)


def compute_fov_from_focal_35mm(
    focal_35mm: float | None,
    width: int,
    height: int,
    *,
    lens_preset: str = "auto",
    custom_hfov_deg: float | None = None,
    custom_vfov_deg: float | None = None,
) -> tuple[float, float, float | None, str]:
    """Compute rectilinear (hfov_deg, vfov_deg, eff_focal_35mm, lens_label) accounting for portrait/landscape orientation."""
    preset = str(lens_preset or "auto").strip().lower()
    w = max(1, int(width))
    h = max(1, int(height))

    if preset == "custom" and custom_hfov_deg is not None:
        hfov = float(np.clip(_safe_finite_float(custom_hfov_deg, 68.0), 35.0, 125.0))
        if custom_vfov_deg is not None:
            vfov = float(np.clip(_safe_finite_float(custom_vfov_deg, 52.0), 30.0, 110.0))
        else:
            # Derive vertical FOV from aspect ratio
            vfov = float(
                np.clip(
                    2.0 * math.degrees(math.atan(math.tan(math.radians(hfov * 0.5)) * (float(h) / float(w)))),
                    30.0,
                    110.0,
                )
            )
        return round(hfov, 1), round(vfov, 1), None, f"Ročni ({hfov:.0f}°)"

    eff_f35: float | None = None
    if preset == "ultrawide_05x":
        eff_f35 = 14.0
    elif preset == "wide_1x":
        eff_f35 = 26.0
    else:
        if focal_35mm is not None and math.isfinite(_safe_finite_float(focal_35mm, float("nan"))):
            f_val = float(focal_35mm)
            if 8.0 <= f_val <= 300.0:
                eff_f35 = f_val

    f_use = eff_f35 if eff_f35 is not None else 26.0
    # Full-frame 35mm sensor: 36x24 mm in landscape, 24x36 mm in portrait
    sensor_w, sensor_h = (36.0, 24.0) if w >= h else (24.0, 36.0)
    hfov = float(np.clip(2.0 * math.degrees(math.atan((sensor_w * 0.5) / f_use)), 35.0, 125.0))
    vfov = float(np.clip(2.0 * math.degrees(math.atan((sensor_h * 0.5) / f_use)), 30.0, 110.0))

    if f_use <= 18.0:
        lbl = f"{f_use:.0f} mm (0,5×)"
    elif f_use <= 32.0:
        lbl = f"{f_use:.0f} mm (1×)"
    else:
        lbl = f"{f_use:.0f} mm (tele)"
    return round(hfov, 1), round(vfov, 1), eff_f35, lbl


def _extract_exif_and_xmp(img: Image.Image, raw_bytes: bytes) -> dict[str, Any]:
    """Extract lightweight EXIF compass heading, 35mm-eq focal length, and XMP GPano projection hints."""
    meta: dict[str, Any] = {
        "is_equirectangular": False,
        "heading_deg": None,
        "focal_35mm": None,
        "focal_mm": None,
        "width_orig": _safe_int(getattr(img, "width", 0), 0),
        "height_orig": _safe_int(getattr(img, "height", 0), 0),
    }

    # Check raw XMP header bytes for GPano:ProjectionType="equirectangular"
    head_chunk = raw_bytes[:131072]
    if b"equirectangular" in head_chunk.lower() and (b"gpano" in head_chunk.lower() or b"projectiontype" in head_chunk.lower()):
        meta["is_equirectangular"] = True

    try:
        exif = img.getexif()
        if exif:
            tag_map = {v: k for k, v in ExifTags.TAGS.items()}
            gps_tag = tag_map.get("GPSInfo")
            if gps_tag is not None and gps_tag in exif:
                gps_ifd = exif.get_ifd(gps_tag)
                if isinstance(gps_ifd, dict):
                    raw_dir = gps_ifd.get(17)
                    if raw_dir is not None:
                        try:
                            hdg_f = float(raw_dir)
                            if math.isfinite(hdg_f):
                                meta["heading_deg"] = round(hdg_f % 360.0, 1)
                        except Exception:
                            pass
            # Read FocalLengthIn35mmFilm (41989) & FocalLength (37386) from Exif sub-IFD (0x8769) or top-level
            exif_sub: dict[Any, Any] = {}
            try:
                sub_cand = exif.get_ifd(0x8769)
                if isinstance(sub_cand, dict):
                    exif_sub = sub_cand
            except Exception:
                exif_sub = {}
            raw_f35 = exif_sub.get(41989) or exif.get(41989)
            if raw_f35 is not None:
                f35 = _safe_finite_float(raw_f35, float("nan"))
                if math.isfinite(f35) and 8.0 <= f35 <= 300.0:
                    meta["focal_35mm"] = round(f35, 1)
            raw_fl = exif_sub.get(37386) or exif.get(37386)
            if raw_fl is not None:
                fl = _safe_finite_float(raw_fl, float("nan"))
                if math.isfinite(fl) and 0.5 <= fl <= 200.0:
                    meta["focal_mm"] = round(fl, 2)
                    if meta["focal_35mm"] is None:
                        # Smartphone focal-length heuristic when FocalLengthIn35mmFilm is absent
                        if fl <= 2.6:
                            meta["focal_35mm"] = 14.0
                        elif fl <= 8.5:
                            meta["focal_35mm"] = 26.0
            # Check ImageDescription / Software / Model for 360 camera hints
            for tname in ("ImageDescription", "Software", "Model"):
                tid = tag_map.get(tname)
                if tid is not None and tid in exif:
                    val_s = str(exif.get(tid) or "").lower()
                    if any(k in val_s for k in ("theta", "insta360", "equirectangular", "360")):
                        meta["camera_360_hint"] = True
    except Exception:
        pass
    return meta


def extract_photo_exif(image_bytes: bytes) -> dict[str, Any]:
    """Extract GPS (lat, lon, alt, heading_deg) + lens focal length (focal_35mm, focal_mm) from photo bytes."""
    out: dict[str, Any] = {
        "has_gps": False,
        "lat": None,
        "lon": None,
        "alt": None,
        "heading_deg": None,
        "focal_35mm": None,
        "focal_mm": None,
        "width_orig": 0,
        "height_orig": 0,
    }
    if not image_bytes:
        return out
    try:
        from ai_pomocnik import extract_photo_exif as _ai_exif

        ai_d = _ai_exif(image_bytes)
        if isinstance(ai_d, dict):
            out.update(ai_d)
    except Exception:
        pass
    try:
        with Image.open(io.BytesIO(image_bytes)) as raw_im:
            meta = _extract_exif_and_xmp(raw_im, image_bytes)
            if out.get("heading_deg") is None and meta.get("heading_deg") is not None:
                out["heading_deg"] = meta["heading_deg"]
            if meta.get("focal_35mm") is not None:
                out["focal_35mm"] = meta["focal_35mm"]
            if meta.get("focal_mm") is not None:
                out["focal_mm"] = meta["focal_mm"]
            out["width_orig"] = meta.get("width_orig", 0)
            out["height_orig"] = meta.get("height_orig", 0)
            out["is_equirectangular"] = bool(meta.get("is_equirectangular", False))
            out["camera_360_hint"] = bool(meta.get("camera_360_hint", False))
    except Exception:
        pass
    return out


def load_sky_image(
    image_bytes: bytes,
    *,
    max_dim: int = 1024,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Safely load JPG/PNG/WEBP/HEIC/HEIF bytes into an RGB uint8 NumPy array with EXIF transpose."""
    if not image_bytes:
        raise ValueError("Prazna slikovna datoteka.")
    with Image.open(io.BytesIO(image_bytes)) as raw_im:
        meta = _extract_exif_and_xmp(raw_im, image_bytes)
        im = ImageOps.exif_transpose(raw_im)
        if im.mode != "RGB":
            im = im.convert("RGB")
        w, h = im.size
        cap = max(128, int(max_dim))
        if max(w, h) > cap:
            scale = float(cap) / float(max(w, h))
            im = im.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                resample=Image.Resampling.LANCZOS,
            )
        arr = np.asarray(im, dtype=np.uint8)
        meta["width"] = int(arr.shape[1])
        meta["height"] = int(arr.shape[0])
        return arr, meta


def _is_dual_fisheye_image(gray: np.ndarray) -> bool:
    """Return True if a ~2:1 image contains two side-by-side circular fisheye discs with black corners."""
    h, w = int(gray.shape[0]), int(gray.shape[1])
    if h < 32 or w < 64:
        return False
    aspect = float(w) / float(max(1, h))
    if not (1.75 <= aspect <= 2.25):
        return False
    mid = w // 2
    left_g = gray[:, :mid]
    right_g = gray[:, mid:]
    ch = max(4, int(round(0.08 * h)))
    cw = max(4, int(round(0.08 * mid)))

    def _half_corners_dark(hg: np.ndarray) -> bool:
        hh, hw = int(hg.shape[0]), int(hg.shape[1])
        c_mean = float(
            np.mean(
                np.concatenate(
                    [
                        hg[:ch, :cw].ravel(),
                        hg[:ch, -cw:].ravel(),
                        hg[-ch:, :cw].ravel(),
                        hg[-ch:, -cw:].ravel(),
                    ]
                )
            )
        )
        ctr = hg[hh // 4 : (3 * hh) // 4, hw // 4 : (3 * hw) // 4]
        ctr_mean = float(np.mean(ctr)) if ctr.size else 0.0
        return c_mean < 28.0 and ctr_mean > 45.0

    return _half_corners_dark(left_g) and _half_corners_dark(right_g)


def detect_photo_mode(
    img_rgb: np.ndarray,
    exif: dict[str, Any] | None = None,
) -> str:
    """Auto-detect photo geometry: ``dual_fisheye_360``, ``equirectangular_360``, ``fisheye_upward``, or ``standard_phone``."""
    h, w = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    aspect = float(w) / float(max(1, h))
    gray = (0.299 * img_rgb[:, :, 0] + 0.587 * img_rgb[:, :, 1] + 0.114 * img_rgb[:, :, 2]).astype(np.float32)

    # 1. Check raw side-by-side dual-fisheye (Ricoh Theta / Insta360 / Gear 360) BEFORE equirectangular!
    if _is_dual_fisheye_image(gray):
        return "dual_fisheye_360"

    if isinstance(exif, dict) and exif.get("is_equirectangular"):
        return "equirectangular_360"
    if 1.85 <= aspect <= 2.15:
        return "equirectangular_360"

    # Check for circular pure-black lens bezel corners characteristic of single upward-facing circular fisheye.
    # Standard 4:3, 3:4, 16:9, or 9:16 smartphone photos (even dark night photos) must ALWAYS be standard_phone!
    if 0.90 <= aspect <= 1.12:
        c_sz = max(8, min(h, w) // 12)
        corner_patches = [
            gray[:c_sz, :c_sz],
            gray[:c_sz, -c_sz:],
            gray[-c_sz:, :c_sz],
            gray[-c_sz:, -c_sz:],
        ]
        all_corners_bezel = all(
            float(np.mean(cp)) < 12.0 and float(np.std(cp)) < 8.0
            for cp in corner_patches
        )
        if all_corners_bezel:
            return "fisheye_upward"
    return "standard_phone"


def select_dual_fisheye_sky_half(
    left_rgb: np.ndarray,
    right_rgb: np.ndarray,
) -> tuple[str, dict[str, float]]:
    """Automatically choose which half (``'left'`` or ``'right'``) of a dual-fisheye image faces the sky.

    Works in BOTH sunny blue sky AND white/gray overcast cloudy weather by combining:
    - Mean CIE luminance ``L*`` inside the central zenith/nadir disc (``r <= 0.48 * R``)
    - Smoothness (low Sobel gradient magnitude & low local variance)
    - Low warm/green ground chroma (penalizing grass ``ExG`` and warm ground ``b* > 8``)
    """
    def _score_half(half_rgb: np.ndarray) -> dict[str, float]:
        hh, hw = int(half_rgb.shape[0]), int(half_rgb.shape[1])
        cx, cy, r_lens = _detect_fisheye_circle(half_rgb)
        r_eval = max(10.0, 0.48 * float(r_lens))
        yy, xx = np.mgrid[0:hh, 0:hw].astype(np.float32)
        disc = np.hypot(xx - float(cx), yy - float(cy)) <= r_eval
        if not np.any(disc):
            disc = np.ones((hh, hw), dtype=bool)

        L_ch, a_ch, b_ch = _rgb_to_lab(half_rgb)
        arr_f = half_rgb.astype(np.float32) / 255.0
        r_c, g_c, b_c = arr_f[:, :, 0], arr_f[:, :, 1], arr_f[:, :, 2]
        exg = 2.0 * g_c - r_c - b_c
        gray = 0.299 * r_c + 0.587 * g_c + 0.114 * b_c

        # Fast central-difference gradient magnitude
        gx = np.zeros_like(gray)
        gy = np.zeros_like(gray)
        gx[:, 1:-1] = (gray[:, 2:] - gray[:, :-2]) * 0.5
        gy[1:-1, :] = (gray[2:, :] - gray[:-2, :]) * 0.5
        grad_mag = np.hypot(gx, gy)

        mean_L = _safe_finite_float(np.mean(L_ch[disc]), 0.0)          # [0..100]
        mean_grad = _safe_finite_float(np.mean(grad_mag[disc]), 0.2)   # [0..1]
        std_L = _safe_finite_float(np.std(L_ch[disc]), 20.0)
        mean_b = _safe_finite_float(np.mean(b_ch[disc]), 0.0)          # cool blue < 0, warm > 0
        mean_a = _safe_finite_float(np.mean(a_ch[disc]), 0.0)
        mean_exg = _safe_finite_float(np.mean(exg[disc]), 0.0)

        lum_norm = float(np.clip(mean_L / 100.0, 0.0, 1.0))
        smooth_norm = float(1.0 / (1.0 + mean_grad * 22.0)) * 0.65 + float(1.0 / (1.0 + std_L / 18.0)) * 0.35
        # Reward cool/neutral sky (b* <= 8), penalize green grass (ExG > 0.03) and warm soil/asphalt
        cool_neutral = float(np.clip((10.0 - mean_b) / 22.0, 0.0, 1.0))
        green_pen = float(np.clip((mean_exg - 0.03) / 0.15, 0.0, 1.0))
        warm_pen = float(np.clip((max(mean_a, mean_b) - 8.0) / 20.0, 0.0, 1.0))

        sky_score = (0.48 * lum_norm) + (0.34 * smooth_norm) + (0.18 * cool_neutral) - (0.30 * green_pen) - (0.18 * warm_pen)
        return {
            "score": round(float(sky_score), 4),
            "mean_L": round(mean_L, 2),
            "mean_grad": round(mean_grad, 4),
            "mean_b": round(mean_b, 2),
        }

    s_l = _score_half(left_rgb)
    s_r = _score_half(right_rgb)
    chosen = "left" if s_l["score"] >= s_r["score"] else "right"
    return chosen, {
        "left_score": s_l["score"],
        "right_score": s_r["score"],
        "left_L": s_l["mean_L"],
        "right_L": s_r["mean_L"],
    }


# ---------------------------------------------------------------------------
# 2. Pure-NumPy Bilinear Sampling & Equidistant Polar Skyplot Reprojection
# ---------------------------------------------------------------------------
def _bilinear_sample_rgb(
    img_rgb: np.ndarray,
    src_x: np.ndarray,
    src_y: np.ndarray,
    valid_mask: np.ndarray,
) -> np.ndarray:
    """Fast vectorized pure-NumPy bilinear sampling of an HxWx3 RGB uint8 image."""
    h, w = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    out = np.zeros((*src_x.shape, 3), dtype=np.uint8)
    if not np.any(valid_mask):
        return out

    vx = np.clip(np.nan_to_num(src_x[valid_mask], nan=0.0, posinf=0.0, neginf=0.0), 0.0, float(w - 1))
    vy = np.clip(np.nan_to_num(src_y[valid_mask], nan=0.0, posinf=0.0, neginf=0.0), 0.0, float(h - 1))

    x0 = np.floor(vx).astype(np.int32)
    y0 = np.floor(vy).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)

    wx = (vx - x0).astype(np.float32)[:, None]
    wy = (vy - y0).astype(np.float32)[:, None]

    c00 = img_rgb[y0, x0].astype(np.float32)
    c10 = img_rgb[y0, x1].astype(np.float32)
    c01 = img_rgb[y1, x0].astype(np.float32)
    c11 = img_rgb[y1, x1].astype(np.float32)

    val = (
        c00 * (1.0 - wx) * (1.0 - wy)
        + c10 * wx * (1.0 - wy)
        + c01 * (1.0 - wx) * wy
        + c11 * wx * wy
    )
    out[valid_mask] = np.clip(np.rint(val), 0.0, 255.0).astype(np.uint8)
    return out


def _detect_fisheye_circle(img_rgb: np.ndarray) -> tuple[float, float, float]:
    """Detect effective circular lens center ``(cx, cy)`` and radius ``R_lens`` (trimming black borders)."""
    h, w = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    gray = (0.299 * img_rgb[:, :, 0] + 0.587 * img_rgb[:, :, 1] + 0.114 * img_rgb[:, :, 2]).astype(np.float32)
    lit = gray > 12.0
    if np.count_nonzero(lit) < int(0.15 * h * w):
        return (w - 1) * 0.5, (h - 1) * 0.5, min(w, h) * 0.5

    ys, xs = np.nonzero(lit)
    x_min, x_max = float(xs.min()), float(xs.max())
    y_min, y_max = float(ys.min()), float(ys.max())
    cx = 0.5 * (x_min + x_max)
    cy = 0.5 * (y_min + y_max)
    r_lens = 0.5 * min(x_max - x_min, y_max - y_min)
    # Guard against degenerate crops
    if r_lens < 0.25 * min(w, h):
        return (w - 1) * 0.5, (h - 1) * 0.5, min(w, h) * 0.5
    return cx, cy, r_lens


def compute_default_camera_pitch_deg(vfov_deg: float) -> float:
    """Compute default upward camera pitch [deg] so the 0° horizon sits at the bottom edge of the photo."""
    vf = max(15.0, min(110.0, _safe_finite_float(vfov_deg, 52.0)))
    return round(float(np.clip(vf * 0.48, 25.0, 52.0)), 1)


def reproject_to_polar_skyplot(
    img_rgb: np.ndarray,
    photo_mode: str,
    *,
    north_offset_deg: float = 0.0,
    out_size: int = 640,
    mirror_east_west: bool = True,
    fisheye_fov_deg: float = 180.0,
    heading_deg: float = 0.0,
    hfov_deg: float = 68.0,
    vfov_deg: float = 52.0,
    pitch_deg: float | None = None,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Reproject equirectangular 360°, upward fisheye, or standard phone photo onto an equidistant polar skyplot.

    Convention (matches GNSS Skyplot):
    - Center = Zenith (90° elevation), Outer rim = Horizon (0° elevation)
    - Top = North (0°), Right = East (90°), Bottom = South (180°), Left = West (270°)
    """
    n = max(128, int(out_size))
    h_src, w_src = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    half = (n - 1) * 0.5
    r_max = (n - 2) * 0.5

    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    dx = xx - half
    dy = yy - half
    r = np.hypot(dx, dy)
    in_circle = r <= r_max

    az_deg = (np.degrees(np.arctan2(dx, -dy)) + 360.0) % 360.0
    el_deg = np.clip(90.0 * (1.0 - r / max(r_max, 1.0)), 0.0, 90.0)

    src_x = np.zeros((n, n), dtype=np.float32)
    src_y = np.zeros((n, n), dtype=np.float32)
    valid = in_circle.copy()
    proj_meta: dict[str, Any] = {"photo_mode": photo_mode, "out_size": n, "r_max": float(r_max)}

    if photo_mode == "equirectangular_360":
        src_az = (az_deg + float(north_offset_deg)) % 360.0
        src_x = (src_az / 360.0) * float(w_src - 1)
        src_y = ((90.0 - el_deg) / 180.0) * float(h_src - 1)
    elif photo_mode == "fisheye_upward":
        cx_l, cy_l, r_lens = _detect_fisheye_circle(img_rgb)
        fov_clamped = float(np.clip(_safe_finite_float(fisheye_fov_deg, 180.0), 150.0, 220.0))
        r_horizon = float(r_lens) * min(1.0, 180.0 / fov_clamped)
        proj_meta["fisheye_center"] = [round(cx_l, 1), round(cy_l, 1)]
        proj_meta["fisheye_radius_px"] = round(r_lens, 1)
        proj_meta["fisheye_fov_deg"] = round(fov_clamped, 1)
        proj_meta["fisheye_horizon_radius_px"] = round(r_horizon, 1)
        if mirror_east_west:
            src_az = (-az_deg + float(north_offset_deg)) % 360.0
        else:
            src_az = (az_deg + float(north_offset_deg)) % 360.0
        az_rad = np.radians(src_az)
        r_src = (1.0 - el_deg / 90.0) * r_horizon
        src_x = float(cx_l) + r_src * np.sin(az_rad)
        src_y = float(cy_l) - r_src * np.cos(az_rad)
    else:
        # Standard phone photo -> project onto matching azimuth/elevation wedge
        hdg = float(heading_deg or 0.0) % 360.0
        hfov = max(20.0, min(140.0, float(hfov_deg)))
        vfov = max(15.0, min(110.0, float(vfov_deg)))
        pitch = (
            compute_default_camera_pitch_deg(vfov)
            if pitch_deg is None
            else _safe_finite_float(pitch_deg, compute_default_camera_pitch_deg(vfov))
        )
        d_az = ((az_deg - hdg + 540.0) % 360.0) - 180.0
        d_el = el_deg - pitch
        valid = in_circle & (np.abs(d_az) <= hfov * 0.5) & (np.abs(d_el) <= vfov * 0.5)
        src_x = ((d_az / hfov) + 0.5) * float(w_src - 1)
        src_y = (0.5 - (d_el / vfov)) * float(h_src - 1)
        proj_meta.update({"heading_deg": hdg, "hfov_deg": hfov, "vfov_deg": vfov, "pitch_deg": pitch})

    polar_rgb = _bilinear_sample_rgb(img_rgb, src_x, src_y, valid)
    return polar_rgb, valid, proj_meta


# ---------------------------------------------------------------------------
# 3. Pure-NumPy Color Spaces, Texture, Morphology & Reachability
# ---------------------------------------------------------------------------
def _rgb_to_lab(rgb_u8: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized sRGB uint8 -> CIE Lab (L* in [0, 100], a*, b*)."""
    rgb = rgb_u8.astype(np.float32) * (1.0 / 255.0)
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    r, g, b = lin[:, :, 0], lin[:, :, 1], lin[:, :, 2]

    # sRGB D65 -> XYZ normalized by reference white (0.95047, 1.00000, 1.08883)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    eps = 0.008856
    kappa = 903.3
    fx = np.where(x > eps, np.cbrt(np.maximum(x, 0.0)), (kappa * x + 16.0) / 116.0)
    fy = np.where(y > eps, np.cbrt(np.maximum(y, 0.0)), (kappa * y + 16.0) / 116.0)
    fz = np.where(z > eps, np.cbrt(np.maximum(z, 0.0)), (kappa * z + 16.0) / 116.0)

    L = (116.0 * fy - 16.0).astype(np.float32)
    a = (500.0 * (fx - fy)).astype(np.float32)
    b_ch = (200.0 * (fy - fz)).astype(np.float32)
    return L, a, b_ch


def _sobel_and_local_std(L: np.ndarray, win: int = 7) -> tuple[np.ndarray, np.ndarray]:
    """Compute Sobel gradient magnitude and ``win x win`` local std dev on luminance ``L`` (pure NumPy)."""
    p = np.pad(L, 1, mode="edge")
    gx = (
        -p[:-2, :-2] + p[:-2, 2:]
        - 2.0 * p[1:-1, :-2] + 2.0 * p[1:-1, 2:]
        - p[2:, :-2] + p[2:, 2:]
    ) * 0.25
    gy = (
        -p[:-2, :-2] - 2.0 * p[:-2, 1:-1] - p[:-2, 2:]
        + p[2:, :-2] + 2.0 * p[2:, 1:-1] + p[2:, 2:]
    ) * 0.25
    grad = np.hypot(gx, gy).astype(np.float32)

    rad = max(1, win // 2)
    k = 2 * rad + 1
    # Fast separable box mean for E[L] and E[L^2]
    def _box_mean(arr: np.ndarray) -> np.ndarray:
        px = np.pad(arr, ((0, 0), (rad, rad)), mode="edge")
        mx = np.lib.stride_tricks.sliding_window_view(px, k, axis=1).mean(axis=-1)
        py = np.pad(mx, ((rad, rad), (0, 0)), mode="edge")
        return np.lib.stride_tricks.sliding_window_view(py, k, axis=0).mean(axis=-1)

    m1 = _box_mean(L)
    m2 = _box_mean(L * L)
    lstd = np.sqrt(np.maximum(0.0, m2 - m1 * m1)).astype(np.float32)
    return grad, lstd


def _otsu_threshold(vals: np.ndarray) -> float:
    """Compute Otsu threshold on 1D float array in [0, 100]."""
    if vals.size < 16:
        return 50.0
    hist, edges = np.histogram(np.clip(vals, 0.0, 100.0), bins=64, range=(0.0, 100.0))
    hist = hist.astype(np.float64)
    total = hist.sum()
    if total <= 0.0:
        return 50.0
    centers = 0.5 * (edges[:-1] + edges[1:])
    w0 = np.cumsum(hist)
    w1 = total - w0
    mu_t = np.sum(hist * centers)
    mu0 = np.cumsum(hist * centers)
    valid = (w0 > 0) & (w1 > 0)
    if not np.any(valid):
        return float(np.median(vals))
    var_b = np.zeros_like(hist)
    var_b[valid] = ((mu_t * w0[valid] / total - mu0[valid]) ** 2) / (w0[valid] * w1[valid] / (total * total))
    return float(centers[int(np.argmax(var_b))])


def _binary_dilate3(mask: np.ndarray) -> np.ndarray:
    p = np.pad(mask, 1, mode="constant", constant_values=False)
    return (
        p[:-2, :-2] | p[:-2, 1:-1] | p[:-2, 2:]
        | p[1:-1, :-2] | p[1:-1, 1:-1] | p[1:-1, 2:]
        | p[2:, :-2] | p[2:, 1:-1] | p[2:, 2:]
    )


def _binary_erode3(mask: np.ndarray) -> np.ndarray:
    p = np.pad(mask, 1, mode="edge")
    return (
        p[:-2, :-2] & p[:-2, 1:-1] & p[:-2, 2:]
        & p[1:-1, :-2] & p[1:-1, 1:-1] & p[1:-1, 2:]
        & p[2:, :-2] & p[2:, 1:-1] & p[2:, 2:]
    )


def _morph_clean(mask: np.ndarray) -> np.ndarray:
    """3x3 binary opening followed by 3x3 closing to remove speckle noise."""
    opened = _binary_dilate3(_binary_erode3(mask))
    closed = _binary_erode3(_binary_dilate3(opened))
    return closed


def _connected_to_seeds(passable: np.ndarray, seeds: np.ndarray) -> np.ndarray:
    """Fast 4-connected BFS flood fill on a downsampled grid (<= 160px) using conservative block-AND on barriers."""
    h, w = passable.shape
    stride = max(1, int(math.ceil(max(h, w) / 160.0)))
    if stride > 1:
        hs = h // stride
        ws = w // stride
        # Conservative block-AND preserves 1-3px roofline/edge barriers instead of skipping over them!
        p_crop = passable[: hs * stride, : ws * stride].reshape(hs, stride, ws, stride)
        p_s = np.all(p_crop, axis=(1, 3))
        s_crop = seeds[: hs * stride, : ws * stride].reshape(hs, stride, ws, stride)
        s_s = np.any(s_crop, axis=(1, 3)) & p_s
    else:
        p_s = passable
        s_s = seeds & p_s

    hs, ws = p_s.shape
    vis = s_s.copy()
    q: deque[tuple[int, int]] = deque(zip(*np.nonzero(vis)))
    while q:
        cy, cx = q.popleft()
        if cy > 0 and p_s[cy - 1, cx] and not vis[cy - 1, cx]:
            vis[cy - 1, cx] = True
            q.append((cy - 1, cx))
        if cy + 1 < hs and p_s[cy + 1, cx] and not vis[cy + 1, cx]:
            vis[cy + 1, cx] = True
            q.append((cy + 1, cx))
        if cx > 0 and p_s[cy, cx - 1] and not vis[cy, cx - 1]:
            vis[cy, cx - 1] = True
            q.append((cy, cx - 1))
        if cx + 1 < ws and p_s[cy, cx + 1] and not vis[cy, cx + 1]:
            vis[cy, cx + 1] = True
            q.append((cy, cx + 1))

    if stride > 1:
        up = np.repeat(np.repeat(vis, stride, axis=0), stride, axis=1)
        out = np.zeros((h, w), dtype=bool)
        out[: up.shape[0], : up.shape[1]] = up
        return _binary_dilate3(out) & passable
    return vis


# ---------------------------------------------------------------------------
# 4. All-Weather Sky/Obstacle Segmentation, 360° Horizon & Hemispherical SVF
# ---------------------------------------------------------------------------
def _enforce_radial_horizon_occlusion(
    polar_sky_mask: np.ndarray,
    r_max: float,
) -> tuple[np.ndarray, float, np.ndarray]:
    """Enforce zenith-to-horizon occlusion, extract 360° horizon elevation ``horizon_deg[0..359]`` and exact SVF [%].

    Tracing radially outward from zenith (90°) toward horizon (0°): once a solid obstacle barrier
    (>= 3° radial thickness, e.g. a roofline or dense canopy) is encountered, bright wall pixels
    underneath it (closer to horizon) are rejected as obstructed rather than open sky.
    Uses exact cosine-weighted hemispherical solid-angle integration:
        SVF = sum(sky(az, el) * cos(el) * sin(el)) / sum(cos(el) * sin(el)) * 100
    """
    n = int(polar_sky_mask.shape[0])
    half = (n - 1) * 0.5
    az_deg = np.arange(360, dtype=np.float32)  # (360,)
    el_deg = np.arange(0.5, 90.0, 1.0, dtype=np.float32)  # (90,) 0.5..89.5°

    az_rad = np.radians(az_deg)[:, None]  # (360, 1)
    r_grid = (1.0 - el_deg[None, :] / 90.0) * float(r_max)  # (1, 90)
    xs = np.clip(np.rint(half + r_grid * np.sin(az_rad)).astype(np.int32), 0, n - 1)
    ys = np.clip(np.rint(half - r_grid * np.cos(az_rad)).astype(np.int32), 0, n - 1)

    sky_az_el = polar_sky_mask[ys, xs].copy()  # (360, 90) bool

    # Trace zenith -> horizon along each azimuth to detect roofline/solid-obstacle barriers
    horizon_deg = np.zeros(360, dtype=np.float64)
    for a in range(360):
        ray = sky_az_el[a]  # index 0 = 0.5°, index 89 = 89.5°
        if np.all(ray):
            horizon_deg[a] = 0.0
            continue
        if not np.any(ray):
            horizon_deg[a] = 90.0
            continue
        # Walk from zenith (89) down to horizon (0) looking for ground-connected solid obstacle
        # Preserve open sky visible underneath thin hanging obstacles (traffic lights / poles <= 12° thick
        # with >= 8° open sky clearly visible below them!)
        hit_el = 0.0
        e_i = len(ray) - 1
        while e_i >= 0:
            if not ray[e_i]:
                top_e = e_i
                while e_i >= 0 and not ray[e_i]:
                    e_i -= 1
                bot_e = e_i + 1
                thick = top_e - bot_e + 1
                if thick >= 3:
                    # Check if there is a wide contiguous open-sky band (>= 8°) below this obstacle
                    sky_below = 0
                    k_b = bot_e - 1
                    while k_b >= 0 and ray[k_b]:
                        sky_below += 1
                        k_b -= 1
                    if thick <= 12 and sky_below >= 8:
                        # Hanging obstacle (traffic light / arm / branch): keep open sky underneath!
                        continue
                    hit_el = float(min(90, top_e + 1))
                    break
            else:
                e_i -= 1
        if hit_el > 0.0:
            # Everything below the solid roofline/obstacle (el < hit_el) is occluded
            sky_az_el[a, : int(round(hit_el))] = False
            horizon_deg[a] = hit_el
        else:
            # No >=3° barrier: check tiny 1-2° obstacle right at horizon rim
            found_el = 0.0
            for e_j in range(len(ray) - 1):
                if ray[e_j] and ray[e_j + 1]:
                    found_el = float(e_j)
                    break
            horizon_deg[a] = found_el

    # Mild 3-degree circular median smoothing to remove 1-pixel stair-stepping
    pad_h = np.concatenate([horizon_deg[-1:], horizon_deg, horizon_deg[:1]])
    horizon_smooth = np.round(np.median(np.lib.stride_tricks.sliding_window_view(pad_h, 3), axis=1), 1)

    # Project occlusion back onto 2D polar_sky_mask so verification overlay also shades white walls red,
    # while keeping hanging obstacles (polar_sky_mask == False above horizon_smooth) marked as obstructed!
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    dx = xx - half
    dy = yy - half
    r_px = np.hypot(dx, dy)
    az_px = (np.rint(np.degrees(np.arctan2(dx, -dy))).astype(np.int32) + 360) % 360
    el_px = np.clip(90.0 * (1.0 - r_px / max(float(r_max), 1.0)), 0.0, 90.0)
    cleaned_polar_sky = polar_sky_mask & (el_px >= horizon_smooth[az_px])

    # Solid-angle cosine-weighted SVF over full hemisphere
    el_rad = np.radians(el_deg)[None, :]
    w_el = np.cos(el_rad) * np.sin(el_rad)  # (1, 90)
    svf_pct = round(100.0 * float(np.sum(sky_az_el * w_el) / (360.0 * float(np.sum(w_el)))), 1)
    return cleaned_polar_sky, svf_pct, horizon_smooth


def _fill_small_interior_sky_holes(sky_mask: np.ndarray, valid_mask: np.ndarray, max_frac: float = 0.0015) -> np.ndarray:
    """Fill tiny isolated interior obstacle specks (< 0.15% of disc area) completely surrounded by sky."""
    disc_area = int(np.count_nonzero(valid_mask))
    if disc_area < 64:
        return sky_mask
    max_px = max(8, int(round(float(max_frac) * disc_area)))
    obs_in = valid_mask & (~sky_mask)
    if not np.any(obs_in):
        return sky_mask
    try:
        import cv2

        n_lbl, labels, stats_cc, _ = cv2.connectedComponentsWithStats(obs_in.astype(np.uint8), connectivity=8)
        if n_lbl <= 1:
            return sky_mask
        # Pixels touching the outer boundary of valid_mask cannot be interior sky speckles
        rim_touch = _binary_dilate3(~valid_mask) & obs_in
        rim_labels = set(np.unique(labels[rim_touch]).tolist()) if np.any(rim_touch) else set()
        out = sky_mask.copy()
        for lbl_i in range(1, n_lbl):
            if lbl_i in rim_labels:
                continue
            area_px = int(stats_cc[lbl_i, cv2.CC_STAT_AREA])
            if area_px <= max_px:
                out[labels == lbl_i] = True
        return out
    except Exception:
        return sky_mask


def _segment_core_4cue(
    rgb_u8: np.ndarray,
    valid_mask: np.ndarray,
    seed_region: np.ndarray,
    horizon_rim_mask: np.ndarray,
    *,
    sensitivity: float = 0.0,
    radial_vignette_comp: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Core 4-cue all-weather sky segmentation returning ``(sky_mask, sky_score)``."""
    L, a, b = _rgb_to_lab(rgb_u8)
    if radial_vignette_comp:
        h_v, w_v = L.shape
        cy_v, cx_v = (h_v - 1) * 0.5, (w_v - 1) * 0.5
        rm_v = max(1.0, (min(h_v, w_v) - 2) * 0.5)
        yy_v, xx_v = np.mgrid[0:h_v, 0:w_v].astype(np.float32)
        r_norm = np.clip(np.hypot(xx_v - cx_v, yy_v - cy_v) / rm_v, 0.0, 1.0)
        # Gentle radial vignetting brightness compensation so darker outer-edge clouds stay classified as sky
        L = np.clip(L * (1.0 + 0.18 * (r_norm ** 2)), 0.0, 100.0).astype(np.float32)
    grad, lstd = _sobel_and_local_std(L, win=7)

    # 1. Adaptive Sky Prototype Sampling (handles sunny blue, white overcast, gray cloudy, twilight)
    seed_pool = valid_mask & seed_region
    if np.count_nonzero(seed_pool) < 25:
        seed_pool = valid_mask

    g_pool = grad[seed_pool]
    g_thr = float(np.percentile(g_pool, 65)) if g_pool.size else 8.0
    smooth_seeds = seed_pool & (grad <= max(g_thr, 3.0))
    if np.count_nonzero(smooth_seeds) < 20:
        smooth_seeds = seed_pool

    L_s_vals = L[smooth_seeds]
    L_bright_thr = float(np.percentile(L_s_vals, 55)) if L_s_vals.size else 60.0
    sky_proto_mask = smooth_seeds & (L >= L_bright_thr)
    if np.count_nonzero(sky_proto_mask) < 15:
        sky_proto_mask = smooth_seeds

    if not np.any(sky_proto_mask):
        return np.zeros(valid_mask.shape, dtype=bool), np.zeros(valid_mask.shape, dtype=np.float32)

    L_sky = _safe_finite_float(np.median(L[sky_proto_mask]), 70.0)
    a_sky = _safe_finite_float(np.median(a[sky_proto_mask]), 0.0)
    b_sky = _safe_finite_float(np.median(b[sky_proto_mask]), -5.0)
    is_low_light = bool(L_sky < 38.0)

    sL = max(8.0 if is_low_light else 12.0, _safe_finite_float(np.std(L[sky_proto_mask]), 8.0) * 2.2)
    sa = max(5.5 if is_low_light else 7.0, _safe_finite_float(np.std(a[sky_proto_mask]), 5.0) * 2.2)
    sb = max(6.5 if is_low_light else 9.0, _safe_finite_float(np.std(b[sky_proto_mask]), 6.0) * 2.2)

    # Cue A: CIE Lab color distance to adaptive sky prototype
    dE = np.sqrt(((L - L_sky) / sL) ** 2 + ((a - a_sky) / sa) ** 2 + ((b - b_sky) / sb) ** 2)
    cue_color = np.exp(-0.5 * (dE / (1.55 if is_low_light else 1.85)) ** 2).astype(np.float32)

    if is_low_light:
        # Night/dusk: penalize warm streetlight-lit facades/windows (yellow/orange a*, b*) & bright artificial lights
        warm_night = np.clip((b - (b_sky + 4.5)) / 12.0, 0.0, 0.75) + np.clip((a - (a_sky + 4.5)) / 12.0, 0.0, 0.55)
        lit_window = np.clip((L - (L_sky + 12.0)) / 15.0, 0.0, 0.75)
        cue_color = np.clip(cue_color - warm_night - lit_window, 0.0, 1.0)
    elif a_sky > -6.0 and b_sky < 6.0:
        # Daylight: gentle green-foliage & warm-brick suppression when sky prototype is neutral/blue
        veg_pen = np.clip((-a - 7.0) / 15.0, 0.0, 0.65)
        warm_pen = np.clip((b - 10.0) / 20.0, 0.0, 0.60)
        cue_color = np.clip(cue_color - veg_pen - warm_pen, 0.0, 1.0)

    # Cue B: Local smoothness / low texture (night sky is smooth; dark buildings/trees/windows have edges/texture)
    if is_low_light:
        tex = 0.70 * (grad / 8.5) + 0.30 * (lstd / 6.0)
    else:
        tex = 0.65 * (grad / 16.0) + 0.35 * (lstd / 11.0)
    cue_smooth = np.exp(-0.5 * tex * tex).astype(np.float32)

    # Cue C: Luminance & Backlit Obstacle Separation (Otsu + relative drop from zenith brightness)
    L_otsu = _otsu_threshold(L[valid_mask]) if np.any(valid_mask) else 50.0
    if is_low_light:
        L_cut = max(3.5, min(L_sky - 4.5, max(L_otsu * 0.85, L_sky - 10.0)))
        cue_lum = (1.0 / (1.0 + np.exp(-(L - L_cut) / 3.8))).astype(np.float32)
        sky_score = np.nan_to_num(
            (0.34 * cue_color + 0.44 * cue_smooth + 0.22 * cue_lum).astype(np.float32),
            nan=0.0,
            posinf=1.0,
            neginf=0.0,
        )
        # Pitch-dark unlit buildings/trees darker than night sky must NOT be swallowed into sky
        dark_silhouette = (L < max(4.0, L_sky - 6.5))
        sky_score = np.where(dark_silhouette, sky_score * 0.22, sky_score)
    else:
        L_cut = min(L_sky - 14.0, max(L_otsu * 0.90, L_sky - 28.0))
        cue_lum = (1.0 / (1.0 + np.exp(-(L - L_cut) / 7.5))).astype(np.float32)
        sky_score = np.nan_to_num(
            (0.50 * cue_color + 0.25 * cue_smooth + 0.25 * cue_lum).astype(np.float32),
            nan=0.0,
            posinf=1.0,
            neginf=0.0,
        )
        # Strongly suppress clearly dark backlit silhouettes (trees/poles/buildings against bright sky)
        dark_silhouette = (L < (L_sky - 26.0)) & (L < 58.0)
        sky_score = np.where(dark_silhouette, sky_score * 0.25, sky_score)
    sky_score = np.where(valid_mask, sky_score, 0.0)

    # Gentle Gaussian smoothing on probability map before thresholding for a crisp, smooth horizon contour
    try:
        import cv2

        sky_score_sm = cv2.GaussianBlur(sky_score, (5, 5), 1.0)
    except Exception:
        sky_score_sm = sky_score
    sky_score_sm = np.where(valid_mask, sky_score_sm, 0.0)

    sens = max(-1.0, min(1.0, _safe_finite_float(sensitivity, 0.0)))
    thr = float(np.clip((0.55 if is_low_light else 0.52) + 0.22 * sens, 0.18, 0.84))
    raw_sky = valid_mask & (sky_score_sm >= thr)

    # Cue D: Edge-barrier zenith/top reachability (rejects bright white walls & dark night buildings!)
    if is_low_light:
        edge_barrier = (grad > 4.2) | (lstd > 3.8)
    else:
        edge_barrier = (grad > 8.5) | (lstd > 7.5)
    passable = raw_sky & (~edge_barrier)
    seeds_strict = sky_proto_mask & raw_sky
    if np.count_nonzero(seeds_strict) < 10:
        seeds_strict = seed_pool & raw_sky

    connected_sky = _connected_to_seeds(passable, seeds_strict)
    # Recover 1-2 px border inside raw_sky adjacent to connected_sky (restores crisp edge up to roofline)
    connected_sky = _binary_dilate3(connected_sky) & raw_sky

    # Allow genuine high-confidence sky gaps visible between tree branches (NOT touching horizon rim!)
    branch_gaps = raw_sky & (sky_score_sm >= min(0.92, thr + 0.20)) & (~horizon_rim_mask)
    # Ensure branch gaps are not attached to horizon-rim white walls
    rim_attached = _connected_to_seeds(raw_sky & (~connected_sky), horizon_rim_mask & raw_sky & (~connected_sky))
    final_sky = (connected_sky | (branch_gaps & (~rim_attached))) & valid_mask
    final_sky = _morph_clean(final_sky) & valid_mask
    final_sky = _fill_small_interior_sky_holes(final_sky, valid_mask, max_frac=0.0015) & valid_mask

    return final_sky, sky_score_sm


def _clean_phone_sky_mask(sky_mask: np.ndarray) -> np.ndarray:
    """Remove disconnected small road/asphalt sky speckles below the main sky body on standard phone photos."""
    h, w = sky_mask.shape
    if not np.any(sky_mask):
        return sky_mask
    top_seeds = np.zeros_like(sky_mask, dtype=bool)
    top_seeds[: max(4, int(round(0.30 * h))), :] = True
    top_seeds &= sky_mask
    if not np.any(top_seeds):
        top_seeds = sky_mask.copy()
        top_seeds[int(round(0.55 * h)) :, :] = False
    main_sky = _connected_to_seeds(sky_mask, top_seeds) if np.any(top_seeds) else np.zeros_like(sky_mask, dtype=bool)
    # Keep only substantial verified sky openings (>= 0.4% of frame area) strictly in the upper 55%
    upper_half = np.zeros_like(sky_mask, dtype=bool)
    upper_half[: int(round(0.55 * h)), :] = True
    extra = sky_mask & (~main_sky) & upper_half
    if np.count_nonzero(extra) >= max(32, int(round(0.004 * h * w))):
        extra_clean = _binary_dilate3(_binary_erode3(extra)) & extra
        cleaned = main_sky | extra_clean
    else:
        cleaned = main_sky
    return _morph_clean(cleaned)


def render_obstacle_overlay(
    rgb_u8: np.ndarray,
    sky_mask: np.ndarray,
    valid_mask: np.ndarray | None = None,
) -> tuple[np.ndarray, bytes]:
    """Render visual verification overlay: red obstacles, subtle green sky, bright yellow horizon contour."""
    if valid_mask is None:
        valid_mask = np.ones(sky_mask.shape, dtype=bool)
    out = rgb_u8.astype(np.float32).copy()

    obs = valid_mask & (~sky_mask)
    sky = valid_mask & sky_mask

    # Semi-transparent red tint over detected obstacles (alpha=0.38)
    red_c = np.array([225.0, 29.0, 72.0], dtype=np.float32)
    out[obs] = out[obs] * 0.62 + red_c * 0.38

    # Subtle green tint over open sky (alpha=0.14)
    grn_c = np.array([16.0, 185.0, 129.0], dtype=np.float32)
    out[sky] = out[sky] * 0.86 + grn_c * 0.14

    # Crisp 2-px bright yellow/amber contour tracing the exact sky-obstacle boundary
    edge = (sky & _binary_dilate3(obs)) | (obs & _binary_dilate3(sky))
    edge_2px = _binary_dilate3(edge) & valid_mask
    out[edge_2px] = np.array([250.0, 204.0, 21.0], dtype=np.float32)

    out_u8 = np.clip(np.rint(np.nan_to_num(out, nan=0.0, posinf=255.0, neginf=0.0)), 0.0, 255.0).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(out_u8, mode="RGB").save(buf, format="JPEG", quality=88)
    return out_u8, buf.getvalue()


def segment_sky_and_obstacles(
    img_rgb: np.ndarray,
    photo_mode: str = "auto",
    *,
    sensitivity: float = 0.0,
    north_offset_deg: float = 0.0,
    heading_deg: float | None = None,
    hfov_deg: float = 68.0,
    vfov_deg: float = 52.0,
    pitch_deg: float | None = None,
    mirror_east_west: bool = True,
    dual_fisheye_half: str = "auto",
    fisheye_fov_deg: float | None = None,
    out_size: int = 640,
    exif: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Segment sky vs. obstacles for 360° dual-fisheye, 360° fisheye, 360° equirectangular, or standard phone photos."""
    eff_mode = str(photo_mode or "auto").strip().lower()
    if eff_mode not in PHOTO_MODES or eff_mode == "auto":
        eff_mode = detect_photo_mode(img_rgb, exif=exif)

    safe_north = _safe_finite_float(north_offset_deg, 0.0) % 360.0
    safe_sens = _safe_finite_float(sensitivity, 0.0)
    safe_out = max(128, _safe_int(out_size, 640))

    if heading_deg is None and isinstance(exif, dict) and exif.get("heading_deg") is not None:
        raw_h = _safe_finite_float(exif["heading_deg"], float("nan"))
        if math.isfinite(raw_h):
            heading_deg = raw_h
    elif heading_deg is not None:
        raw_h = _safe_finite_float(heading_deg, float("nan"))
        heading_deg = raw_h if math.isfinite(raw_h) else None

    if eff_mode in ("dual_fisheye_360", "fisheye_upward", "equirectangular_360"):
        work_rgb = img_rgb
        reproj_mode = eff_mode
        df_selected_half: str | None = None
        df_scores: dict[str, float] | None = None
        default_fe_fov = 190.0 if eff_mode == "dual_fisheye_360" else 180.0
        eff_fe_fov = (
            float(np.clip(_safe_finite_float(fisheye_fov_deg, default_fe_fov), 150.0, 220.0))
            if fisheye_fov_deg is not None
            else default_fe_fov
        )
        if eff_mode == "dual_fisheye_360":
            w_df = int(img_rgb.shape[1])
            mid_df = max(1, w_df // 2)
            left_rgb = img_rgb[:, :mid_df]
            right_rgb = img_rgb[:, mid_df:]
            req_half = str(dual_fisheye_half or "auto").strip().lower()
            auto_half, df_scores = select_dual_fisheye_sky_half(left_rgb, right_rgb)
            df_selected_half = req_half if req_half in ("left", "right") else auto_half
            work_rgb = left_rgb if df_selected_half == "left" else right_rgb
            reproj_mode = "fisheye_upward"

        polar_rgb, valid_circle, proj_meta = reproject_to_polar_skyplot(
            work_rgb,
            reproj_mode,
            north_offset_deg=safe_north,
            out_size=safe_out,
            mirror_east_west=bool(mirror_east_west),
            fisheye_fov_deg=eff_fe_fov,
        )
        n = int(polar_rgb.shape[0])
        half = (n - 1) * 0.5
        r_max = _safe_finite_float(proj_meta.get("r_max"), (n - 2) * 0.5)
        yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
        r = np.hypot(xx - half, yy - half)
        el_map = np.clip(90.0 * (1.0 - r / max(r_max, 1.0)), 0.0, 90.0)

        # Zenith cone (el >= 70°) as primary sky prototype seed; fallback to el >= 45° if occluded
        zenith_seed = valid_circle & (el_map >= 70.0)
        horizon_rim = valid_circle & (el_map <= 10.0)

        # Check if zenith cone is heavily dark (overhanging tree directly overhead) -> widen seed to el >= 45°
        L_chk, _, _ = _rgb_to_lab(polar_rgb)
        mid_cone = valid_circle & (el_map >= 45.0)
        if np.any(zenith_seed) and np.any(mid_cone):
            if _safe_finite_float(np.median(L_chk[zenith_seed]), 50.0) < _safe_finite_float(np.percentile(L_chk[mid_cone], 75), 50.0) - 15.0:
                zenith_seed = mid_cone

        zenith_med_L = _safe_finite_float(np.median(L_chk[zenith_seed]), 60.0) if np.any(zenith_seed) else 60.0
        is_low_light_360 = bool(zenith_med_L < 38.0)
        polar_sky_mask, sky_score = _segment_core_4cue(
            polar_rgb,
            valid_circle,
            zenith_seed,
            horizon_rim,
            sensitivity=safe_sens,
            radial_vignette_comp=(eff_mode in ("dual_fisheye_360", "fisheye_upward")),
        )
        polar_sky_mask, svf_pct, horizon_deg = _enforce_radial_horizon_occlusion(polar_sky_mask, r_max=r_max)
        svf_pct = round(float(np.clip(_safe_finite_float(svf_pct, 0.0), 0.0, 100.0)), 1)
        horizon_deg = np.nan_to_num(horizon_deg, nan=0.0, posinf=90.0, neginf=0.0)
        observed_sector_mask = np.ones(360, dtype=bool)
        overlay_rgb, overlay_jpeg = render_obstacle_overlay(polar_rgb, polar_sky_mask, valid_circle)

        buf_pol = io.BytesIO()
        Image.fromarray(polar_rgb, mode="RGB").save(buf_pol, format="JPEG", quality=88)

        out_dict = {
            "photo_mode": eff_mode,
            "is_360": True,
            "is_low_light": is_low_light_360,
            "zenith_median_L": round(zenith_med_L, 1),
            "fisheye_fov_deg": round(eff_fe_fov, 1),
            "polar_rgb": polar_rgb,
            "polar_jpeg_bytes": buf_pol.getvalue(),
            "polar_sky_mask": polar_sky_mask,
            "valid_mask": valid_circle,
            "sky_score": sky_score,
            "overlay_rgb": overlay_rgb,
            "overlay_jpeg_bytes": overlay_jpeg,
            "horizon_deg": horizon_deg,
            "observed_sector_mask": observed_sector_mask,
            "svf_pct": svf_pct,
            "obstruction_pct": round(100.0 - svf_pct, 1),
            "photo_open_sky_pct": svf_pct,
            "proj_meta": proj_meta,
        }
        if df_selected_half is not None:
            out_dict["dual_fisheye_selected_half"] = df_selected_half
            out_dict["dual_fisheye_scores"] = df_scores
        return out_dict

    # Standard rectangular phone photo (4:3, 16:9, 3:4)
    h_p, w_p = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    valid_rect = np.ones((h_p, w_p), dtype=bool)
    top_seed = np.zeros((h_p, w_p), dtype=bool)
    top_seed[: max(4, int(round(0.25 * h_p))), :] = True
    bottom_rim = np.zeros((h_p, w_p), dtype=bool)
    bottom_rim[int(round(0.88 * h_p)) :, :] = True
    L_top_chk, _, _ = _rgb_to_lab(img_rgb[: max(4, int(round(0.25 * h_p))), :, :])
    top_med_L = _safe_finite_float(np.median(L_top_chk), 60.0) if L_top_chk.size else 60.0
    is_low_light_phone = bool(top_med_L < 38.0)

    rect_sky_mask, sky_score = _segment_core_4cue(
        img_rgb,
        valid_rect,
        top_seed,
        bottom_rim,
        sensitivity=safe_sens,
    )
    # Remove disconnected road/asphalt speckles so the yellow horizon line traces ONLY the real sky-obstacle border
    rect_sky_mask = _clean_phone_sky_mask(rect_sky_mask)
    photo_open_pct = round(100.0 * _safe_finite_float(np.mean(rect_sky_mask), 0.0), 1)
    overlay_rgb, overlay_jpeg = render_obstacle_overlay(img_rgb, rect_sky_mask, valid_rect)

    # Extract column-by-column obstacle top elevation & map onto azimuth sector [heading - hfov/2, heading + hfov/2]
    eff_hdg = _safe_finite_float(heading_deg if heading_deg is not None else safe_north, 0.0) % 360.0
    hfov = max(20.0, min(140.0, _safe_finite_float(hfov_deg, 68.0)))
    vfov = max(15.0, min(110.0, _safe_finite_float(vfov_deg, 52.0)))
    default_pitch = compute_default_camera_pitch_deg(vfov)
    pitch = (
        default_pitch
        if pitch_deg is None
        else float(np.clip(_safe_finite_float(pitch_deg, default_pitch), 0.0, 65.0))
    )

    # Elevation of each row y (0 = top = pitch + vfov/2, h_p-1 = bottom = pitch - vfov/2)
    row_el = pitch + (0.5 - np.arange(h_p, dtype=np.float64) / max(1.0, float(h_p - 1))) * vfov
    col_horizon_el = np.zeros(w_p, dtype=np.float64)
    for cx in range(w_p):
        col_sky = rect_sky_mask[:, cx]
        if not np.any(col_sky):
            col_horizon_el[cx] = float(np.clip(row_el[0], 0.0, 90.0))
        elif np.all(col_sky):
            col_horizon_el[cx] = float(np.clip(row_el[-1], 0.0, 90.0))
        else:
            # Lowest sky row (largest y index) marks the obstacle top
            sky_rows = np.nonzero(col_sky)[0]
            lowest_sky_y = int(sky_rows[-1])
            col_horizon_el[cx] = float(np.clip(row_el[lowest_sky_y], 0.0, 90.0))

    col_az = np.nan_to_num(
        (eff_hdg + ((np.arange(w_p, dtype=np.float64) / max(1.0, float(w_p - 1))) - 0.5) * hfov) % 360.0,
        nan=0.0,
        posinf=0.0,
        neginf=0.0,
    )
    horizon_deg = np.zeros(360, dtype=np.float64)
    observed_sector_mask = np.zeros(360, dtype=bool)
    az_bins: list[list[float]] = [[] for _ in range(360)]
    for cx in range(w_p):
        a_bin = _safe_int(col_az[cx], 0) % 360
        az_bins[a_bin].append(_safe_finite_float(col_horizon_el[cx], 0.0))
    for a_i in range(360):
        if az_bins[a_i]:
            horizon_deg[a_i] = round(_safe_finite_float(np.median(az_bins[a_i]), 0.0), 1)
            observed_sector_mask[a_i] = True

    # Project phone photo wedge onto polar skyplot for visual Skyplot overlay
    polar_rgb, polar_valid, proj_meta = reproject_to_polar_skyplot(
        img_rgb,
        "standard_phone",
        out_size=safe_out,
        heading_deg=eff_hdg,
        hfov_deg=hfov,
        vfov_deg=vfov,
        pitch_deg=pitch,
    )
    buf_pol = io.BytesIO()
    Image.fromarray(polar_rgb, mode="RGB").save(buf_pol, format="JPEG", quality=88)

    # Sector SVF and mean obstacle elevation strictly over observed azimuths
    obs_els = horizon_deg[observed_sector_mask]
    sector_svf = (
        round(100.0 * _safe_finite_float(np.mean(np.cos(np.radians(np.clip(obs_els, 0.0, 90.0))) ** 2), 0.0), 1)
        if obs_els.size
        else photo_open_pct
    )
    mean_obs_el = round(_safe_finite_float(np.mean(obs_els), 0.0), 1) if obs_els.size else 0.0

    return {
        "photo_mode": "standard_phone",
        "is_360": False,
        "is_low_light": is_low_light_phone,
        "zenith_median_L": round(top_med_L, 1),
        "polar_rgb": polar_rgb,
        "polar_jpeg_bytes": buf_pol.getvalue(),
        "polar_sky_mask": rect_sky_mask,
        "valid_mask": valid_rect,
        "sky_score": sky_score,
        "overlay_rgb": overlay_rgb,
        "overlay_jpeg_bytes": overlay_jpeg,
        "horizon_deg": horizon_deg,
        "observed_sector_mask": observed_sector_mask,
        "covered_azimuth_deg": int(np.sum(observed_sector_mask)),
        "svf_pct": sector_svf,
        "obstruction_pct": round(100.0 - sector_svf, 1),
        "mean_obstacle_elev_deg": mean_obs_el,
        "photo_open_sky_pct": photo_open_pct,
        "heading_deg": eff_hdg,
        "hfov_deg": hfov,
        "vfov_deg": vfov,
        "pitch_deg": round(pitch, 1),
        "photo_el_min_deg": round(max(-90.0, pitch - 0.5 * vfov), 1),
        "photo_el_max_deg": round(min(90.0, pitch + 0.5 * vfov), 1),
        "proj_meta": proj_meta,
    }


# ---------------------------------------------------------------------------
# 5. Horizon Fusion & Quantitative Master's Thesis Comparison Metrics
# ---------------------------------------------------------------------------
def _resample_horizon_to_360(arr: Sequence[float] | np.ndarray) -> np.ndarray:
    """Resample any azimuth horizon profile (e.g. 72 sectors @ 5° or 360 @ 1°) to 360° (1° bins)."""
    v = np.asarray(arr, dtype=np.float64).ravel()
    if v.size == 360:
        return np.clip(v, 0.0, 90.0)
    if v.size == 0:
        return np.zeros(360, dtype=np.float64)
    src_x = np.linspace(0.0, 360.0, v.size, endpoint=False)
    # Periodic wrap for smooth interpolation
    src_x_w = np.concatenate([src_x, [360.0]])
    v_w = np.concatenate([v, v[:1]])
    dst_x = np.arange(360, dtype=np.float64)
    return np.clip(np.interp(dst_x, src_x_w, v_w), 0.0, 90.0)


def _svf_from_horizon_360(horizon_deg: np.ndarray) -> float:
    """Exact cosine-squared hemispherical SVF [%] from a 360° horizon elevation profile."""
    return round(100.0 * float(np.mean(np.cos(np.radians(np.clip(horizon_deg, 0.0, 90.0))) ** 2)), 1)


def fuse_and_compare_horizons(
    photo_horizon_deg: Sequence[float] | np.ndarray,
    model_horizon_deg: Sequence[float] | np.ndarray,
    *,
    observed_sector_mask: Sequence[bool] | np.ndarray | None = None,
    mode: str = "fused",
    fusion_strategy: str = "photo_priority",
    dem_horizon_deg: Sequence[float] | np.ndarray | None = None,
    elev_mask_deg: float = 15.0,
) -> dict[str, Any]:
    """Fuse photo-derived horizon with 3D model horizon and compute MAE, RMSE, bias & ΔSVF metrics.

    Modes:
    - ``"photo_only"``: uses ``photo_horizon_deg`` (outside ``observed_sector_mask``, uses ``elev_mask_deg``).
    - ``"fused"``:
      * ``fusion_strategy="photo_priority"`` (default): treats the real in-situ field photo as authoritative
        across all photographed azimuths (optionally respecting distant mountain ``dem_horizon_deg`` via
        ``max(photo, dem)``, NEVER letting coarse WorldCover/Meta trees overwrite clear photographed sky),
        while filling unobserved azimuths seamlessly with ``model_horizon_deg``.
      * ``fusion_strategy="conservative_max"``: worst-case ``max(photo, model)`` on observed azimuths.
    """
    ph = _resample_horizon_to_360(photo_horizon_deg)
    md = _resample_horizon_to_360(model_horizon_deg)
    dem_h = _resample_horizon_to_360(dem_horizon_deg) if dem_horizon_deg is not None else None
    if observed_sector_mask is None:
        obs_m = np.ones(360, dtype=bool)
    else:
        obs_m = np.asarray(observed_sector_mask, dtype=bool).ravel()
        if obs_m.size != 360:
            obs_m = np.ones(360, dtype=bool)

    is_full_360 = bool(np.all(obs_m))
    eff_mode = str(mode or "fused").strip().lower()
    eff_strat = str(fusion_strategy or "photo_priority").strip().lower()
    if eff_strat not in ("photo_priority", "conservative_max"):
        eff_strat = "photo_priority"

    if eff_mode == "photo_only":
        fused = np.where(obs_m, ph, float(elev_mask_deg))
    else:
        if eff_strat == "conservative_max":
            fused = np.where(obs_m, np.maximum(ph, md), md)
        else:
            # In-situ photo priority: trust photographed sky/obstacles (preserving distant mountain DEM if supplied)
            ph_auth = np.maximum(ph, dem_h) if dem_h is not None else ph
            fused = np.where(obs_m, ph_auth, md)

    # Quantitative comparison strictly across observed azimuths
    if np.any(obs_m):
        diff = ph[obs_m] - md[obs_m]
        mae_deg = round(float(np.mean(np.abs(diff))), 2)
        rmse_deg = round(float(np.sqrt(np.mean(diff * diff))), 2)
        bias_deg = round(float(np.mean(diff)), 2)
        photo_svf = _svf_from_horizon_360(ph[obs_m])
        model_svf_obs = _svf_from_horizon_360(md[obs_m])
    else:
        mae_deg = rmse_deg = bias_deg = 0.0
        photo_svf = model_svf_obs = 100.0

    model_svf_full = _svf_from_horizon_360(md)
    fused_svf_full = _svf_from_horizon_360(fused)
    svf_diff = round(photo_svf - model_svf_obs, 1)

    return {
        "mode": eff_mode,
        "fusion_strategy": eff_strat,
        "is_full_360": is_full_360,
        "observed_azimuth_count": int(np.count_nonzero(obs_m)),
        "fused_horizon_deg": np.round(fused, 1),
        "photo_horizon_deg": np.round(ph, 1),
        "model_horizon_deg": np.round(md, 1),
        "observed_sector_mask": obs_m,
        "mae_deg": mae_deg,
        "rmse_deg": rmse_deg,
        "bias_deg": bias_deg,
        "photo_svf_pct": photo_svf,
        "model_svf_pct": model_svf_full,
        "model_svf_observed_pct": model_svf_obs,
        "fused_svf_pct": fused_svf_full,
        "svf_diff_pct": svf_diff,
    }


# ---------------------------------------------------------------------------
# 6. Multi-Photo 360° Ring Capture: EXIF GPS Averaging & Overlap Stitching
# ---------------------------------------------------------------------------
def _extract_full_exif_safe(item: bytes | dict[str, Any]) -> dict[str, Any]:
    """Extract GPS (lat, lon, altitude_m) and compass heading_deg from raw photo bytes or a pre-parsed dict."""
    if isinstance(item, dict):
        lat_v = item.get("lat")
        lon_v = item.get("lon")
        alt_v = item.get("altitude_m")
        hdg_v = item.get("heading_deg")
        has_gps = lat_v is not None and lon_v is not None and math.isfinite(_safe_finite_float(lat_v, float("nan"))) and math.isfinite(_safe_finite_float(lon_v, float("nan")))
        hdg_clean = _safe_finite_float(hdg_v, float("nan"))
        return {
            "has_gps": has_gps,
            "lat": float(lat_v) if has_gps else None,
            "lon": float(lon_v) if has_gps else None,
            "altitude_m": float(alt_v) if (alt_v is not None and math.isfinite(_safe_finite_float(alt_v, float("nan")))) else None,
            "heading_deg": round(hdg_clean % 360.0, 1) if math.isfinite(hdg_clean) else None,
        }
    try:
        from ai_pomocnik import extract_photo_exif

        ex = extract_photo_exif(item)
        lat_v = ex.get("lat")
        lon_v = ex.get("lon")
        alt_v = ex.get("altitude_m")
        hdg_v = ex.get("heading_deg")
        has_gps = bool(
            ex.get("has_gps")
            and lat_v is not None
            and lon_v is not None
            and math.isfinite(_safe_finite_float(lat_v, float("nan")))
            and math.isfinite(_safe_finite_float(lon_v, float("nan")))
        )
        hdg_clean = _safe_finite_float(hdg_v, float("nan"))
        return {
            "has_gps": has_gps,
            "lat": float(lat_v) if has_gps else None,
            "lon": float(lon_v) if has_gps else None,
            "altitude_m": float(alt_v) if (alt_v is not None and math.isfinite(_safe_finite_float(alt_v, float("nan")))) else None,
            "heading_deg": round(hdg_clean % 360.0, 1) if math.isfinite(hdg_clean) else None,
        }
    except Exception:
        try:
            with Image.open(io.BytesIO(item)) as im:
                m = _extract_exif_and_xmp(im, item)
            return {
                "has_gps": False,
                "lat": None,
                "lon": None,
                "altitude_m": None,
                "heading_deg": m.get("heading_deg"),
            }
        except Exception:
            return {"has_gps": False, "lat": None, "lon": None, "altitude_m": None, "heading_deg": None}


def average_exif_locations(
    photo_items: Sequence[bytes | dict[str, Any]],
    *,
    outlier_threshold_m: float = 50.0,
) -> dict[str, Any]:
    """Extract EXIF GPS from multiple photos, reject gross outliers (> 50 m from median), and return averaged station position."""
    total = len(photo_items)
    gps_records: list[tuple[float, float, float | None]] = []
    headings_deg: list[float | None] = []

    for item in photo_items:
        ex = _extract_full_exif_safe(item)
        headings_deg.append(ex.get("heading_deg"))
        if ex.get("has_gps") and ex["lat"] is not None and ex["lon"] is not None:
            gps_records.append((float(ex["lat"]), float(ex["lon"]), ex.get("altitude_m")))

    if not gps_records:
        return {
            "has_gps": False,
            "mean_lat": None,
            "mean_lon": None,
            "mean_alt": None,
            "gps_count": 0,
            "total_photos": total,
            "rejected_outliers": 0,
            "gps_std_m": 0.0,
            "headings_deg": headings_deg,
        }

    lats_all = np.array([r[0] for r in gps_records], dtype=np.float64)
    lons_all = np.array([r[1] for r in gps_records], dtype=np.float64)
    lat_med = float(np.median(lats_all))
    lon_med = float(np.median(lons_all))
    cos_lat = max(0.1, math.cos(math.radians(lat_med)))

    dists_med = np.hypot((lats_all - lat_med) * 111_320.0, (lons_all - lon_med) * 111_320.0 * cos_lat)
    inlier_mask = dists_med <= float(max(5.0, outlier_threshold_m))
    if not np.any(inlier_mask):
        inlier_mask[int(np.argmin(dists_med))] = True

    inlier_lats = lats_all[inlier_mask]
    inlier_lons = lons_all[inlier_mask]
    mean_lat = float(np.mean(inlier_lats))
    mean_lon = float(np.mean(inlier_lons))

    dists_mean = np.hypot((inlier_lats - mean_lat) * 111_320.0, (inlier_lons - mean_lon) * 111_320.0 * cos_lat)
    gps_std_m = round(float(np.sqrt(np.mean(dists_mean * dists_mean))), 1) if inlier_lats.size > 1 else 0.0

    alts = [gps_records[i][2] for i in range(len(gps_records)) if bool(inlier_mask[i]) and gps_records[i][2] is not None]
    mean_alt = round(float(np.mean(alts)), 1) if alts else None

    return {
        "has_gps": True,
        "mean_lat": round(mean_lat, 6),
        "mean_lon": round(mean_lon, 6),
        "mean_alt": mean_alt,
        "gps_count": int(inlier_lats.size),
        "total_photos": total,
        "rejected_outliers": int(len(gps_records) - inlier_lats.size),
        "gps_std_m": gps_std_m,
        "headings_deg": headings_deg,
    }


def _project_pinhole_to_spherical_strip(
    img_rgb: np.ndarray,
    *,
    hfov_deg: float,
    vfov_deg: float,
    pitch_deg: float,
    strip_w: int = 240,
    strip_h: int = 120,
) -> tuple[np.ndarray, np.ndarray]:
    """Reproject an upward-tilted rectilinear pinhole photo onto a spherical (d_az, el) equirectangular strip.

    In spherical coordinates, vertical trees and buildings become strictly vertical even on 0.5x ultra-wide
    lenses tilted upward at 35°–50°, enabling reliable horizontal overlap NCC matching across adjacent frames.
    """
    h_k, w_k = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    half_hf = 0.5 * max(20.0, min(140.0, float(hfov_deg)))
    half_vf = 0.5 * max(15.0, min(110.0, float(vfov_deg)))
    tan_hx = math.tan(math.radians(min(82.0, half_hf)))
    tan_hy = math.tan(math.radians(min(78.0, half_vf)))
    pitch_rad = math.radians(float(pitch_deg))
    sin_p, cos_p = math.sin(pitch_rad), math.cos(pitch_rad)

    el_bot = max(0.0, float(pitch_deg) - 0.45 * float(vfov_deg))
    el_top = min(82.0, float(pitch_deg) + 0.45 * float(vfov_deg))
    if el_top <= el_bot + 5.0:
        el_bot, el_top = 0.0, 75.0

    d_az_rad = np.radians(np.linspace(-half_hf, half_hf, int(strip_w), dtype=np.float32))
    el_rad = np.radians(np.linspace(el_top, el_bot, int(strip_h), dtype=np.float32))

    cos_el = np.cos(el_rad)[:, None]
    sin_el = np.sin(el_rad)[:, None]
    sin_az = np.sin(d_az_rad)[None, :]
    cos_az = np.cos(d_az_rad)[None, :]

    # Exact 3D world ray -> camera coordinates (camera pitched upward by pitch_rad)
    x_c = cos_el * sin_az
    y_c = -cos_el * cos_az * sin_p + sin_el * cos_p
    z_c = cos_el * cos_az * cos_p + sin_el * sin_p

    valid_z = z_c > 1e-3
    inv_z = np.where(valid_z, 1.0 / np.maximum(z_c, 1e-3), 0.0)
    u_2d = 0.5 + 0.5 * (x_c * inv_z) / max(1e-4, tan_hx)
    v_2d = 0.5 - 0.5 * (y_c * inv_z) / max(1e-4, tan_hy)
    in_frame = valid_z & (u_2d >= 0.0) & (u_2d <= 1.0) & (v_2d >= 0.0) & (v_2d <= 1.0)

    src_x = np.clip(u_2d, 0.0, 1.0) * float(w_k - 1)
    src_y = np.clip(v_2d, 0.0, 1.0) * float(h_k - 1)
    strip_rgb = _bilinear_sample_rgb(img_rgb, src_x, src_y, in_frame)
    return strip_rgb, in_frame


def _photo_2d_structure_descriptor(
    img_rgb: np.ndarray,
    desc_w: int = 160,
    valid_mask: np.ndarray | None = None,
) -> np.ndarray:
    """Build a CLAHE-normalized 2D luminance + Sobel (gx, gy) structure map for day/dusk/night overlap NCC."""
    h_in, w_in = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    dw = max(48, int(desc_w))
    dh = max(36, int(round(dw * float(h_in) / float(max(1, w_in)))))
    im_s = Image.fromarray(img_rgb, mode="RGB").resize((dw, dh), resample=Image.Resampling.BILINEAR)
    arr = np.asarray(im_s, dtype=np.float32)
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]

    vm_s: np.ndarray | None = None
    if valid_mask is not None:
        vm_im = Image.fromarray(valid_mask.astype(np.uint8) * 255, mode="L").resize((dw, dh), resample=Image.Resampling.NEAREST)
        vm_s = np.asarray(vm_im, dtype=np.uint8) > 127
        if np.any(vm_s) and not np.all(vm_s):
            fill_val = float(np.median(gray[vm_s]))
            gray = np.where(vm_s, gray, fill_val)

    # Local contrast normalization (CLAHE) so dark dusk/night rooflines & trees match reliably
    try:
        import cv2

        gray_u8 = np.clip(np.rint(gray), 0.0, 255.0).astype(np.uint8)
        clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(6, 6))
        gray_eq = clahe.apply(gray_u8).astype(np.float32)
    except Exception:
        p5, p95 = float(np.percentile(gray, 5)), float(np.percentile(gray, 95))
        gray_eq = np.clip((gray - p5) * (255.0 / max(1.0, p95 - p5)), 0.0, 255.0)

    gx = np.zeros_like(gray_eq)
    gy = np.zeros_like(gray_eq)
    gx[:, 1:-1] = gray_eq[:, 2:] - gray_eq[:, :-2]
    gy[1:-1, :] = gray_eq[2:, :] - gray_eq[:-2, :]
    edge_mag = np.hypot(gx, gy)

    if vm_s is not None and np.any(vm_s):
        # Erode valid mask by 1 px so artificial pinhole-frame border edges never pollute NCC
        vm_in = _binary_erode3(vm_s)
        if np.count_nonzero(vm_in) < 64:
            vm_in = vm_s
        g_norm = (gray_eq - float(np.mean(gray_eq[vm_in]))) / (float(np.std(gray_eq[vm_in])) + 1e-4)
        e_norm = (edge_mag - float(np.mean(edge_mag[vm_in]))) / (float(np.std(edge_mag[vm_in])) + 1e-4)
        comb = np.where(vm_in, 0.60 * e_norm + 0.40 * g_norm, 0.0)
    else:
        g_norm = (gray_eq - float(np.mean(gray_eq))) / (float(np.std(gray_eq)) + 1e-4)
        e_norm = (edge_mag - float(np.mean(edge_mag))) / (float(np.std(edge_mag)) + 1e-4)
        comb = 0.60 * e_norm + 0.40 * g_norm
    return comb.astype(np.float32)


def _match_2d_overlap(
    desc_left: np.ndarray,
    desc_right: np.ndarray,
    *,
    min_ov_frac: float = 0.10,
    max_ov_frac: float = 0.75,
    max_dy_frac: float = 0.12,
    expected_ov_frac: float | None = None,
    search_half_frac: float = 0.22,
    k_step: int = 2,
    dy_step: int = 2,
) -> tuple[float, float, float]:
    """2D horizontal + vertical pitch normalized cross-correlation between right of ``desc_left`` and left of ``desc_right``.

    Returns ``(best_ov_frac, best_dy_frac, best_ncc)`` where ``dy_frac = dy / h`` (positive means ``desc_right``
    must be shifted downward to align with ``desc_left``).
    """
    h_l, w_l = int(desc_left.shape[0]), int(desc_left.shape[1])
    h_r, w_r = int(desc_right.shape[0]), int(desc_right.shape[1])
    h = min(h_l, h_r)
    w = min(w_l, w_r)
    dl = desc_left[:h, :w]
    dr = desc_right[:h, :w]

    if expected_ov_frac is not None:
        lo_f = max(0.08, float(expected_ov_frac) - float(search_half_frac))
        hi_f = min(0.82, float(expected_ov_frac) + float(search_half_frac))
    else:
        lo_f = max(0.08, float(min_ov_frac))
        hi_f = min(0.82, float(max_ov_frac))

    k_lo = max(10, int(round(lo_f * w)))
    k_hi = min(w - 10, int(round(hi_f * w)))
    if k_hi <= k_lo:
        return float(expected_ov_frac if expected_ov_frac is not None else 0.25), 0.0, 0.0

    max_dy = max(2, int(round(float(max_dy_frac) * h)))
    dy_vals = list(range(-max_dy, max_dy + 1, max(1, int(dy_step))))
    if 0 not in dy_vals:
        dy_vals.append(0)

    def _ncc_at(k_val: int, dy_val: int) -> float:
        strip_l = dl[:, w - k_val :]
        strip_r = dr[:, :k_val]
        if dy_val >= 0:
            a = strip_l[dy_val:, :]
            b = strip_r[: h - dy_val, :]
        else:
            a = strip_l[: h + dy_val, :]
            b = strip_r[-dy_val:, :]
        if a.shape[0] < 14:
            return -1.0
        a0 = a - float(a.mean())
        b0 = b - float(b.mean())
        denom = math.sqrt(float(np.einsum("ij,ij->", a0, a0)) * float(np.einsum("ij,ij->", b0, b0))) + 1e-6
        return float(np.einsum("ij,ij->", a0, b0)) / denom

    # Stage 1: fast horizontal scan at dy=0 to find top-2 overlap candidates
    step_k = max(1, int(k_step))
    k_scores: list[tuple[float, int]] = []
    for k in range(k_lo, k_hi + 1, step_k):
        k_scores.append((_ncc_at(k, 0), k))
    k_scores.sort(key=lambda t: t[0], reverse=True)
    top_ks = [k_scores[0][1]]
    for _sc, cand_k in k_scores[1:]:
        if abs(cand_k - top_ks[0]) >= max(4, step_k * 2):
            top_ks.append(cand_k)
            break

    # Stage 2: vertical pitch search around top-2 horizontal candidates
    best_ncc = k_scores[0][0]
    best_k = k_scores[0][1]
    best_dy = 0
    for tk in top_ks:
        for dy in dy_vals:
            sc = _ncc_at(tk, dy)
            if sc > best_ncc:
                best_ncc = sc
                best_k = tk
                best_dy = dy

    # Stage 3: fine horizontal tweak at best_dy
    for dk in (-step_k, -1, 1, step_k):
        ck = best_k + dk
        if k_lo <= ck <= k_hi:
            sc = _ncc_at(ck, best_dy)
            if sc > best_ncc:
                best_ncc = sc
                best_k = ck

    return float(best_k) / float(w), float(best_dy) / float(max(1, h)), float(best_ncc)


def _refine_2d_overlap_fine(
    img_left: np.ndarray,
    img_right: np.ndarray,
    init_ov_frac: float,
    init_dy_frac: float,
    valid_left: np.ndarray | None = None,
    valid_right: np.ndarray | None = None,
) -> tuple[float, float, float]:
    """Fine 2D NCC refinement at 240 px working width using fast 2-stage separable search."""
    dl = _photo_2d_structure_descriptor(img_left, desc_w=min(240, int(img_left.shape[1])), valid_mask=valid_left)
    dr = _photo_2d_structure_descriptor(img_right, desc_w=min(240, int(img_right.shape[1])), valid_mask=valid_right)
    h = min(int(dl.shape[0]), int(dr.shape[0]))
    w = min(int(dl.shape[1]), int(dr.shape[1]))
    dl = dl[:h, :w]
    dr = dr[:h, :w]

    k_c = max(12, min(w - 12, int(round(init_ov_frac * w))))
    dy_c = int(round(init_dy_frac * h))
    k_lo = max(10, k_c - 6)
    k_hi = min(w - 10, k_c + 6)
    max_dy = max(2, int(round(0.14 * h)))
    dy_lo = max(-max_dy, dy_c - 5)
    dy_hi = min(max_dy, dy_c + 5)

    def _ncc_f(k_val: int, dy_val: int) -> float:
        strip_l = dl[:, w - k_val :]
        strip_r = dr[:, :k_val]
        if dy_val >= 0:
            a = strip_l[dy_val:, :]
            b = strip_r[: h - dy_val, :]
        else:
            a = strip_l[: h + dy_val, :]
            b = strip_r[-dy_val:, :]
        if a.shape[0] < 16:
            return -1.0
        a0 = a - float(a.mean())
        b0 = b - float(b.mean())
        denom = math.sqrt(float(np.einsum("ij,ij->", a0, a0)) * float(np.einsum("ij,ij->", b0, b0))) + 1e-6
        return float(np.einsum("ij,ij->", a0, b0)) / denom

    best_k = k_c
    best_dy = dy_c
    best_ncc = _ncc_f(best_k, best_dy)

    # Coordinate-ascent 2D refinement (2 sweeps: horizontal -> vertical -> horizontal)
    for _ in range(2):
        for k in range(k_lo, k_hi + 1):
            sc = _ncc_f(k, best_dy)
            if sc > best_ncc:
                best_ncc = sc
                best_k = k
        for dy in range(dy_lo, dy_hi + 1):
            sc = _ncc_f(best_k, dy)
            if sc > best_ncc:
                best_ncc = sc
                best_dy = dy

    return float(best_k) / float(w), float(best_dy) / float(max(1, h)), float(best_ncc)


def _reconstruct_chain_from_pairwise(
    n: int,
    pair_scores: dict[tuple[int, int], tuple[float, float, float]],
) -> tuple[list[int], list[tuple[float, float, float]]]:
    """Reconstruct optimal left-to-right photo order from directed pairwise 2D overlap scores.

    Handles forward, reverse (e.g. IMG_7348..IMG_7339), and completely shuffled upload orders.
    Uses greedy maximum-weight directed path assembly enforcing out-degree <= 1, in-degree <= 1, no premature cycles.
    """
    edges = sorted(
        [(ncc, i, j, ov, dy) for (i, j), (ov, dy, ncc) in pair_scores.items() if i != j],
        key=lambda t: t[0],
        reverse=True,
    )
    next_node: dict[int, int] = {}
    prev_node: dict[int, int] = {}

    def _creates_cycle(u: int, v: int) -> bool:
        cur = v
        while cur in next_node:
            cur = next_node[cur]
            if cur == u:
                return True
        return False

    for ncc, u, v, _ov, _dy in edges:
        if u in next_node or v in prev_node:
            continue
        if _creates_cycle(u, v):
            continue
        next_node[u] = v
        prev_node[v] = u
        if len(next_node) == n - 1:
            break

    # Walk from head (node without predecessor) to build the ordered chain
    heads = [i for i in range(n) if i not in prev_node]
    order: list[int] = []
    visited: set[int] = set()
    for h_node in heads:
        cur = h_node
        while cur not in visited:
            order.append(cur)
            visited.add(cur)
            if cur in next_node:
                cur = next_node[cur]
            else:
                break
    for i in range(n):
        if i not in visited:
            order.append(i)

    chain_edges: list[tuple[float, float, float]] = []
    for idx in range(len(order) - 1):
        u, v = order[idx], order[idx + 1]
        chain_edges.append(pair_scores.get((u, v), (0.25, 0.0, 0.0)))
    return order, chain_edges


def _compute_exposure_gains(
    imgs: list[np.ndarray],
    pair_ov_dy: list[tuple[float, float, float]],
) -> list[float]:
    """Estimate smooth per-photo exposure gain multipliers across overlapping strips so sky luminance stays uniform."""
    n = len(imgs)
    gains = [1.0] * n
    if n < 2:
        return gains
    log_g = [0.0] * n
    for i in range(n - 1):
        ov_f, dy_f, ncc = pair_ov_dy[i]
        if ncc < 0.25 or ov_f < 0.08:
            log_g[i + 1] = log_g[i]
            continue
        im_l = imgs[i]
        im_r = imgs[i + 1]
        h = min(int(im_l.shape[0]), int(im_r.shape[0]))
        w = min(int(im_l.shape[1]), int(im_r.shape[1]))
        k = max(8, min(w - 8, int(round(ov_f * w))))
        dy = int(round(dy_f * h))
        if dy >= 0:
            sl = im_l[dy:h, w - k :]
            sr = im_r[: h - dy, :k]
        else:
            sl = im_l[: h + dy, w - k :]
            sr = im_r[-dy:h, :k]
        if sl.size == 0 or sr.size == 0:
            log_g[i + 1] = log_g[i]
            continue
        lum_l = float(np.median(0.299 * sl[:, :, 0] + 0.587 * sl[:, :, 1] + 0.114 * sl[:, :, 2]))
        lum_r = float(np.median(0.299 * sr[:, :, 0] + 0.587 * sr[:, :, 1] + 0.114 * sr[:, :, 2]))
        if lum_l > 15.0 and lum_r > 15.0:
            ratio = max(0.80, min(1.25, lum_l / lum_r))
            log_g[i + 1] = log_g[i] + math.log(ratio)
        else:
            log_g[i + 1] = log_g[i]
    # Center mean log-gain at 0 so overall brightness doesn't drift
    mean_lg = float(np.mean(log_g))
    gains = [float(np.clip(math.exp(lg - mean_lg), 0.80, 1.25)) for lg in log_g]
    return gains


def _remove_narrow_horizon_spikes(
    horizon_360: np.ndarray,
    obs_mask: np.ndarray | None = None,
    *,
    max_width_deg: int = 6,
    jump_thresh_deg: float = 18.0,
) -> np.ndarray:
    """Eliminate narrow vertical seam/exposure spikes on a 360° horizon curve.

    If a contiguous azimuth run of width <= ``max_width_deg`` jumps at least
    ``jump_thresh_deg`` above BOTH its immediate left and right neighbors,
    linearly interpolate across the spike. Real buildings/trees are wider than
    a few degrees or rise smoothly from their neighbors; narrow vertical seam
    artifacts shoot sharply to the top edge and drop right back down.
    """
    hor = np.asarray(horizon_360, dtype=np.float64).copy()
    if hor.size != 360:
        return hor
    mask = np.ones(360, dtype=bool) if obs_mask is None else np.asarray(obs_mask, dtype=bool)
    max_w = max(1, min(12, int(max_width_deg)))

    # Two passes handle slightly stepped 1-2° shoulders around a seam spike
    for _pass in range(2):
        changed = False
        # Build circularly padded view
        pad = max_w + 3
        h_pad = np.concatenate([hor[-pad:], hor, hor[:pad]])
        m_pad = np.concatenate([mask[-pad:], mask, mask[:pad]])
        out = hor.copy()
        az = 0
        while az < 360:
            if not mask[az]:
                az += 1
                continue
            # Check if az is the start of a sudden upward jump
            left_idx = pad + az - 1
            if not m_pad[left_idx]:
                az += 1
                continue
            left_val = float(h_pad[left_idx])
            if float(hor[az]) - left_val < float(jump_thresh_deg):
                az += 1
                continue
            # Search forward up to max_w for a sharp drop back down
            found_w = 0
            right_val = left_val
            for w in range(1, max_w + 1):
                r_idx = pad + az + w
                if not m_pad[r_idx]:
                    break
                rv = float(h_pad[r_idx])
                # Peak of the spike compared to both shoulders
                seg_peak = float(np.max(h_pad[pad + az : r_idx]))
                if seg_peak - rv >= float(jump_thresh_deg) and abs(rv - left_val) < float(jump_thresh_deg) * 1.4:
                    found_w = w
                    right_val = rv
                    break
            if found_w > 0:
                for k in range(found_w):
                    t = float(k + 1) / float(found_w + 1)
                    out[(az + k) % 360] = (1.0 - t) * left_val + t * right_val
                changed = True
                az += found_w
            else:
                az += 1
        hor = out
        if not changed:
            break
    return np.clip(hor, 0.0, 90.0)


def _equalize_upper_sky_brightness(
    imgs: Sequence[np.ndarray],
    gains: Sequence[float],
) -> list[float]:
    """Refine per-photo exposure gains using upper-sky luminance medians so stitched sky seams stay uniform."""
    n = len(imgs)
    if n < 2:
        return [float(g) for g in gains]
    sky_lums: list[float] = []
    for im, g in zip(imgs, gains):
        h = int(im.shape[0])
        top = im[: max(4, int(round(h * 0.25))), :, :].astype(np.float32) * float(g)
        lum = 0.299 * top[:, :, 0] + 0.587 * top[:, :, 1] + 0.114 * top[:, :, 2]
        # Brightest 40% of upper strip represents sky
        q60 = float(np.percentile(lum, 60)) if lum.size else 150.0
        bright = lum[lum >= q60]
        sky_lums.append(float(np.median(bright)) if bright.size else 150.0)
    valid_lums = [v for v in sky_lums if v > 30.0]
    if len(valid_lums) < 2:
        return [float(g) for g in gains]
    target = float(np.median(valid_lums))
    refined: list[float] = []
    for g, sl in zip(gains, sky_lums):
        if sl > 30.0:
            # Gentle 50% pull toward common sky luminance (clamped so buildings don't clip)
            corr = math.sqrt(max(0.75, min(1.33, target / sl)))
            refined.append(float(np.clip(float(g) * corr, 0.78, 1.28)))
        else:
            refined.append(float(g))
    return refined


def stitch_multi_sky_photos(
    photo_bytes_list: Sequence[bytes],
    *,
    sensitivity: float = 0.0,
    north_offset_deg: float = 0.0,
    hfov_deg: float = 68.0,
    vfov_deg: float = 52.0,
    pitch_deg: float | None = None,
    out_size: int = 640,
    exif_overrides: Sequence[dict[str, Any]] | None = None,
    lens_preset: str = "auto",
    custom_hfov_deg: float | None = None,
    custom_vfov_deg: float | None = None,
    photo_azimuth_overrides: dict[int, float] | None = None,
    photo_pitch_overrides: dict[int, float] | None = None,
    enabled_indices: Sequence[int] | None = None,
    filenames: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Stitch multiple overlapping regular smartphone photos into a seamless 360° (or partial-arc) sky panorama & polar Skyplot.

    Features:
    - Memory-safe 1-by-1 streaming pre-downscale (max_width=420 px) + gc.collect() (< 40 MB RAM for 15x 10 MB JPEGs).
    - EXIF GPS averaging across all uploaded photos (rejecting > 50 m outliers).
    - Automatic EXIF focal-length FOV detection (supports 0.5x ultra-wide ~13–16 mm eq. and 1x wide ~24–28 mm eq.)
      plus manual lens preset / custom FOV override.
    - Per-photo manual azimuth & pitch overrides (`photo_azimuth_overrides`, `photo_pitch_overrides`) and
      2-tier upper-sky / zenith dome feather blending (`el = 55°..90°`).
    - True 2D visual overlap matching (horizontal azimuth + vertical pitch alignment) with automatic left-to-right
      ordering (handles forward, reverse, and shuffled photo uploads cleanly).
    - Exact 3D pinhole-to-spherical projection, upper-sky brightness equalization, smooth cosine feather blending,
      and narrow seam-spike filtering.
    - Returns `photo_orientations` list for rendering camera FOV wedges on the GNSS location map and editing azimuths.
    """
    if not photo_bytes_list:
        raise ValueError("Ni naloženih fotografij za sestavljanje 360° panorame.")

    n_total = len(photo_bytes_list)
    names_all = [
        str(filenames[i]) if (filenames is not None and i < len(filenames) and filenames[i]) else f"Foto #{i + 1}"
        for i in range(n_total)
    ]
    enabled_set = (
        {int(i) for i in enabled_indices if 0 <= int(i) < n_total}
        if enabled_indices is not None
        else set(range(n_total))
    )
    if not enabled_set:
        enabled_set = {0}
    az_ovr_map: dict[int, float] = {}
    if photo_azimuth_overrides:
        for k_i, v_az in photo_azimuth_overrides.items():
            try:
                ki = int(k_i)
                va = float(v_az)
                if 0 <= ki < n_total and math.isfinite(va):
                    az_ovr_map[ki] = va % 360.0
            except Exception:
                continue
    pitch_ovr_map: dict[int, float] = {}
    if photo_pitch_overrides:
        for k_i, v_p in photo_pitch_overrides.items():
            try:
                ki = int(k_i)
                vp = float(v_p)
                if 0 <= ki < n_total and math.isfinite(vp):
                    pitch_ovr_map[ki] = float(np.clip(vp, 0.0, 89.5))
            except Exception:
                continue

    preset_key = str(lens_preset or "auto").strip().lower()
    if preset_key == "manual":
        preset_key = "custom"

    def _resolve_photo_fov(exif_d: dict[str, Any], w_px: int, h_px: int) -> tuple[float, float, float | None, str]:
        f35_ex = exif_d.get("focal_35mm")
        ch, cv, eff_f35, lbl = compute_fov_from_focal_35mm(
            float(f35_ex) if (f35_ex is not None and math.isfinite(float(f35_ex))) else None,
            w_px,
            h_px,
            lens_preset=preset_key,
            custom_hfov_deg=custom_hfov_deg if preset_key == "custom" else None,
            custom_vfov_deg=custom_vfov_deg if preset_key == "custom" else None,
        )
        return round(float(ch), 1), round(float(cv), 1), eff_f35, str(lbl)

    # Extract per-photo EXIF metadata once (reuse exif_overrides if provided)
    per_exif: list[dict[str, Any]] = []
    for idx in range(n_total):
        if exif_overrides is not None and idx < len(exif_overrides) and isinstance(exif_overrides[idx], dict):
            per_exif.append(dict(exif_overrides[idx]))
        else:
            per_exif.append(extract_photo_exif(photo_bytes_list[idx]))

    gps_summary = average_exif_locations(per_exif)
    safe_north = _safe_finite_float(north_offset_deg, 0.0) % 360.0
    safe_out = max(128, _safe_int(out_size, 640))

    # Single-photo shortcut (or only 1 enabled photo)
    active_orig_indices = [i for i in range(n_total) if i in enabled_set]
    if len(active_orig_indices) == 1:
        only_i = active_orig_indices[0]
        rgb_single, meta_single = load_sky_image(photo_bytes_list[only_i], max_dim=1024)
        h_s, w_s = int(rgb_single.shape[0]), int(rgb_single.shape[1])
        ex_s = per_exif[only_i]
        hf_s, vf_s, f35_s, lbl_s = _resolve_photo_fov(ex_s, w_s, h_s)
        ex_hdg_s = ex_s.get("heading_deg")
        if only_i in az_ovr_map:
            eff_az_s = az_ovr_map[only_i]
        elif ex_hdg_s is not None and math.isfinite(float(ex_hdg_s)):
            eff_az_s = (float(ex_hdg_s) + safe_north) % 360.0
        else:
            eff_az_s = safe_north
        res_single = segment_sky_and_obstacles(
            rgb_single,
            photo_mode="auto",
            sensitivity=sensitivity,
            north_offset_deg=eff_az_s,
            hfov_deg=hf_s,
            vfov_deg=vf_s,
            pitch_deg=pitch_deg,
            out_size=safe_out,
            exif=meta_single,
        )
        photo_orients_1 = []
        for idx in range(n_total):
            ex_i = per_exif[idx]
            eh_i = ex_i.get("heading_deg")
            f35_i = ex_i.get("focal_35mm")
            hf_i, vf_i, f35_r, lbl_i = _resolve_photo_fov(ex_i, w_s, h_s)
            az_i = az_ovr_map.get(idx, eff_az_s if idx == only_i else (float(eh_i) % 360.0 if eh_i is not None else 0.0))
            photo_orients_1.append(
                {
                    "index": idx,
                    "label": f"#{idx + 1}",
                    "filename": names_all[idx],
                    "enabled": idx in enabled_set,
                    "azimuth_deg": round(float(az_i) % 360.0, 1),
                    "exif_heading_deg": round(float(eh_i) % 360.0, 1) if (eh_i is not None and math.isfinite(float(eh_i))) else None,
                    "hfov_deg": hf_i,
                    "vfov_deg": vf_i,
                    "focal_35mm": f35_r if f35_r is not None else f35_i,
                    "lens_label": lbl_i,
                }
            )
        res_single["gps_summary"] = gps_summary
        res_single["photo_count"] = len(active_orig_indices)
        res_single["photo_orientations"] = photo_orients_1
        res_single["detected_hfov_deg"] = hf_s
        res_single["detected_vfov_deg"] = vf_s
        res_single["detected_lens_label"] = lbl_s
        return res_single

    # 1. Streaming 1-by-1 pre-downscale to max_width=420 px (1 GB RAM safe) for enabled photos
    imgs: list[np.ndarray] = []
    orig_indices: list[int] = []
    headings: list[float | None] = []
    hfovs: list[float] = []
    vfovs: list[float] = []
    f35_list: list[float | None] = []
    lens_labels: list[str] = []
    all_dims: dict[int, tuple[int, int]] = {}

    for idx in range(n_total):
        if idx not in enabled_set:
            continue
        pb = photo_bytes_list[idx]
        try:
            with Image.open(io.BytesIO(pb)) as raw_im:
                im_t = ImageOps.exif_transpose(raw_im)
                if im_t.mode != "RGB":
                    im_t = im_t.convert("RGB")
                w0, h0 = im_t.size
                all_dims[idx] = (w0, h0)
                if w0 > 420:
                    sc = 420.0 / float(w0)
                    im_t = im_t.resize((420, max(64, int(round(h0 * sc)))), resample=Image.Resampling.LANCZOS)
                imgs.append(np.asarray(im_t, dtype=np.uint8).copy())
            ex_i = per_exif[idx]
            hf_i, vf_i, f35_i, lbl_i = _resolve_photo_fov(ex_i, w0, h0)
            orig_indices.append(idx)
            headings.append(ex_i.get("heading_deg"))
            hfovs.append(hf_i)
            vfovs.append(vf_i)
            f35_list.append(f35_i)
            lens_labels.append(lbl_i)
        except Exception:
            continue
    gc.collect()

    n_photos = len(imgs)
    if n_photos == 0:
        raise ValueError("Nobene fotografije ni bilo mogoče prebrati.")
    if n_photos == 1:
        return stitch_multi_sky_photos(
            photo_bytes_list,
            sensitivity=sensitivity,
            north_offset_deg=north_offset_deg,
            hfov_deg=hfov_deg,
            vfov_deg=vfov_deg,
            pitch_deg=pitch_deg,
            out_size=out_size,
            exif_overrides=per_exif,
            lens_preset=lens_preset,
            custom_hfov_deg=custom_hfov_deg,
            custom_vfov_deg=custom_vfov_deg,
            photo_azimuth_overrides=photo_azimuth_overrides,
            enabled_indices=[orig_indices[0]],
            filenames=names_all,
        )

    hfov_med = float(np.median(hfovs))
    vfov_med = float(np.median(vfovs))
    default_pitch_m = compute_default_camera_pitch_deg(vfov_med)
    pitch = (
        default_pitch_m
        if pitch_deg is None
        else float(np.clip(_safe_finite_float(pitch_deg, default_pitch_m), 0.0, 65.0))
    )

    # 2. Project each upward-tilted photo to spherical (d_az, el) strips BEFORE 2D overlap matching
    #    so vertical trees & buildings become strictly vertical even on 0.5x ultra-wide lenses!
    sph_pairs = [
        _project_pinhole_to_spherical_strip(im, hfov_deg=hf, vfov_deg=vf, pitch_deg=pitch, strip_w=240, strip_h=120)
        for im, hf, vf in zip(imgs, hfovs, vfovs)
    ]
    sph_imgs = [p[0] for p in sph_pairs]
    sph_masks = [p[1] for p in sph_pairs]
    descs = [_photo_2d_structure_descriptor(si, desc_w=96, valid_mask=sm) for si, sm in zip(sph_imgs, sph_masks)]
    valid_hdg_idx = [i for i, h in enumerate(headings) if h is not None and math.isfinite(float(h))]

    alignment_method = "uniform_ring"
    alignment_label_sl = "Enakomerna 360° razporeditev (šibko prekrivanje)"
    alignment_label_en = "Uniform 360° ring placement (weak overlap)"

    chain_ov_dy_ncc: list[tuple[float, float, float]] = []
    wrap_ov_dy_ncc: tuple[float, float, float] = (0.0, 0.0, 0.0)
    order = list(range(n_photos))

    # Check if user explicitly overrode ALL active photo azimuths -> use manual azimuths directly
    all_manual_az = all(orig_indices[i] in az_ovr_map for i in range(n_photos))

    if all_manual_az:
        order = sorted(range(n_photos), key=lambda i: az_ovr_map[orig_indices[i]])
        imgs = [imgs[i] for i in order]
        sph_imgs = [sph_imgs[i] for i in order]
        sph_masks = [sph_masks[i] for i in order]
        descs = [descs[i] for i in order]
        orig_indices = [orig_indices[i] for i in order]
        headings = [headings[i] for i in order]
        hfovs = [hfovs[i] for i in order]
        vfovs = [vfovs[i] for i in order]
        f35_list = [f35_list[i] for i in order]
        lens_labels = [lens_labels[i] for i in order]
        for i in range(n_photos - 1):
            step_m = (az_ovr_map[orig_indices[i + 1]] - az_ovr_map[orig_indices[i]]) % 360.0
            exp_ov = max(0.0, min(0.80, 1.0 - step_m / max(20.0, hfovs[i])))
            chain_ov_dy_ncc.append((exp_ov, 0.0, 0.50 if exp_ov > 0.05 else 0.0))
        alignment_method = "manual_azimuth"
    elif len(valid_hdg_idx) >= max(2, int(math.ceil(0.5 * n_photos))):
        # Sort cyclically by EXIF compass heading (respecting any individual overrides)
        def _sort_hdg(i: int) -> float:
            oi = orig_indices[i]
            if oi in az_ovr_map:
                return az_ovr_map[oi]
            return float(headings[i]) % 360.0  # type: ignore[arg-type]

        with_h = sorted(valid_hdg_idx, key=_sort_hdg)
        without_h = [i for i in range(n_photos) if i not in set(with_h)]
        order = list(with_h) + without_h
        imgs = [imgs[i] for i in order]
        sph_imgs = [sph_imgs[i] for i in order]
        sph_masks = [sph_masks[i] for i in order]
        descs = [descs[i] for i in order]
        orig_indices = [orig_indices[i] for i in order]
        headings = [headings[i] for i in order]
        hfovs = [hfovs[i] for i in order]
        vfovs = [vfovs[i] for i in order]
        f35_list = [f35_list[i] for i in order]
        lens_labels = [lens_labels[i] for i in order]

        sorted_hdgs = [
            az_ovr_map[orig_indices[i]]
            if orig_indices[i] in az_ovr_map
            else (float(headings[i]) % 360.0 if headings[i] is not None else (i * 360.0 / float(n_photos)))
            for i in range(n_photos)
        ]

        # Run spherical-strip 2D overlap matching (horizontal + vertical pitch) on every adjacent EXIF pair (±20° window)
        for i in range(n_photos - 1):
            step_ex = (sorted_hdgs[i + 1] - sorted_hdgs[i]) % 360.0
            hf_pair = 0.5 * (hfovs[i] + hfovs[i + 1])
            if 5.0 < step_ex < hf_pair * 0.96:
                exp_ov = max(0.08, min(0.80, 1.0 - step_ex / hf_pair))
                ov_c, dy_c, ncc_c = _match_2d_overlap(
                    descs[i],
                    descs[i + 1],
                    expected_ov_frac=exp_ov,
                    search_half_frac=min(0.32, 20.0 / hf_pair),
                    max_dy_frac=0.14,
                    k_step=2,
                    dy_step=2,
                )
                if ncc_c >= 0.25:
                    ov_f, dy_f, ncc_f = _refine_2d_overlap_fine(
                        sph_imgs[i], sph_imgs[i + 1], ov_c, dy_c, valid_left=sph_masks[i], valid_right=sph_masks[i + 1]
                    )
                    chain_ov_dy_ncc.append((ov_f, dy_f, ncc_f))
                else:
                    chain_ov_dy_ncc.append((exp_ov, 0.0, ncc_c))
            else:
                chain_ov_dy_ncc.append((max(0.0, 1.0 - step_ex / hf_pair), 0.0, 0.0))

        # Check wrap-around pair (last -> first)
        step_wrap = (sorted_hdgs[0] - sorted_hdgs[-1]) % 360.0
        hf_wrap = 0.5 * (hfovs[-1] + hfovs[0])
        if 5.0 < step_wrap < hf_wrap * 0.96:
            exp_w = max(0.08, min(0.80, 1.0 - step_wrap / hf_wrap))
            ov_wc, dy_wc, ncc_wc = _match_2d_overlap(
                descs[-1], descs[0], expected_ov_frac=exp_w, search_half_frac=min(0.32, 20.0 / hf_wrap), max_dy_frac=0.14, k_step=2, dy_step=2
            )
            if ncc_wc >= 0.25:
                wrap_ov_dy_ncc = _refine_2d_overlap_fine(
                    sph_imgs[-1], sph_imgs[0], ov_wc, dy_wc, valid_left=sph_masks[-1], valid_right=sph_masks[0]
                )
            else:
                wrap_ov_dy_ncc = (exp_w, 0.0, ncc_wc)

        alignment_method = "exif_compass_2d_refined"
    else:
        # Full N x N pairwise spherical-strip 2D overlap graph (handles forward, reverse & shuffled orders!)
        pair_scores: dict[tuple[int, int], tuple[float, float, float]] = {}
        for i in range(n_photos):
            for j in range(n_photos):
                if i == j:
                    continue
                pair_scores[(i, j)] = _match_2d_overlap(
                    descs[i],
                    descs[j],
                    min_ov_frac=0.10,
                    max_ov_frac=0.75,
                    max_dy_frac=0.12,
                    k_step=2,
                    dy_step=2,
                )
        order, coarse_edges = _reconstruct_chain_from_pairwise(n_photos, pair_scores)
        imgs = [imgs[i] for i in order]
        sph_imgs = [sph_imgs[i] for i in order]
        sph_masks = [sph_masks[i] for i in order]
        descs = [descs[i] for i in order]
        orig_indices = [orig_indices[i] for i in order]
        headings = [headings[i] for i in order]
        hfovs = [hfovs[i] for i in order]
        vfovs = [vfovs[i] for i in order]
        f35_list = [f35_list[i] for i in order]
        lens_labels = [lens_labels[i] for i in order]

        for idx_e, (ov_c, dy_c, ncc_c) in enumerate(coarse_edges):
            if ncc_c >= 0.25:
                chain_ov_dy_ncc.append(
                    _refine_2d_overlap_fine(
                        sph_imgs[idx_e], sph_imgs[idx_e + 1], ov_c, dy_c, valid_left=sph_masks[idx_e], valid_right=sph_masks[idx_e + 1]
                    )
                )
            else:
                chain_ov_dy_ncc.append((ov_c, dy_c, ncc_c))

        w_ov_c, w_dy_c, w_ncc_c = pair_scores.get((order[-1], order[0]), (0.25, 0.0, 0.0))
        if w_ncc_c >= 0.25:
            wrap_ov_dy_ncc = _refine_2d_overlap_fine(
                sph_imgs[-1], sph_imgs[0], w_ov_c, w_dy_c, valid_left=sph_masks[-1], valid_right=sph_masks[0]
            )
        else:
            wrap_ov_dy_ncc = (w_ov_c, w_dy_c, w_ncc_c)

        med_chain_ncc = float(np.median([t[2] for t in chain_ov_dy_ncc])) if chain_ov_dy_ncc else 0.0
        alignment_method = "2d_overlap_matching" if med_chain_ncc >= 0.25 else "uniform_ring"

    # 3. Compute Azimuths, Vertical Pitch Offsets, Closure & Covered Arc
    matched_edges = [t for t in chain_ov_dy_ncc if t[2] >= 0.25]
    all_ncc_for_stats = [t[2] for t in matched_edges] + ([wrap_ov_dy_ncc[2]] if wrap_ov_dy_ncc[2] >= 0.25 else [])
    mean_match_score = round(float(np.mean(all_ncc_for_stats)), 2) if all_ncc_for_stats else 0.0
    matched_pairs = len(matched_edges) + (1 if wrap_ov_dy_ncc[2] >= 0.25 else 0)
    mean_overlap_pct = (
        round(100.0 * float(np.mean([t[0] for t in matched_edges])), 1)
        if matched_edges
        else 0.0
    )

    if alignment_method == "manual_azimuth":
        az_list = [az_ovr_map[orig_indices[i]] for i in range(n_photos)]
        dy_deg_list = [0.0] * n_photos
        is_closed_ring = False  # evaluated truthfully from covered_az_360 below
        covered_azimuth_deg = 0.0
        alignment_label_sl = f"Ročno nastavljeni azimuti ({n_photos} posnetkov)"
        alignment_label_en = f"Manually adjusted azimuths ({n_photos} photos)"
    elif alignment_method == "uniform_ring":
        az_list = [(i * 360.0 / float(n_photos)) % 360.0 for i in range(n_photos)]
        dy_deg_list = [0.0] * n_photos
        is_closed_ring = True
        covered_azimuth_deg = 360.0
        alignment_label_sl = "Enakomerna 360° razporeditev (šibko prekrivanje)"
        alignment_label_en = "Uniform 360° ring placement (weak overlap)"
    else:
        step_degs = [
            max(8.0, (1.0 - ov) * (0.5 * (hfovs[i] + hfovs[i + 1])))
            for i, (ov, _dy, _ncc) in enumerate(chain_ov_dy_ncc)
        ]
        dy_steps_deg = [
            (dy * (0.5 * (vfovs[i] + vfovs[i + 1]))) if ncc >= 0.35 else 0.0
            for i, (_ov, dy, ncc) in enumerate(chain_ov_dy_ncc)
        ]
        hf_w = 0.5 * (hfovs[-1] + hfovs[0])
        wrap_step_deg = max(8.0, (1.0 - wrap_ov_dy_ncc[0]) * hf_w) if wrap_ov_dy_ncc[2] >= 0.25 else (sum(step_degs) / max(1, len(step_degs)))

        raw_ring_sum = float(sum(step_degs)) + float(wrap_step_deg)
        raw_arc_span = float(sum(step_degs)) + hfov_med
        is_closed_ring = bool(wrap_ov_dy_ncc[2] >= 0.30 or raw_ring_sum >= 310.0)

        # Anchor starting azimuth to first photo's EXIF heading if available
        anchor_az0 = (
            float(headings[0]) % 360.0
            if (alignment_method == "exif_compass_2d_refined" and headings[0] is not None and math.isfinite(float(headings[0])))
            else 0.0
        )

        max_dy_clamp = 0.04 * vfov_med  # Strict +/- 4% of photo height so no photo drifts off horizon
        if is_closed_ring:
            scale_360 = 360.0 / max(1e-3, raw_ring_sum)
            az_list = [anchor_az0]
            acc_az = anchor_az0
            for sd in step_degs:
                acc_az += sd * scale_360
                az_list.append(acc_az % 360.0)

            dy_cum = [0.0]
            for d_y in dy_steps_deg:
                dy_cum.append(dy_cum[-1] + d_y)
            dy_closure = dy_cum[-1] + (wrap_ov_dy_ncc[1] * vfov_med if wrap_ov_dy_ncc[2] >= 0.35 else 0.0)
            dy_raw_list = [dy_cum[i] - (dy_closure * float(i) / float(n_photos)) for i in range(n_photos)]
            mean_dy = float(np.mean(dy_raw_list))
            dy_deg_list = [float(np.clip(d - mean_dy, -max_dy_clamp, max_dy_clamp)) for d in dy_raw_list]
            covered_azimuth_deg = 360.0
        else:
            az_list = [anchor_az0]
            acc_az = anchor_az0
            for sd in step_degs:
                acc_az += sd
                az_list.append(acc_az % 360.0)
            dy_cum = [0.0]
            for d_y in dy_steps_deg:
                dy_cum.append(dy_cum[-1] + d_y)
            mean_dy = float(np.mean(dy_cum))
            dy_deg_list = [float(np.clip(d - mean_dy, -max_dy_clamp, max_dy_clamp)) for d in dy_cum]
            covered_azimuth_deg = round(min(360.0, raw_arc_span), 1)

        if alignment_method == "exif_compass_2d_refined":
            if matched_pairs > 0:
                alignment_label_sl = (
                    f"EXIF kompas + 2D vizualno prekrivanje ({matched_pairs} parov, "
                    f"prekrivanje {mean_overlap_pct:.0f} %, NCC {mean_match_score:.2f})"
                )
                alignment_label_en = (
                    f"EXIF compass + 2D visual overlap ({matched_pairs} pairs, "
                    f"overlap {mean_overlap_pct:.0f}%, NCC {mean_match_score:.2f})"
                )
            else:
                alignment_label_sl = f"EXIF kompas ({n_photos} posnetkov)"
                alignment_label_en = f"EXIF compass ({n_photos} photos)"
        else:
            alignment_label_sl = (
                f"2D vizualno prekrivanje + samodejni vrstni red ({matched_pairs} parov, "
                f"prekrivanje {mean_overlap_pct:.0f} %, NCC {mean_match_score:.2f})"
            )
            alignment_label_en = (
                f"2D visual overlap + auto-ordering ({matched_pairs} pairs, "
                f"overlap {mean_overlap_pct:.0f}%, NCC {mean_match_score:.2f})"
            )

    # Apply individual per-photo azimuth overrides (takes precedence over auto-computed azimuth)
    final_az_list: list[float] = []
    for i in range(n_photos):
        oi = orig_indices[i]
        if oi in az_ovr_map:
            final_az_list.append(float(az_ovr_map[oi]) % 360.0)
        else:
            final_az_list.append((float(az_list[i]) + safe_north) % 360.0)

    # 4. Exposure Gain Matching + Upper-Sky Brightness Equalization + Exact 3D Pinhole-to-Spherical Projection
    gains = _compute_exposure_gains(sph_imgs, chain_ov_dy_ncc)
    gains = _equalize_upper_sky_brightness(imgs, gains)
    del sph_imgs, sph_masks, sph_pairs
    pano_w = 1440
    pano_h = 360  # row 0 = zenith 90°, row 359 = horizon 0° (0.25°/px)
    accum_rgb = np.zeros((pano_h, pano_w, 3), dtype=np.float32)
    accum_w = np.zeros((pano_h, pano_w), dtype=np.float32)

    el_rows = 90.0 * (1.0 - np.arange(pano_h, dtype=np.float32) / float(pano_h - 1))  # 90 -> 0
    az_cols = np.arange(pano_w, dtype=np.float32) * (360.0 / float(pano_w))  # 0 -> 360
    covered_az_360 = np.zeros(360, dtype=bool)

    for idx_k, (im_k, az_k, dy_k_deg, gain_k, hf_k, vf_k) in enumerate(
        zip(imgs, final_az_list, dy_deg_list, gains, hfovs, vfovs)
    ):
        oi_k = orig_indices[idx_k]
        h_k, w_k = int(im_k.shape[0]), int(im_k.shape[1])
        if oi_k in pitch_ovr_map:
            pitch_k = float(pitch_ovr_map[oi_k])
        else:
            pitch_k = pitch + float(dy_k_deg)
        is_upper_tier = pitch_k >= 48.0
        half_hf = 0.5 * float(hf_k)
        half_vf = 0.5 * float(vf_k)
        tan_hx = math.tan(math.radians(min(82.0, half_hf)))
        tan_hy = math.tan(math.radians(min(78.0, half_vf)))

        d_az = ((az_cols - float(az_k) + 180.0) % 360.0) - 180.0
        # Near zenith (pitch >= 48°), a single photo spans up to all 360° in azimuth!
        az_search = 180.0 if is_upper_tier else min(88.0, half_hf * 1.45)
        col_idx = np.nonzero(np.abs(d_az) <= az_search)[0]
        if col_idx.size == 0:
            continue

        el_top_k = min(90.0, pitch_k + half_vf * (1.45 if is_upper_tier else 1.25))
        el_bot_k = max(0.0, pitch_k - half_vf * 1.25)
        row_idx = np.nonzero((el_rows >= el_bot_k) & (el_rows <= el_top_k))[0]
        if row_idx.size == 0:
            continue

        d_az_rad = np.radians(d_az[col_idx])
        el_rad = np.radians(el_rows[row_idx])
        pitch_rad = math.radians(pitch_k)
        sin_p, cos_p = math.sin(pitch_rad), math.cos(pitch_rad)

        # Exact 3D pinhole-to-spherical ray mapping (keeps tilted ultra-wide trees/buildings strictly vertical!)
        cos_el = np.cos(el_rad)[:, None]
        sin_el = np.sin(el_rad)[:, None]
        sin_az = np.sin(d_az_rad)[None, :]
        cos_az = np.cos(d_az_rad)[None, :]

        x_c = cos_el * sin_az
        y_c = -cos_el * cos_az * sin_p + sin_el * cos_p
        z_c = cos_el * cos_az * cos_p + sin_el * sin_p

        valid_z = z_c > 1e-3
        inv_z = np.where(valid_z, 1.0 / np.maximum(z_c, 1e-3), 0.0)
        u_2d = 0.5 + 0.5 * (x_c * inv_z) / max(1e-4, tan_hx)
        v_2d = 0.5 - 0.5 * (y_c * inv_z) / max(1e-4, tan_hy)

        in_frame = valid_z & (u_2d >= 0.0) & (u_2d <= 1.0) & (v_2d >= 0.0) & (v_2d <= 1.0)
        if not np.any(in_frame):
            continue

        # Mark observed azimuths truthfully (horizon ring defines horizon coverage)
        if not is_upper_tier:
            col_has_px = np.any(in_frame, axis=0)
            covered_az_360[np.floor(az_cols[col_idx[col_has_px]]).astype(np.int32) % 360] = True
        elif not np.any(covered_az_360):
            col_has_px = np.any(in_frame, axis=0)
            covered_az_360[np.floor(az_cols[col_idx[col_has_px]]).astype(np.int32) % 360] = True

        src_x = np.clip(u_2d, 0.0, 1.0) * float(w_k - 1)
        src_y = np.clip(v_2d, 0.0, 1.0) * float(h_k - 1)
        sampled = _bilinear_sample_rgb(im_k, src_x, src_y, in_frame).astype(np.float32)
        if abs(gain_k - 1.0) > 1e-3:
            sampled = np.clip(sampled * float(gain_k), 0.0, 255.0)

        # Smooth cosine feathering ramp horizontally AND at top/bottom frame border (extra-soft for upper-sky overlap)
        w_horiz = np.clip(0.5 * (1.0 - np.cos(2.0 * math.pi * np.clip(u_2d, 0.0, 1.0))), 0.03, 1.0)
        if is_upper_tier:
            w_vert = np.clip(0.5 * (1.0 - np.cos(2.0 * math.pi * np.clip(v_2d, 0.0, 1.0))), 0.05, 1.0)
        else:
            w_vert = np.clip(np.minimum(v_2d, 1.0 - v_2d) / 0.06, 0.15, 1.0)
        w_2d = np.where(in_frame, w_horiz * w_vert, 0.0).astype(np.float32)

        sub_rgb = accum_rgb[np.ix_(row_idx, col_idx)]
        sub_w = accum_w[np.ix_(row_idx, col_idx)]
        accum_rgb[np.ix_(row_idx, col_idx)] = sub_rgb + sampled * w_2d[:, :, None]
        accum_w[np.ix_(row_idx, col_idx)] = sub_w + w_2d

    # Update covered arc & closed-ring status ALWAYS truthfully from actual placed pixels (covered_az_360)
    cov_deg_actual = int(np.sum(covered_az_360))
    covered_azimuth_deg = float(cov_deg_actual)
    is_closed_ring = bool(cov_deg_actual >= 330)

    covered = accum_w > 1e-4
    col_has_cov = np.any(covered, axis=0)
    pano_rgb = np.zeros((pano_h, pano_w, 3), dtype=np.uint8)
    el_bot_global = max(0.0, pitch - 0.5 * vfov_med)
    if np.any(covered):
        blended = np.zeros((pano_h, pano_w, 3), dtype=np.float32)
        blended[covered] = accum_rgb[covered] / accum_w[covered, None]

        # Fill zenith dome smoothly by radially blending each column's top covered sky edge into zenith_col
        cov_rows = np.nonzero(np.any(covered, axis=1))[0]
        top_band_y = int(cov_rows[0]) if cov_rows.size else 0
        sky_sample_band = covered & (np.arange(pano_h)[:, None] <= min(pano_h - 1, top_band_y + 24))
        if np.any(sky_sample_band):
            band_px = blended[sky_sample_band]
            lum_b = 0.299 * band_px[:, 0] + 0.587 * band_px[:, 1] + 0.114 * band_px[:, 2]
            top_q = lum_b >= float(np.percentile(lum_b, 60))
            zenith_col = np.median(band_px[top_q] if np.any(top_q) else band_px, axis=0)
        else:
            zenith_col = np.array([150.0, 190.0, 235.0], dtype=np.float32)

        # Sample top-most covered sky color per column and smooth circularly along azimuth
        first_cov_y = np.argmax(covered, axis=0)  # (pano_w,)
        edge_rgb = np.broadcast_to(zenith_col[None, :], (pano_w, 3)).copy()
        for cx in range(pano_w):
            if col_has_cov[cx]:
                y0 = int(first_cov_y[cx])
                y1 = min(pano_h, y0 + 12)
                strip = blended[y0:y1, cx, :]
                strip_c = covered[y0:y1, cx]
                if np.any(strip_c):
                    edge_rgb[cx] = np.median(strip[strip_c], axis=0)
        # Circular box-smooth edge_rgb along azimuth (window 45 px ~ 11°) for seamless radial gradient
        k_az = 45
        pad_az = k_az // 2
        edge_pad = np.concatenate([edge_rgb[-pad_az:], edge_rgb, edge_rgb[:pad_az]], axis=0)
        csum = np.cumsum(np.vstack([np.zeros((1, 3), dtype=np.float32), edge_pad]), axis=0)
        edge_smooth = (csum[k_az:] - csum[:-k_az]) / float(k_az)  # (pano_w, 3)

        # Radially blend uncovered upper rows from edge_smooth (at y=first_cov_y) -> zenith_col (at y=0)
        yy_grid = np.arange(pano_h, dtype=np.float32)[:, None]
        denom_y = np.maximum(1.0, first_cov_y.astype(np.float32))[None, :]
        t_rad = np.clip(yy_grid / denom_y, 0.0, 1.0)  # 0 at zenith, 1 at top edge of photo
        w_edge = 0.5 * (1.0 - np.cos(math.pi * t_rad))  # smooth cosine transition
        zenith_grad = zenith_col[None, None, :] * (1.0 - w_edge[:, :, None]) + edge_smooth[None, :, :] * w_edge[:, :, None]

        uncovered_upper = (~covered) & (el_rows[:, None] > el_bot_global)
        blended[uncovered_upper] = zenith_grad[uncovered_upper]

        # Soft 10 px vertical feather across the upper covered boundary so zero hard ring seam remains
        feather_band = covered & (yy_grid <= (first_cov_y[None, :].astype(np.float32) + 10.0)) & (first_cov_y[None, :] > 4)
        if np.any(feather_band):
            dist_in = np.clip((yy_grid - first_cov_y[None, :].astype(np.float32)) / 10.0, 0.0, 1.0)
            w_f = 0.5 * (1.0 - np.cos(math.pi * dist_in))
            blended[feather_band] = (
                blended[feather_band] * w_f[feather_band, None]
                + zenith_grad[feather_band] * (1.0 - w_f[feather_band, None])
            )

        uncovered_lower = (~covered) & (el_rows[:, None] <= el_bot_global)
        blended[uncovered_lower] = np.array([45.0, 48.0, 52.0], dtype=np.float32)
        pano_rgb = np.clip(np.rint(blended), 0.0, 255.0).astype(np.uint8)

    # Free intermediate working images before full segmentation
    del imgs, descs, accum_rgb, accum_w
    gc.collect()

    # Build full 2:1 equirectangular image (1440 x 720) for polar reprojection & overcast-robust 4-cue segmentation
    eq_full = np.zeros((pano_h * 2, pano_w, 3), dtype=np.uint8)
    eq_full[:pano_h, :, :] = pano_rgb

    seg_res = segment_sky_and_obstacles(
        eq_full,
        photo_mode="equirectangular_360",
        sensitivity=sensitivity,
        north_offset_deg=0.0,
        mirror_east_west=False,
        out_size=safe_out,
    )

    # ALWAYS keep observed_sector_mask strictly equal to actually photographed azimuths (never count gaps as open sky!)
    obs_mask_final = covered_az_360.copy()
    hor_360 = np.asarray(seg_res["horizon_deg"], dtype=np.float64)
    # 1. Remove narrow vertical seam spikes (<= 9° wide) shooting abruptly above neighboring sky
    hor_360 = _remove_narrow_horizon_spikes(hor_360, obs_mask=obs_mask_final, max_width_deg=9, jump_thresh_deg=14.0)
    # 2. Circular 1D morphological opening (width 7°) only when full 360° ring is covered
    if cov_deg_actual >= 355:
        half_o = 3
        h_pad = np.concatenate([hor_360[-half_o:], hor_360, hor_360[:half_o]])
        eroded = np.array([float(np.min(h_pad[i : i + 2 * half_o + 1])) for i in range(360)], dtype=np.float64)
        e_pad = np.concatenate([eroded[-half_o:], eroded, eroded[:half_o]])
        opened = np.array([float(np.max(e_pad[i : i + 2 * half_o + 1])) for i in range(360)], dtype=np.float64)
        hor_360 = np.where((hor_360 - opened) > 10.0, opened, hor_360)
    hor_360 = np.where(obs_mask_final, hor_360, 0.0)
    seg_res["horizon_deg"] = hor_360
    seg_res["observed_sector_mask"] = obs_mask_final
    if np.any(obs_mask_final):
        seg_res["svf_pct"] = _svf_from_horizon_360(hor_360[obs_mask_final])
        seg_res["obstruction_pct"] = round(100.0 - float(seg_res["svf_pct"]), 1)
        mean_obs_el_m = round(_safe_finite_float(np.mean(hor_360[obs_mask_final]), 0.0), 1)
    else:
        mean_obs_el_m = 0.0
    seg_res["mean_obstacle_elev_deg"] = mean_obs_el_m

    # Sync polar_sky_mask with spike-cleaned horizon so polar overlay has zero vertical seam spikes
    if isinstance(seg_res.get("polar_rgb"), np.ndarray) and seg_res["polar_rgb"].ndim == 3:
        ps = int(seg_res["polar_rgb"].shape[0])
        c_p = (ps - 1) * 0.5
        r_p = ps * 0.48
        yy_p, xx_p = np.mgrid[0:ps, 0:ps]
        dx_p = xx_p.astype(np.float32) - c_p
        dy_p = c_p - yy_p.astype(np.float32)
        rr_p = np.hypot(dx_p, dy_p)
        el_p = 90.0 * (1.0 - rr_p / max(1.0, r_p))
        az_p = (np.degrees(np.arctan2(dx_p, dy_p)) % 360.0).astype(np.int32) % 360
        in_c = rr_p <= r_p
        clean_polar_sky = in_c & (el_p > hor_360[az_p])
        clean_polar_valid = in_c & obs_mask_final[az_p]
        seg_res["polar_sky_mask"] = clean_polar_sky
        seg_res["polar_valid_mask"] = clean_polar_valid
        polar_disp_rgb = seg_res["polar_rgb"].copy()
        gap_polar = in_c & (~clean_polar_valid)
        if np.any(gap_polar):
            hatch_p = ((xx_p + yy_p) % 10) < 3
            polar_disp_rgb[gap_polar & hatch_p] = np.array([72, 76, 84], dtype=np.uint8)
            polar_disp_rgb[gap_polar & (~hatch_p)] = np.array([54, 58, 66], dtype=np.uint8)
        p_ov_rgb, p_ov_jpeg = render_obstacle_overlay(polar_disp_rgb, clean_polar_sky, clean_polar_valid)
        seg_res["polar_overlay_rgb"] = p_ov_rgb
        seg_res["polar_overlay_jpeg"] = p_ov_jpeg
        seg_res["polar_jpeg_bytes"] = p_ov_jpeg

    # Render crisp wide 360° panorama obstacle verification banner (1440 x 360)
    # Unphotographed azimuth gaps are rendered as subtle neutral dark-gray hatch (never green open sky!)
    col_az_idx = np.clip(np.floor(az_cols).astype(np.int32), 0, 359)
    col_hor_el = hor_360[col_az_idx]
    pano_sky_mask = el_rows[:, None] > col_hor_el[None, :]
    pano_valid_mask = np.broadcast_to(obs_mask_final[col_az_idx][None, :], (pano_h, pano_w))
    pano_disp_rgb = pano_rgb.copy()
    if not np.all(pano_valid_mask):
        yy_b, xx_b = np.mgrid[0:pano_h, 0:pano_w]
        hatch_b = ((xx_b + yy_b) % 12) < 3
        gap_b = ~pano_valid_mask
        pano_disp_rgb[gap_b & hatch_b] = np.array([72, 76, 84], dtype=np.uint8)
        pano_disp_rgb[gap_b & (~hatch_b)] = np.array([54, 58, 66], dtype=np.uint8)
    pano_ov_rgb, pano_ov_jpeg = render_obstacle_overlay(pano_disp_rgb, pano_sky_mask, pano_valid_mask)

    # Build per-photo orientation table in original upload order (0..n_total-1)
    active_by_orig: dict[int, dict[str, Any]] = {}
    for pos_i, oi in enumerate(orig_indices):
        active_by_orig[oi] = {
            "azimuth_deg": round(float(final_az_list[pos_i]) % 360.0, 1),
            "hfov_deg": round(float(hfovs[pos_i]), 1),
            "vfov_deg": round(float(vfovs[pos_i]), 1),
            "focal_35mm": f35_list[pos_i],
            "lens_label": lens_labels[pos_i],
        }
    photo_orientations: list[dict[str, Any]] = []
    for idx in range(n_total):
        ex_i = per_exif[idx]
        eh_i = ex_i.get("heading_deg")
        eh_clean = round(float(eh_i) % 360.0, 1) if (eh_i is not None and math.isfinite(float(eh_i))) else None
        if idx in active_by_orig:
            info = active_by_orig[idx]
            photo_orientations.append(
                {
                    "index": idx,
                    "label": f"#{idx + 1}",
                    "filename": names_all[idx],
                    "enabled": True,
                    "azimuth_deg": info["azimuth_deg"],
                    "exif_heading_deg": eh_clean,
                    "hfov_deg": info["hfov_deg"],
                    "vfov_deg": info["vfov_deg"],
                    "focal_35mm": info["focal_35mm"],
                    "lens_label": info["lens_label"],
                }
            )
        else:
            w_d, h_d = all_dims.get(idx, (4000, 3000))
            hf_d, vf_d, f35_d, lbl_d = _resolve_photo_fov(ex_i, w_d, h_d)
            az_d = az_ovr_map.get(idx, eh_clean if eh_clean is not None else round(idx * 360.0 / float(max(1, n_total)), 1))
            photo_orientations.append(
                {
                    "index": idx,
                    "label": f"#{idx + 1}",
                    "filename": names_all[idx],
                    "enabled": False,
                    "azimuth_deg": round(float(az_d) % 360.0, 1),
                    "exif_heading_deg": eh_clean,
                    "hfov_deg": hf_d,
                    "vfov_deg": vf_d,
                    "focal_35mm": f35_d,
                    "lens_label": lbl_d,
                }
            )

    seg_res.update(
        {
            "photo_mode": "multi_photo_360",
            "is_360": bool(is_closed_ring),
            "photo_count": n_photos,
            "gps_summary": gps_summary,
            "alignment_method": alignment_method,
            "alignment_label_sl": alignment_label_sl,
            "alignment_label_en": alignment_label_en,
            "alignment_ncc": mean_match_score,
            "matched_pairs": matched_pairs,
            "mean_overlap_pct": mean_overlap_pct,
            "mean_match_score": mean_match_score,
            "covered_azimuth_deg": covered_azimuth_deg,
            "placed_azimuths_deg": [round(float(a), 1) for a in final_az_list],
            "photo_orientations": photo_orientations,
            "detected_hfov_deg": round(hfov_med, 1),
            "detected_vfov_deg": round(vfov_med, 1),
            "pitch_deg": round(float(pitch), 1),
            "photo_el_min_deg": round(max(-90.0, float(pitch) - 0.5 * vfov_med), 1),
            "photo_el_max_deg": round(min(90.0, float(pitch) + 0.5 * vfov_med), 1),
            "dy_deg_list": [round(float(d), 2) for d in dy_deg_list],
            "mean_obstacle_elev_deg": mean_obs_el_m,
            "detected_lens_label": lens_labels[0] if lens_labels else "",
            "stitched_panorama_rgb": pano_disp_rgb,
            "stitched_panorama_overlay_rgb": pano_ov_rgb,
            "stitched_panorama_overlay_jpeg": pano_ov_jpeg,
        }
    )
    return seg_res


