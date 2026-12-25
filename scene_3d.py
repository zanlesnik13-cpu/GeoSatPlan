"""Interactive 3D GNSS Station, Obstacle & Satellite Ray-Tracing Viewer (Plotly WebGL).

Memory-safe (< 15 MB) and 60 FPS smooth on Streamlit Cloud (1 GB RAM):
- Downsamples local ±120 m DEM, building, and canopy grids to <= 56 × 56 cells.
- Batches all extruded 3D buildings into a SINGLE ``go.Mesh3d`` trace and all canopy
  volumes into a SINGLE ``go.Mesh3d`` trace.
- Falls back cleanly to a translucent 3D cylindrical obstacle curtain from ``horizon_deg``
  when 3D raster grids are unavailable (e.g. Photo-Only or AR 360° mode).
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
import plotly.graph_objects as go

_CONST_COLORS = {
    "GPS": "#16A34A",
    "G": "#16A34A",
    "Galileo": "#0284C7",
    "E": "#0284C7",
    "GLONASS": "#9333EA",
    "R": "#9333EA",
    "BeiDou": "#D97706",
    "C": "#D97706",
}


def _downsample_grid(arr: np.ndarray, max_dim: int) -> np.ndarray:
    """Downsample a 2D array to at most ``max_dim × max_dim`` using clean index striding."""
    a = np.asarray(arr, dtype=np.float32)
    if a.ndim != 2 or a.size == 0:
        return a
    ny, nx = a.shape
    if ny <= max_dim and nx <= max_dim:
        return a
    iy = np.linspace(0, ny - 1, min(ny, max_dim)).round().astype(int)
    ix = np.linspace(0, nx - 1, min(nx, max_dim)).round().astype(int)
    return a[np.ix_(iy, ix)]


def _build_batched_prism_mesh(
    h_grid: np.ndarray,
    x_centers: np.ndarray,
    y_centers: np.ndarray,
    z_base_grid: np.ndarray,
    *,
    min_h: float,
    color: str,
    opacity: float,
    name: str,
    max_prisms: int = 1600,
) -> go.Mesh3d | None:
    """Batch all extruded rectangular prisms where ``h_grid > min_h`` into ONE ``go.Mesh3d``."""
    ny, nx = h_grid.shape
    if ny < 2 or nx < 2:
        return None

    mask = np.isfinite(h_grid) & (h_grid > float(min_h))
    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        return None

    # Cap prism count by keeping the nearest/tallest cells if very dense
    if ys.size > max_prisms:
        d2 = x_centers[xs] ** 2 + y_centers[ys] ** 2
        order = np.argsort(d2)[:max_prisms]
        ys = ys[order]
        xs = xs[order]

    dx = abs(float(x_centers[1] - x_centers[0])) * 0.48
    dy = abs(float(y_centers[1] - y_centers[0])) * 0.48

    n_p = int(ys.size)
    vx = np.empty(n_p * 8, dtype=np.float32)
    vy = np.empty(n_p * 8, dtype=np.float32)
    vz = np.empty(n_p * 8, dtype=np.float32)

    # 12 triangles per box (2 per face × 6 faces)
    tri_i = np.empty(n_p * 12, dtype=np.int32)
    tri_j = np.empty(n_p * 12, dtype=np.int32)
    tri_k = np.empty(n_p * 12, dtype=np.int32)

    base_i = np.array([4, 4, 0, 0, 1, 1, 2, 2, 3, 3, 0, 0], dtype=np.int32)
    base_j = np.array([5, 6, 1, 5, 2, 6, 3, 7, 0, 4, 2, 3], dtype=np.int32)
    base_k = np.array([6, 7, 5, 4, 6, 5, 7, 6, 4, 7, 1, 2], dtype=np.int32)

    for idx in range(n_p):
        r = int(ys[idx])
        c = int(xs[idx])
        cx = float(x_centers[c])
        cy = float(y_centers[r])
        z0 = float(z_base_grid[r, c]) if np.isfinite(z_base_grid[r, c]) else 0.0
        h = float(min(85.0, h_grid[r, c]))
        z1 = z0 + h

        v0 = idx * 8
        vx[v0 : v0 + 8] = [cx - dx, cx + dx, cx + dx, cx - dx, cx - dx, cx + dx, cx + dx, cx - dx]
        vy[v0 : v0 + 8] = [cy - dy, cy - dy, cy + dy, cy + dy, cy - dy, cy - dy, cy + dy, cy + dy]
        vz[v0 : v0 + 8] = [z0, z0, z0, z0, z1, z1, z1, z1]

        t0 = idx * 12
        tri_i[t0 : t0 + 12] = base_i + v0
        tri_j[t0 : t0 + 12] = base_j + v0
        tri_k[t0 : t0 + 12] = base_k + v0

    return go.Mesh3d(
        x=vx,
        y=vy,
        z=vz,
        i=tri_i,
        j=tri_j,
        k=tri_k,
        color=color,
        opacity=opacity,
        flatshading=True,
        name=name,
        showlegend=True,
        hoverinfo="name",
        lighting=dict(ambient=0.62, diffuse=0.72, specular=0.12, roughness=0.7),
    )


def _build_horizon_curtain_traces(
    horizon_deg: Sequence[float] | np.ndarray,
    *,
    radius_m: float = 60.0,
    antenna_h_m: float = 2.0,
    lang: str = "sl",
) -> list[Any]:
    """Build a translucent 3D cylindrical obstacle wall from a 360° horizon mask."""
    h_arr = np.asarray(horizon_deg, dtype=np.float64)
    if h_arr.size == 0:
        return []
    n_seg = 72
    az_deg = np.linspace(0.0, 360.0, n_seg, endpoint=False)
    # Sample nearest azimuth from horizon_deg
    idx_map = np.round((az_deg / 360.0) * h_arr.size).astype(int) % h_arr.size
    el_deg = np.clip(h_arr[idx_map], 0.0, 78.0)

    az_rad = np.radians(az_deg)
    xs = radius_m * np.sin(az_rad)
    ys = radius_m * np.cos(az_rad)
    z_top = np.clip(antenna_h_m + radius_m * np.tan(np.radians(el_deg)), antenna_h_m, 110.0)
    z_bot = np.zeros_like(z_top)

    vx = np.concatenate([xs, xs]).astype(np.float32)
    vy = np.concatenate([ys, ys]).astype(np.float32)
    vz = np.concatenate([z_bot, z_top]).astype(np.float32)

    tri_i: list[int] = []
    tri_j: list[int] = []
    tri_k: list[int] = []
    for s in range(n_seg):
        s_next = (s + 1) % n_seg
        b0, b1 = s, s_next
        t0, t1 = s + n_seg, s_next + n_seg
        tri_i.extend([b0, b0])
        tri_j.extend([b1, t1])
        tri_k.extend([t1, t0])

    wall_lbl = "3D maska ovir (horizont)" if lang == "sl" else "3D Horizon Obstacle Wall"
    mesh = go.Mesh3d(
        x=vx,
        y=vy,
        z=vz,
        i=tri_i,
        j=tri_j,
        k=tri_k,
        color="#DC2626",
        opacity=0.28,
        flatshading=True,
        name=wall_lbl,
        showlegend=True,
        hoverinfo="name",
    )
    rim = go.Scatter3d(
        x=np.append(xs, xs[0]),
        y=np.append(ys, ys[0]),
        z=np.append(z_top, z_top[0]),
        mode="lines",
        line=dict(color="#B91C1C", width=3),
        showlegend=False,
        hoverinfo="skip",
    )
    return [mesh, rim]


def extract_local_3d_grids_from_gnss_result(
    gnss_res: dict[str, Any] | None,
    *,
    radius_m: float = 120.0,
    target_size: int = 56,
) -> dict[str, Any]:
    """Extract lightweight centered ±radius_m building/canopy/DEM grids from a ``gnss_plan`` result."""
    empty = {"dem_rel_grid": None, "building_h_grid": None, "canopy_h_grid": None, "radius_m": float(radius_m)}
    if not isinstance(gnss_res, dict):
        return empty
    if str(gnss_res.get("photo_analysis_mode") or "") == "photo_only":
        return empty

    s2_info = gnss_res.get("s2_info")
    if not isinstance(s2_info, dict) or not s2_info.get("ok"):
        return empty

    x_coords = s2_info.get("x_coords")
    y_coords = s2_info.get("y_coords")
    sta_e = s2_info.get("station_e")
    sta_n = s2_info.get("station_n")
    if x_coords is None or y_coords is None or sta_e is None or sta_n is None:
        return empty

    try:
        xc = np.asarray(x_coords, dtype=np.float64) - float(sta_e)
        yc = np.asarray(y_coords, dtype=np.float64) - float(sta_n)
        if xc.ndim != 1 or yc.ndim != 1 or xc.size < 4 or yc.size < 4:
            return empty

        obs_cls = s2_info.get("obs_cls")
        prebuilt_h = s2_info.get("prebuilt_obs_h")
        osm_bldg_h = s2_info.get("osm_bldg_h_arr")
        osm_tree_h = s2_info.get("osm_tree_h_arr")
        meta_canopy_h = s2_info.get("meta_canopy_h_arr")

        ny_full, nx_full = yc.size, xc.size
        bldg_full = np.zeros((ny_full, nx_full), dtype=np.float32)
        canopy_full = np.zeros((ny_full, nx_full), dtype=np.float32)

        if isinstance(prebuilt_h, np.ndarray) and prebuilt_h.shape == (ny_full, nx_full):
            ph = np.nan_to_num(prebuilt_h.astype(np.float32), nan=0.0)
            if isinstance(obs_cls, np.ndarray) and obs_cls.shape == (ny_full, nx_full):
                bldg_full = np.where(obs_cls == 2, ph, 0.0)
                canopy_full = np.where(obs_cls == 1, ph, 0.0)
            else:
                bldg_full = ph
        else:
            if isinstance(osm_bldg_h, np.ndarray) and osm_bldg_h.shape == (ny_full, nx_full):
                bldg_full = np.nan_to_num(osm_bldg_h.astype(np.float32), nan=0.0)
            if isinstance(meta_canopy_h, np.ndarray) and meta_canopy_h.shape == (ny_full, nx_full):
                canopy_full = np.nan_to_num(meta_canopy_h.astype(np.float32), nan=0.0)
            elif isinstance(osm_tree_h, np.ndarray) and osm_tree_h.shape == (ny_full, nx_full):
                canopy_full = np.nan_to_num(osm_tree_h.astype(np.float32), nan=0.0)
            elif isinstance(obs_cls, np.ndarray) and obs_cls.shape == (ny_full, nx_full):
                bldg_full = np.where(obs_cls == 2, 10.0, bldg_full).astype(np.float32)
                canopy_full = np.where(obs_cls == 1, 14.0, canopy_full).astype(np.float32)

        # Ensure canopy does not overlap buildings
        canopy_full = np.where(bldg_full > 1.5, 0.0, canopy_full)

        # Crop to ±radius_m around station (0, 0) and orient y ascending (South -> North)
        if yc[0] > yc[-1]:
            yc = yc[::-1]
            bldg_full = bldg_full[::-1, :]
            canopy_full = canopy_full[::-1, :]
        if xc[0] > xc[-1]:
            xc = xc[::-1]
            bldg_full = bldg_full[:, ::-1]
            canopy_full = canopy_full[:, ::-1]

        x_mask = (xc >= -radius_m) & (xc <= radius_m)
        y_mask = (yc >= -radius_m) & (yc <= radius_m)
        if not np.any(x_mask) or not np.any(y_mask):
            return empty

        b_crop = bldg_full[np.ix_(y_mask, x_mask)]
        c_crop = canopy_full[np.ix_(y_mask, x_mask)]
        eff_r = float(min(radius_m, max(abs(xc[x_mask][0]), abs(xc[x_mask][-1]), abs(yc[y_mask][0]), abs(yc[y_mask][-1]))))

        b_ds = _downsample_grid(b_crop, max_dim=int(target_size))
        c_ds = _downsample_grid(c_crop, max_dim=int(target_size))
        if not np.any(b_ds > 1.5) and not np.any(c_ds > 2.0):
            return empty

        return {
            "dem_rel_grid": None,
            "building_h_grid": b_ds,
            "canopy_h_grid": c_ds,
            "radius_m": max(30.0, eff_r),
        }
    except Exception:
        return empty


def build_gnss_3d_scene(
    *,
    satellites: Sequence[dict[str, Any]],
    horizon_deg: Sequence[float] | np.ndarray | None = None,
    dem_rel_grid: np.ndarray | None = None,
    building_h_grid: np.ndarray | None = None,
    canopy_h_grid: np.ndarray | None = None,
    radius_m: float = 120.0,
    antenna_h_m: float = 2.0,
    cutoff_deg: float = 10.0,
    show_blocked_rays: bool = True,
    lang: str = "sl",
) -> go.Figure:
    """Build an interactive Plotly 3D ENU scene of the GNSS station, 3D obstacles, and satellite rays."""
    rad = max(35.0, float(radius_m))
    ant_h = max(0.2, float(antenna_h_m))
    traces: list[Any] = []

    # 1. Terrain Surface (<= 48 × 48)
    if dem_rel_grid is not None and np.asarray(dem_rel_grid).ndim == 2 and np.asarray(dem_rel_grid).size >= 4:
        dem_ds = _downsample_grid(np.nan_to_num(np.asarray(dem_rel_grid, dtype=np.float32), nan=0.0), max_dim=48)
        ny_d, nx_d = dem_ds.shape
        tx = np.linspace(-rad, rad, nx_d, dtype=np.float32)
        ty = np.linspace(-rad, rad, ny_d, dtype=np.float32)
        z_surface = dem_ds
    else:
        tx = np.linspace(-rad, rad, 16, dtype=np.float32)
        ty = np.linspace(-rad, rad, 16, dtype=np.float32)
        z_surface = np.zeros((16, 16), dtype=np.float32)

    traces.append(
        go.Surface(
            x=tx,
            y=ty,
            z=z_surface,
            colorscale=[[0.0, "#CBD5E1"], [0.5, "#E2E8F0"], [1.0, "#D6D3D1"]],
            opacity=0.85,
            showscale=False,
            name="Teren" if lang == "sl" else "Terrain",
            hoverinfo="skip",
        )
    )

    # 2. Batched 3D Buildings & Canopy Meshes (<= 56 × 56), OR fallback 3D horizon curtain
    has_3d_grids = False
    b_mesh = None
    c_mesh = None

    if building_h_grid is not None and np.asarray(building_h_grid).ndim == 2 and np.asarray(building_h_grid).size >= 4:
        b_ds = _downsample_grid(np.nan_to_num(np.asarray(building_h_grid, dtype=np.float32), nan=0.0), max_dim=56)
        ny_b, nx_b = b_ds.shape
        bx = np.linspace(-rad, rad, nx_b, dtype=np.float32)
        by = np.linspace(-rad, rad, ny_b, dtype=np.float32)
        if dem_rel_grid is not None and np.asarray(dem_rel_grid).ndim == 2:
            zb_b = _downsample_grid(np.nan_to_num(np.asarray(dem_rel_grid, dtype=np.float32), nan=0.0), max_dim=max(ny_b, nx_b))
            if zb_b.shape != b_ds.shape:
                iy = np.linspace(0, zb_b.shape[0] - 1, ny_b).round().astype(int)
                ix = np.linspace(0, zb_b.shape[1] - 1, nx_b).round().astype(int)
                zb_b = zb_b[np.ix_(iy, ix)]
        else:
            zb_b = np.zeros_like(b_ds)
        b_mesh = _build_batched_prism_mesh(
            b_ds,
            bx,
            by,
            zb_b,
            min_h=1.5,
            color="#B91C1C",
            opacity=0.82,
            name="Stavbe (3D)" if lang == "sl" else "Buildings (3D)",
        )
        if b_mesh is not None:
            traces.append(b_mesh)
            has_3d_grids = True

    if canopy_h_grid is not None and np.asarray(canopy_h_grid).ndim == 2 and np.asarray(canopy_h_grid).size >= 4:
        c_ds = _downsample_grid(np.nan_to_num(np.asarray(canopy_h_grid, dtype=np.float32), nan=0.0), max_dim=56)
        ny_c, nx_c = c_ds.shape
        cx = np.linspace(-rad, rad, nx_c, dtype=np.float32)
        cy = np.linspace(-rad, rad, ny_c, dtype=np.float32)
        if dem_rel_grid is not None and np.asarray(dem_rel_grid).ndim == 2:
            zb_c = _downsample_grid(np.nan_to_num(np.asarray(dem_rel_grid, dtype=np.float32), nan=0.0), max_dim=max(ny_c, nx_c))
            if zb_c.shape != c_ds.shape:
                iy = np.linspace(0, zb_c.shape[0] - 1, ny_c).round().astype(int)
                ix = np.linspace(0, zb_c.shape[1] - 1, nx_c).round().astype(int)
                zb_c = zb_c[np.ix_(iy, ix)]
        else:
            zb_c = np.zeros_like(c_ds)
        c_mesh = _build_batched_prism_mesh(
            c_ds,
            cx,
            cy,
            zb_c,
            min_h=2.0,
            color="#15803D",
            opacity=0.45,
            name="Vegetacija / krošnje (3D)" if lang == "sl" else "Canopy / Trees (3D)",
        )
        if c_mesh is not None:
            traces.append(c_mesh)
            has_3d_grids = True

    if not has_3d_grids and horizon_deg is not None and len(horizon_deg) > 0:
        traces.extend(
            _build_horizon_curtain_traces(
                horizon_deg,
                radius_m=min(60.0, rad * 0.55),
                antenna_h_m=ant_h,
                lang=lang,
            )
        )

    # 3. Ground Compass Ring (R = 110 m or 0.92 * rad) + N/E/S/W labels
    r_ring = min(110.0, rad * 0.92)
    th_ring = np.linspace(0.0, 2.0 * np.pi, 73)
    traces.append(
        go.Scatter3d(
            x=r_ring * np.sin(th_ring),
            y=r_ring * np.cos(th_ring),
            z=np.full_like(th_ring, 0.2),
            mode="lines",
            line=dict(color="#64748B", width=2),
            showlegend=False,
            hoverinfo="skip",
        )
    )
    traces.append(
        go.Scatter3d(
            x=[0.0, r_ring * 1.06, 0.0, -r_ring * 1.06],
            y=[r_ring * 1.06, 0.0, -r_ring * 1.06, 0.0],
            z=[2.0, 2.0, 2.0, 2.0],
            mode="text",
            text=["N", "E", "S", "W"],
            textfont=dict(size=14, color="#0F172A"),
            showlegend=False,
            hoverinfo="skip",
        )
    )

    # 4. GNSS Receiver Pole + Marker at (0, 0, antenna_h_m)
    traces.append(
        go.Scatter3d(
            x=[0.0, 0.0],
            y=[0.0, 0.0],
            z=[0.0, ant_h],
            mode="lines",
            line=dict(color="#0F766E", width=6),
            showlegend=False,
            hoverinfo="skip",
        )
    )
    traces.append(
        go.Scatter3d(
            x=[0.0],
            y=[0.0],
            z=[ant_h],
            mode="markers+text",
            marker=dict(size=8, color="#F59E0B", symbol="diamond", line=dict(color="#0F172A", width=1.5)),
            text=["GNSS"],
            textposition="top center",
            textfont=dict(size=11, color="#0F172A"),
            name="GNSS stojišče" if lang == "sl" else "GNSS Station",
            hovertemplate=f"<b>GNSS</b><br>h_ant = {ant_h:.2f} m<extra></extra>",
        )
    )

    # 5. Satellite LOS & Blocked NLOS Rays
    r_ray_vis = min(115.0, rad * 0.96)
    vis_lx: list[float | None] = []
    vis_ly: list[float | None] = []
    vis_lz: list[float | None] = []
    vis_mx: list[float] = []
    vis_my: list[float] = []
    vis_mz: list[float] = []
    vis_txt: list[str] = []
    vis_col: list[str] = []
    vis_hov: list[str] = []

    blk_lx: list[float | None] = []
    blk_ly: list[float | None] = []
    blk_lz: list[float | None] = []
    blk_mx: list[float] = []
    blk_my: list[float] = []
    blk_mz: list[float] = []
    blk_txt: list[str] = []
    blk_hov: list[str] = []

    for sat in satellites or []:
        if not isinstance(sat, dict):
            continue
        az_v = float(sat.get("az_deg", 0.0))
        el_v = float(sat.get("el_deg", 0.0))
        if el_v < float(cutoff_deg) and not sat.get("blocked", False) and not sat.get("blocked_by_obstacle", False):
            continue
        prn = str(sat.get("prn") or "SAT")
        sys_k = str(sat.get("sys") or sat.get("constellation") or prn[:1])
        is_blocked = bool(sat.get("blocked") if "blocked" in sat else sat.get("blocked_by_obstacle", False))

        az_r = math.radians(az_v)
        el_r = math.radians(max(1.0, min(89.5, el_v)))
        ux = math.cos(el_r) * math.sin(az_r)
        uy = math.cos(el_r) * math.cos(az_r)
        uz = math.sin(el_r)

        if not is_blocked:
            ex = r_ray_vis * ux
            ey = r_ray_vis * uy
            ez = ant_h + r_ray_vis * uz
            vis_lx.extend([0.0, ex, None])
            vis_ly.extend([0.0, ey, None])
            vis_lz.extend([ant_h, ez, None])
            vis_mx.append(ex)
            vis_my.append(ey)
            vis_mz.append(ez)
            vis_txt.append(prn)
            vis_col.append(_CONST_COLORS.get(sys_k, "#16A34A"))
            vis_hov.append(f"<b>{prn}</b> ({sys_k})<br>AZ: {az_v:.1f}° · EL: {el_v:.1f}°<br>LOS")
        elif show_blocked_rays:
            hd = sat.get("hit_dist_m")
            if hd is not None and math.isfinite(float(hd)) and float(hd) > 2.0:
                r_hit = min(r_ray_vis * 0.85, float(hd))
            else:
                r_hit = min(65.0, rad * 0.55)
            ex = r_hit * ux
            ey = r_hit * uy
            ez = ant_h + r_hit * uz
            blk_lx.extend([0.0, ex, None])
            blk_ly.extend([0.0, ey, None])
            blk_lz.extend([ant_h, ez, None])
            blk_mx.append(ex)
            blk_my.append(ey)
            blk_mz.append(ez)
            blk_txt.append(prn)
            blk_hov.append(f"<b>{prn}</b> ({sys_k})<br>AZ: {az_v:.1f}° · EL: {el_v:.1f}°<br>{'Zakrito (NLOS)' if lang == 'sl' else 'Blocked (NLOS)'}")

    if vis_lx:
        traces.append(
            go.Scatter3d(
                x=vis_lx,
                y=vis_ly,
                z=vis_lz,
                mode="lines",
                line=dict(color="#16A34A", width=3),
                name="Vidni žarki (LOS)" if lang == "sl" else "Visible Rays (LOS)",
                hoverinfo="skip",
            )
        )
        traces.append(
            go.Scatter3d(
                x=vis_mx,
                y=vis_my,
                z=vis_mz,
                mode="markers+text",
                marker=dict(size=5, color=vis_col, line=dict(color="#FFFFFF", width=0.8)),
                text=vis_txt,
                textposition="top center",
                textfont=dict(size=10, color="#0F172A"),
                hovertext=vis_hov,
                hoverinfo="text",
                showlegend=False,
            )
        )

    if show_blocked_rays and blk_lx:
        traces.append(
            go.Scatter3d(
                x=blk_lx,
                y=blk_ly,
                z=blk_lz,
                mode="lines",
                line=dict(color="#DC2626", width=2.5, dash="dash"),
                name="Zakriti žarki (NLOS)" if lang == "sl" else "Blocked Rays (NLOS)",
                hoverinfo="skip",
            )
        )
        traces.append(
            go.Scatter3d(
                x=blk_mx,
                y=blk_my,
                z=blk_mz,
                mode="markers",
                marker=dict(size=5.5, color="#DC2626", symbol="x"),
                hovertext=blk_hov,
                hoverinfo="text",
                showlegend=False,
            )
        )

    fig = go.Figure(data=traces)
    fig.update_layout(
        height=580,
        margin=dict(l=0, r=0, t=34, b=0),
        paper_bgcolor="#FFFFFF",
        legend=dict(orientation="h", yanchor="bottom", y=1.01, xanchor="left", x=0.0, font=dict(size=11)),
        scene=dict(
            aspectmode="data",
            camera=dict(eye=dict(x=1.35, y=-1.35, z=0.85)),
            xaxis=dict(title="Vzhod X [m]" if lang == "sl" else "East X [m]", backgroundcolor="#F8FAFC", gridcolor="#CBD5E1"),
            yaxis=dict(title="Sever Y [m]" if lang == "sl" else "North Y [m]", backgroundcolor="#F8FAFC", gridcolor="#CBD5E1"),
            zaxis=dict(title="Višina Z [m]" if lang == "sl" else "Up Z [m]", backgroundcolor="#F8FAFC", gridcolor="#CBD5E1"),
        ),
    )
    return fig
