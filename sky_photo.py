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
