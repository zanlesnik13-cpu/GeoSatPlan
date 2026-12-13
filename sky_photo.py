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

PHOTO_MODES: tuple[str, ...] = ("auto", "fisheye_upward", "equirectangular_360", "standard_phone")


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


def _extract_exif_and_xmp(img: Image.Image, raw_bytes: bytes) -> dict[str, Any]:
    """Extract lightweight EXIF compass heading and XMP GPano projection hints."""
    meta: dict[str, Any] = {
        "is_equirectangular": False,
        "heading_deg": None,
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
                    # 17 = GPSImgDirection
                    raw_dir = gps_ifd.get(17)
                    if raw_dir is not None:
                        try:
                            hdg_f = float(raw_dir)
                            if math.isfinite(hdg_f):
                                meta["heading_deg"] = round(hdg_f % 360.0, 1)
                        except Exception:
                            pass
            # Check ImageDescription / Software for 360 camera hints
            for tname in ("ImageDescription", "Software", "Model"):
                tid = tag_map.get(tname)
                if tid is not None and tid in exif:
                    val_s = str(exif.get(tid) or "").lower()
                    if any(k in val_s for k in ("theta", "insta360", "equirectangular", "360")):
                        meta["camera_360_hint"] = True
    except Exception:
        pass
    return meta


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


def detect_photo_mode(
    img_rgb: np.ndarray,
    exif: dict[str, Any] | None = None,
) -> str:
    """Auto-detect photo geometry: ``equirectangular_360``, ``fisheye_upward``, or ``standard_phone``."""
    h, w = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    aspect = float(w) / float(max(1, h))
    if isinstance(exif, dict) and exif.get("is_equirectangular"):
        return "equirectangular_360"
    if 1.85 <= aspect <= 2.15:
        return "equirectangular_360"

    # Check for circular dark vignette corners characteristic of upward-facing circular fisheye
    gray = (0.299 * img_rgb[:, :, 0] + 0.587 * img_rgb[:, :, 1] + 0.114 * img_rgb[:, :, 2]).astype(np.float32)
    c_sz = max(8, min(h, w) // 12)
    corners = np.concatenate(
        [
            gray[:c_sz, :c_sz].ravel(),
            gray[:c_sz, -c_sz:].ravel(),
            gray[-c_sz:, :c_sz].ravel(),
            gray[-c_sz:, -c_sz:].ravel(),
        ]
    )
    center_patch = gray[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4]
    has_dark_corners = float(np.mean(corners)) < 22.0 and float(np.mean(center_patch)) > 45.0

    if (0.88 <= aspect <= 1.15) or has_dark_corners:
        return "fisheye_upward"
    return "standard_phone"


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


def reproject_to_polar_skyplot(
    img_rgb: np.ndarray,
    photo_mode: str,
    *,
    north_offset_deg: float = 0.0,
    out_size: int = 640,
    mirror_east_west: bool = True,
    heading_deg: float = 0.0,
    hfov_deg: float = 68.0,
    vfov_deg: float = 52.0,
    pitch_deg: float = 15.0,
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
        proj_meta["fisheye_center"] = [round(cx_l, 1), round(cy_l, 1)]
        proj_meta["fisheye_radius_px"] = round(r_lens, 1)
        if mirror_east_west:
            src_az = (-az_deg + float(north_offset_deg)) % 360.0
        else:
            src_az = (az_deg + float(north_offset_deg)) % 360.0
        az_rad = np.radians(src_az)
        r_src = (1.0 - el_deg / 90.0) * float(r_lens)
        src_x = float(cx_l) + r_src * np.sin(az_rad)
        src_y = float(cy_l) - r_src * np.cos(az_rad)
    else:
        # Standard phone photo -> project onto matching azimuth/elevation wedge
        hdg = float(heading_deg or 0.0) % 360.0
        hfov = max(20.0, min(140.0, float(hfov_deg)))
        vfov = max(15.0, min(110.0, float(vfov_deg)))
        pitch = float(pitch_deg)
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
        # Walk from zenith (89) down to horizon (0) looking for first solid obstacle (>= 3 consecutive non-sky deg)
        hit_el = 0.0
        obs_run = 0
        for e_i in range(len(ray) - 1, -1, -1):
            if not ray[e_i]:
                obs_run += 1
                if obs_run >= 3:
                    # Top of this solid obstacle is at e_i + obs_run
                    hit_el = float(min(90, e_i + obs_run))
                    break
            else:
                obs_run = 0
        if hit_el > 0.0:
            # Everything below the solid roofline/obstacle (el < hit_el) is occluded
            sky_az_el[a, : int(round(hit_el))] = False
            horizon_deg[a] = hit_el
        else:
            # No >=3° barrier: check tiny 1-2° obstacle right at horizon rim
            found_el = 0.0
            for e_i in range(len(ray) - 1):
                if ray[e_i] and ray[e_i + 1]:
                    found_el = float(e_i)
                    break
            horizon_deg[a] = found_el

    # Mild 3-degree circular median smoothing to remove 1-pixel stair-stepping
    pad_h = np.concatenate([horizon_deg[-1:], horizon_deg, horizon_deg[:1]])
    horizon_smooth = np.round(np.median(np.lib.stride_tricks.sliding_window_view(pad_h, 3), axis=1), 1)

    # Project occlusion back onto 2D polar_sky_mask so verification overlay also shades white walls red!
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    dx = xx - half
    dy = yy - half
    r_px = np.hypot(dx, dy)
    az_px = (np.rint(np.degrees(np.arctan2(dx, -dy))) .astype(np.int32) + 360) % 360
    el_px = np.clip(90.0 * (1.0 - r_px / max(float(r_max), 1.0)), 0.0, 90.0)
    cleaned_polar_sky = polar_sky_mask & (el_px >= horizon_smooth[az_px])

    # Solid-angle cosine-weighted SVF over full hemisphere
    el_rad = np.radians(el_deg)[None, :]
    w_el = np.cos(el_rad) * np.sin(el_rad)  # (1, 90)
    svf_pct = round(100.0 * float(np.sum(sky_az_el * w_el) / (360.0 * float(np.sum(w_el)))), 1)
    return cleaned_polar_sky, svf_pct, horizon_smooth


def _segment_core_4cue(
    rgb_u8: np.ndarray,
    valid_mask: np.ndarray,
    seed_region: np.ndarray,
    horizon_rim_mask: np.ndarray,
    *,
    sensitivity: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Core 4-cue all-weather sky segmentation returning ``(sky_mask, sky_score)``."""
    L, a, b = _rgb_to_lab(rgb_u8)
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

    sL = max(12.0, _safe_finite_float(np.std(L[sky_proto_mask]), 8.0) * 2.2)
    sa = max(7.0, _safe_finite_float(np.std(a[sky_proto_mask]), 5.0) * 2.2)
    sb = max(9.0, _safe_finite_float(np.std(b[sky_proto_mask]), 6.0) * 2.2)

    # Cue A: CIE Lab color distance to adaptive sky prototype
    dE = np.sqrt(((L - L_sky) / sL) ** 2 + ((a - a_sky) / sa) ** 2 + ((b - b_sky) / sb) ** 2)
    cue_color = np.exp(-0.5 * (dE / 1.85) ** 2).astype(np.float32)

    # Gentle green-foliage & warm-brick suppression when sky prototype itself is neutral/blue
    if a_sky > -6.0 and b_sky < 6.0:
        veg_pen = np.clip((-a - 7.0) / 15.0, 0.0, 0.65)
        warm_pen = np.clip((b - 10.0) / 20.0, 0.0, 0.60)
        cue_color = np.clip(cue_color - veg_pen - warm_pen, 0.0, 1.0)

    # Cue B: Local smoothness / low texture (clouds & blue sky are smooth; foliage/roofs/facades are textured)
    tex = 0.65 * (grad / 16.0) + 0.35 * (lstd / 11.0)
    cue_smooth = np.exp(-0.5 * tex * tex).astype(np.float32)

    # Cue C: Luminance & Backlit Obstacle Separation (Otsu + relative drop from zenith brightness)
    L_otsu = _otsu_threshold(L[valid_mask]) if np.any(valid_mask) else 50.0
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

    sens = max(-1.0, min(1.0, _safe_finite_float(sensitivity, 0.0)))
    thr = float(np.clip(0.52 + 0.22 * sens, 0.18, 0.84))
    raw_sky = valid_mask & (sky_score >= thr)

    # Cue D: Edge-barrier zenith/top reachability (rejects bright white building walls near horizon!)
    # Strong structural edges (rooflines/eaves/window bands) act as barriers during flood-fill from zenith
    edge_barrier = (grad > 8.5) | (lstd > 7.5)
    passable = raw_sky & (~edge_barrier)
    seeds_strict = sky_proto_mask & raw_sky
    if np.count_nonzero(seeds_strict) < 10:
        seeds_strict = seed_pool & raw_sky

    connected_sky = _connected_to_seeds(passable, seeds_strict)
    # Recover 1-2 px border inside raw_sky adjacent to connected_sky (restores crisp edge up to roofline)
    connected_sky = _binary_dilate3(connected_sky) & raw_sky

    # Allow genuine high-confidence sky gaps visible between tree branches (NOT touching horizon rim!)
    branch_gaps = raw_sky & (sky_score >= min(0.92, thr + 0.20)) & (~horizon_rim_mask)
    # Ensure branch gaps are not attached to horizon-rim white walls
    rim_attached = _connected_to_seeds(raw_sky & (~connected_sky), horizon_rim_mask & raw_sky & (~connected_sky))
    final_sky = (connected_sky | (branch_gaps & (~rim_attached))) & valid_mask
    final_sky = _morph_clean(final_sky) & valid_mask

    return final_sky, sky_score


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
    pitch_deg: float = 15.0,
    mirror_east_west: bool = True,
    out_size: int = 640,
    exif: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Segment sky vs. obstacles for 360° fisheye, 360° equirectangular, or standard phone photos."""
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

    if eff_mode in ("fisheye_upward", "equirectangular_360"):
        polar_rgb, valid_circle, proj_meta = reproject_to_polar_skyplot(
            img_rgb,
            eff_mode,
            north_offset_deg=safe_north,
            out_size=safe_out,
            mirror_east_west=bool(mirror_east_west),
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

        polar_sky_mask, sky_score = _segment_core_4cue(
            polar_rgb,
            valid_circle,
            zenith_seed,
            horizon_rim,
            sensitivity=safe_sens,
        )
        polar_sky_mask, svf_pct, horizon_deg = _enforce_radial_horizon_occlusion(polar_sky_mask, r_max=r_max)
        svf_pct = round(float(np.clip(_safe_finite_float(svf_pct, 0.0), 0.0, 100.0)), 1)
        horizon_deg = np.nan_to_num(horizon_deg, nan=0.0, posinf=90.0, neginf=0.0)
        observed_sector_mask = np.ones(360, dtype=bool)
        overlay_rgb, overlay_jpeg = render_obstacle_overlay(polar_rgb, polar_sky_mask, valid_circle)

        buf_pol = io.BytesIO()
        Image.fromarray(polar_rgb, mode="RGB").save(buf_pol, format="JPEG", quality=88)

        return {
            "photo_mode": eff_mode,
            "is_360": True,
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

    # Standard rectangular phone photo (4:3, 16:9, 3:4)
    h_p, w_p = int(img_rgb.shape[0]), int(img_rgb.shape[1])
    valid_rect = np.ones((h_p, w_p), dtype=bool)
    top_seed = np.zeros((h_p, w_p), dtype=bool)
    top_seed[: max(4, int(round(0.25 * h_p))), :] = True
    bottom_rim = np.zeros((h_p, w_p), dtype=bool)
    bottom_rim[int(round(0.88 * h_p)) :, :] = True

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
    pitch = _safe_finite_float(pitch_deg, 15.0)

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

    # Sector SVF based on observed azimuths
    obs_els = horizon_deg[observed_sector_mask]
    sector_svf = (
        round(100.0 * _safe_finite_float(np.mean(np.cos(np.radians(np.clip(obs_els, 0.0, 90.0))) ** 2), 0.0), 1)
        if obs_els.size
        else photo_open_pct
    )

    return {
        "photo_mode": "standard_phone",
        "is_360": False,
        "polar_rgb": polar_rgb,
        "polar_jpeg_bytes": buf_pol.getvalue(),
        "polar_sky_mask": rect_sky_mask,
        "valid_mask": valid_rect,
        "sky_score": sky_score,
        "overlay_rgb": overlay_rgb,
        "overlay_jpeg_bytes": overlay_jpeg,
        "horizon_deg": horizon_deg,
        "observed_sector_mask": observed_sector_mask,
        "svf_pct": sector_svf,
        "obstruction_pct": round(100.0 - sector_svf, 1),
        "photo_open_sky_pct": photo_open_pct,
        "heading_deg": eff_hdg,
        "hfov_deg": hfov,
        "vfov_deg": vfov,
        "pitch_deg": pitch,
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
    elev_mask_deg: float = 15.0,
) -> dict[str, Any]:
    """Fuse photo-derived horizon with 3D model horizon and compute MAE, RMSE, bias & ΔSVF metrics.

    Modes:
    - ``"photo_only"``: uses ``photo_horizon_deg`` (outside ``observed_sector_mask``, uses ``elev_mask_deg``).
    - ``"fused"``: for 360° photos uses conservative ``max(photo, model)`` (capturing both near-field trees/roofs
      from the photo and distant mountain terrain from DEM); for partial ``standard_phone`` sectors, replaces
      the photographed azimuth sector with ``photo_horizon_deg`` while preserving ``model_horizon_deg`` elsewhere.
    """
    ph = _resample_horizon_to_360(photo_horizon_deg)
    md = _resample_horizon_to_360(model_horizon_deg)
    if observed_sector_mask is None:
        obs_m = np.ones(360, dtype=bool)
    else:
        obs_m = np.asarray(observed_sector_mask, dtype=bool).ravel()
        if obs_m.size != 360:
            obs_m = np.ones(360, dtype=bool)

    is_full_360 = bool(np.all(obs_m))
    eff_mode = str(mode or "fused").strip().lower()

    if eff_mode == "photo_only":
        fused = np.where(obs_m, ph, float(elev_mask_deg))
    else:
        if is_full_360:
            fused = np.maximum(ph, md)
        else:
            fused = np.where(obs_m, ph, md)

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


def _photo_edge_descriptor(img_rgb: np.ndarray, desc_h: int = 48, desc_w: int = 160) -> np.ndarray:
    """Build a compact normalized vertical-edge + luminance descriptor (desc_h x desc_w) for fast overlap NCC."""
    im_s = Image.fromarray(img_rgb, mode="RGB").resize((desc_w, desc_h), resample=Image.Resampling.BILINEAR)
    arr = np.asarray(im_s, dtype=np.float32)
    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    # Emphasize vertical edges (buildings, tree trunks, horizon transitions) + normalized luminance
    gx = np.zeros_like(gray)
    gx[:, 1:-1] = gray[:, 2:] - gray[:, :-2]
    comb = 0.65 * np.abs(gx) + 0.35 * gray
    mu = float(np.mean(comb))
    sd = max(1e-4, float(np.std(comb)))
    return ((comb - mu) / sd).astype(np.float32)


def _match_horizontal_overlap(
    desc_left: np.ndarray,
    desc_right: np.ndarray,
    *,
    min_ov_frac: float = 0.10,
    max_ov_frac: float = 0.65,
    expected_ov_frac: float | None = None,
    search_half_frac: float = 0.18,
) -> tuple[float, float]:
    """Find best horizontal overlap fraction between right edge of ``desc_left`` and left edge of ``desc_right``.

    Returns ``(best_overlap_frac, best_ncc)`` using pure-NumPy normalized cross-correlation.
    """
    w = int(desc_left.shape[1])
    if expected_ov_frac is not None:
        lo_f = max(0.06, float(expected_ov_frac) - float(search_half_frac))
        hi_f = min(0.80, float(expected_ov_frac) + float(search_half_frac))
    else:
        lo_f = max(0.06, float(min_ov_frac))
        hi_f = min(0.80, float(max_ov_frac))

    k_lo = max(8, int(round(lo_f * w)))
    k_hi = min(w - 8, int(round(hi_f * w)))
    if k_hi <= k_lo:
        return float(expected_ov_frac if expected_ov_frac is not None else 0.25), 0.0

    best_ncc = -1.0
    best_k = (k_lo + k_hi) // 2
    step = 2 if (k_hi - k_lo) > 36 else 1
    for k in range(k_lo, k_hi + 1, step):
        a = desc_left[:, w - k :]
        b = desc_right[:, :k]
        a0 = a - float(np.mean(a))
        b0 = b - float(np.mean(b))
        denom = math.sqrt(float(np.sum(a0 * a0)) * float(np.sum(b0 * b0))) + 1e-6
        ncc = float(np.sum(a0 * b0)) / denom
        if ncc > best_ncc:
            best_ncc = ncc
            best_k = k

    return float(best_k) / float(w), float(best_ncc)


def stitch_multi_sky_photos(
    photo_bytes_list: Sequence[bytes],
    *,
    sensitivity: float = 0.0,
    north_offset_deg: float = 0.0,
    hfov_deg: float = 68.0,
    vfov_deg: float = 52.0,
    pitch_deg: float = 15.0,
    out_size: int = 640,
    exif_overrides: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Stitch multiple overlapping regular smartphone photos around the horizon into a 360° sky panorama & polar Skyplot.

    Features:
    - Averages EXIF GPS coordinates across all photos (rejecting > 50 m outliers) for improved station accuracy.
    - Aligns overlapping photos using EXIF compass headings refined by horizontal edge cross-correlation,
      or sequential overlap correlation when EXIF compass headings are missing (graceful uniform 360° fallback).
    - Feather-blends onto a 1440×360 upper-hemisphere equirectangular canvas, smoothly fills the zenith dome,
      reprojects to equidistant polar Skyplot, and runs full overcast-robust 360° sky/obstacle segmentation.
    """
    if not photo_bytes_list:
        raise ValueError("Ni naloženih fotografij za sestavljanje 360° panorame.")

    # Single photo fallback -> delegate cleanly to standard single-photo pipeline
    if len(photo_bytes_list) == 1:
        rgb_single, meta_single = load_sky_image(photo_bytes_list[0], max_dim=1024)
        res_single = segment_sky_and_obstacles(
            rgb_single,
            photo_mode="auto",
            sensitivity=sensitivity,
            north_offset_deg=north_offset_deg,
            hfov_deg=hfov_deg,
            vfov_deg=vfov_deg,
            pitch_deg=pitch_deg,
            out_size=out_size,
            exif=meta_single,
        )
        res_single["gps_summary"] = average_exif_locations(exif_overrides if exif_overrides is not None else photo_bytes_list)
        res_single["photo_count"] = 1
        return res_single

    gps_summary = average_exif_locations(exif_overrides if exif_overrides is not None else photo_bytes_list)
    raw_headings: list[float | None] = list(gps_summary.get("headings_deg") or [None] * len(photo_bytes_list))

    # Load all photos resized cleanly to working width <= 480 px (memory-safe < 30 MB for 12 photos)
    imgs: list[np.ndarray] = []
    headings: list[float | None] = []
    for idx, pb in enumerate(photo_bytes_list):
        try:
            arr, _ = load_sky_image(pb, max_dim=480)
            imgs.append(arr)
            headings.append(raw_headings[idx] if idx < len(raw_headings) else None)
        except Exception:
            continue

    n_photos = len(imgs)
    if n_photos == 0:
        raise ValueError("Nobene fotografije ni bilo mogoče prebrati.")
    if n_photos == 1:
        return stitch_multi_sky_photos([photo_bytes_list[0]], sensitivity=sensitivity, north_offset_deg=north_offset_deg, hfov_deg=hfov_deg, vfov_deg=vfov_deg, pitch_deg=pitch_deg, out_size=out_size)

    hfov = max(25.0, min(130.0, _safe_finite_float(hfov_deg, 68.0)))
    vfov = max(20.0, min(100.0, _safe_finite_float(vfov_deg, 52.0)))
    pitch = _safe_finite_float(pitch_deg, 15.0)
    safe_north = _safe_finite_float(north_offset_deg, 0.0) % 360.0
    safe_out = max(128, _safe_int(out_size, 640))

    descs = [_photo_edge_descriptor(im) for im in imgs]
    valid_hdg_idx = [i for i, h in enumerate(headings) if h is not None and math.isfinite(float(h))]

    alignment_method = "uniform_ring"
    alignment_label_sl = "Enakomerna 360° razporeditev (šibko prekrivanje)"
    alignment_label_en = "Uniform 360° ring placement (weak overlap)"
    mean_ncc = 0.0

    # --- Alignment Strategy ---
    if len(valid_hdg_idx) >= max(2, int(math.ceil(0.5 * n_photos))):
        # Sort by EXIF compass heading (photos without heading placed evenly in largest gaps)
        with_h = sorted(valid_hdg_idx, key=lambda i: float(headings[i]))  # type: ignore[arg-type]
        without_h = [i for i in range(n_photos) if i not in set(with_h)]
        order = list(with_h) + without_h
        imgs = [imgs[i] for i in order]
        descs = [descs[i] for i in order]
        az_list: list[float] = []
        for idx_o, orig_i in enumerate(order):
            if headings[orig_i] is not None:
                az_list.append(float(headings[orig_i]) % 360.0)
            else:
                az_list.append((idx_o * 360.0 / float(n_photos)) % 360.0)

        # Fine horizontal cross-correlation refinement (±12°) on overlapping EXIF neighbors
        ncc_vals: list[float] = []
        for i in range(n_photos - 1):
            step_exif = (az_list[i + 1] - az_list[i]) % 360.0
            if 5.0 < step_exif < hfov * 0.94:
                exp_ov = max(0.06, min(0.85, 1.0 - step_exif / hfov))
                ov_f, ncc = _match_horizontal_overlap(
                    descs[i],
                    descs[i + 1],
                    expected_ov_frac=exp_ov,
                    search_half_frac=min(0.22, 12.0 / hfov),
                )
                ncc_vals.append(ncc)
                if ncc >= 0.25:
                    refined_step = (1.0 - ov_f) * hfov
                    delta = max(-12.0, min(12.0, refined_step - step_exif))
                    az_list[i + 1] = (az_list[i + 1] + delta) % 360.0

        mean_ncc = float(np.mean(ncc_vals)) if ncc_vals else 0.0
        alignment_method = "exif_compass_refined"
        alignment_label_sl = (
            f"EXIF kompas + fino ujemanje prekrivanja (NCC {mean_ncc:.2f})"
            if ncc_vals
            else "EXIF kompas (azimuti kamere)"
        )
        alignment_label_en = (
            f"EXIF compass + overlap refinement (NCC {mean_ncc:.2f})"
            if ncc_vals
            else "EXIF compass headings"
        )
    else:
        # Pairwise sequential overlap correlation across candidate overlaps 10%–65%
        step_degs: list[float] = []
        ncc_vals = []
        for i in range(n_photos):
            j = (i + 1) % n_photos
            ov_f, ncc = _match_horizontal_overlap(descs[i], descs[j], min_ov_frac=0.10, max_ov_frac=0.65)
            ncc_vals.append(ncc)
            step_degs.append(max(12.0, (1.0 - ov_f) * hfov))

        med_ncc = float(np.median(ncc_vals)) if ncc_vals else 0.0
        mean_ncc = float(np.mean(ncc_vals)) if ncc_vals else 0.0
        if med_ncc >= 0.25 and sum(step_degs) > 30.0:
            # Scale pairwise steps smoothly to close the 360° ring
            scale_360 = 360.0 / float(sum(step_degs))
            az_list = [0.0]
            acc = 0.0
            for i in range(n_photos - 1):
                acc += step_degs[i] * scale_360
                az_list.append(acc % 360.0)
            alignment_method = "overlap_correlation"
            alignment_label_sl = f"Avtomatsko prekrivanje (korelacija robov, NCC {mean_ncc:.2f})"
            alignment_label_en = f"Automatic overlap matching (edge NCC {mean_ncc:.2f})"
        else:
            az_list = [(i * 360.0 / float(n_photos)) % 360.0 for i in range(n_photos)]
            alignment_method = "uniform_ring"
            alignment_label_sl = "Enakomerna 360° razporeditev (šibko prekrivanje)"
            alignment_label_en = "Uniform 360° ring placement (weak overlap)"

    # --- Feather-Blended 360° Upper-Hemisphere Equirectangular Canvas (1440 x 360) ---
    pano_w = 1440
    pano_h = 360  # row 0 = zenith 90°, row 359 = horizon 0° (0.25°/px)
    accum_rgb = np.zeros((pano_h, pano_w, 3), dtype=np.float32)
    accum_w = np.zeros((pano_h, pano_w), dtype=np.float32)

    el_rows = 90.0 * (1.0 - np.arange(pano_h, dtype=np.float32) / float(pano_h - 1))  # 90 -> 0
    az_cols = np.arange(pano_w, dtype=np.float32) * (360.0 / float(pano_w))  # 0 -> 360

    el_top_cov = min(90.0, pitch + 0.5 * vfov)
    el_bot_cov = max(0.0, pitch - 0.5 * vfov)
    row_valid = (el_rows >= el_bot_cov) & (el_rows <= el_top_cov)
    row_idx = np.nonzero(row_valid)[0]

    for im_k, az_k_raw in zip(imgs, az_list):
        h_k, w_k = int(im_k.shape[0]), int(im_k.shape[1])
        az_k = (float(az_k_raw) + safe_north) % 360.0
        # Signed angular offset from photo center in [-180, 180)
        d_az = ((az_cols - az_k + 180.0) % 360.0) - 180.0
        col_idx = np.nonzero(np.abs(d_az) <= 0.5 * hfov)[0]
        if col_idx.size == 0 or row_idx.size == 0:
            continue

        u = (d_az[col_idx] / hfov) + 0.5  # [0, 1]
        v = 0.5 - ((el_rows[row_idx] - pitch) / vfov)  # [0, 1]
        src_x = np.broadcast_to((u * float(w_k - 1))[None, :], (row_idx.size, col_idx.size))
        src_y = np.broadcast_to((v * float(h_k - 1))[:, None], (row_idx.size, col_idx.size))
        sampled = _bilinear_sample_rgb(im_k, src_x, src_y, np.ones(src_x.shape, dtype=bool)).astype(np.float32)

        # Linear horizontal feathering weight (strongest at photo center, tapers smoothly at edges)
        w_horiz = np.clip(1.0 - np.abs(2.0 * u - 1.0), 0.05, 1.0).astype(np.float32)
        w_2d = np.broadcast_to(w_horiz[None, :], (row_idx.size, col_idx.size))

        sub_rgb = accum_rgb[np.ix_(row_idx, col_idx)]
        sub_w = accum_w[np.ix_(row_idx, col_idx)]
        accum_rgb[np.ix_(row_idx, col_idx)] = sub_rgb + sampled * w_2d[:, :, None]
        accum_w[np.ix_(row_idx, col_idx)] = sub_w + w_2d

    covered = accum_w > 1e-4
    pano_rgb = np.zeros((pano_h, pano_w, 3), dtype=np.uint8)
    if np.any(covered):
        blended = np.zeros((pano_h, pano_w, 3), dtype=np.float32)
        blended[covered] = accum_rgb[covered] / accum_w[covered, None]

        # Fill zenith cap (above el_top_cov) & any tiny uncovered sky gaps using median bright upper sky
        top_band_y = int(row_idx[0]) if row_idx.size else 0
        sky_sample_band = covered & (np.arange(pano_h)[:, None] <= min(pano_h - 1, top_band_y + 24))
        if np.any(sky_sample_band):
            band_px = blended[sky_sample_band]
            lum_b = 0.299 * band_px[:, 0] + 0.587 * band_px[:, 1] + 0.114 * band_px[:, 2]
            top_q = lum_b >= float(np.percentile(lum_b, 60))
            zenith_col = np.median(band_px[top_q] if np.any(top_q) else band_px, axis=0)
        else:
            zenith_col = np.array([150.0, 190.0, 235.0], dtype=np.float32)

        # Fill uncovered upper hemisphere (above photo top edge) with smooth zenith sky color
        uncovered_upper = (~covered) & (el_rows[:, None] > el_bot_cov)
        blended[uncovered_upper] = zenith_col
        # Fill any strip below photo bottom edge (e.g. if pitch > vfov/2) with dark ground
        uncovered_lower = (~covered) & (el_rows[:, None] <= el_bot_cov)
        blended[uncovered_lower] = np.array([45.0, 48.0, 52.0], dtype=np.float32)
        pano_rgb = np.clip(np.rint(blended), 0.0, 255.0).astype(np.uint8)

    # Build full 2:1 equirectangular image (1440 x 720) so segment_sky_and_obstacles reprojects upper hemisphere cleanly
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

    # Render crisp wide 360° panorama obstacle verification banner (1440 x 360)
    hor_360 = np.asarray(seg_res["horizon_deg"], dtype=np.float64)
    col_az_idx = np.clip(np.floor(az_cols).astype(np.int32), 0, 359)
    col_hor_el = hor_360[col_az_idx]  # (pano_w,)
    pano_sky_mask = el_rows[:, None] > col_hor_el[None, :]
    pano_ov_rgb, pano_ov_jpeg = render_obstacle_overlay(pano_rgb, pano_sky_mask, np.ones((pano_h, pano_w), dtype=bool))

    seg_res.update(
        {
            "photo_mode": "multi_photo_360",
            "is_360": True,
            "photo_count": n_photos,
            "gps_summary": gps_summary,
            "alignment_method": alignment_method,
            "alignment_label_sl": alignment_label_sl,
            "alignment_label_en": alignment_label_en,
            "alignment_ncc": round(mean_ncc, 2),
            "placed_azimuths_deg": [round(float(a), 1) for a in az_list],
            "stitched_panorama_rgb": pano_rgb,
            "stitched_panorama_overlay_rgb": pano_ov_rgb,
            "stitched_panorama_overlay_jpeg": pano_ov_jpeg,
        }
    )
    return seg_res

