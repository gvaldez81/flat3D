"""
core.py — Pure conversion logic for flat3D.
No CLI, no HTTP, no side effects. Only returns data or raises typed exceptions.
"""
from __future__ import annotations

import colorsys
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

import numpy as np
import trimesh
import trimesh.creation
import trimesh.util
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import unary_union
from svgpathtools import Arc, CubicBezier, Line, Path as SvgPath
from svgpathtools import QuadraticBezier, parse_path, svg2paths2

logger = logging.getLogger(__name__)


# ─── Exceptions ────────────────────────────────────────────────────────────────

class Flat3DError(Exception):
    """Base exception for flat3D errors."""


class SVGParseError(Flat3DError):
    """Raised when the SVG cannot be parsed."""


class ExportError(Flat3DError):
    """Raised when 3MF export fails."""


# ─── Data Classes ──────────────────────────────────────────────────────────────

@dataclass
class PathInfo:
    """A single SVG path with its resolved color."""
    d: str           # SVG path data string (transforms already applied)
    element_id: str  # Original element ID or auto-generated
    color_hex: str   # Normalized hex color e.g. "#ff0000"


@dataclass
class ColorGroup:
    """All SVG paths sharing the same fill color."""
    color_hex: str
    paths: list[PathInfo] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.paths)


@dataclass
class PathWarning:
    """Warning about a path that could not be processed cleanly."""
    path_id: str
    reason: str


@dataclass
class ConvertResult:
    """Result returned by convert()."""
    colors_found: int
    color_groups: list[ColorGroup]
    files_generated: list[Path]
    warnings: list[PathWarning]
    dimensions_mm: tuple[float, float, float] = field(default_factory=lambda: (0.0, 0.0, 0.0))


# ─── Color Utilities ───────────────────────────────────────────────────────────

# Subset of CSS named colors (extended list)
CSS_COLORS: dict[str, str] = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000",
    "green": "#008000", "blue": "#0000ff", "yellow": "#ffff00",
    "orange": "#ffa500", "purple": "#800080", "pink": "#ffc0cb",
    "gray": "#808080", "grey": "#808080", "cyan": "#00ffff",
    "magenta": "#ff00ff", "brown": "#a52a2a", "lime": "#00ff00",
    "navy": "#000080", "teal": "#008080", "silver": "#c0c0c0",
    "maroon": "#800000", "olive": "#808000", "aqua": "#00ffff",
    "fuchsia": "#ff00ff", "coral": "#ff7f50", "salmon": "#fa8072",
    "gold": "#ffd700", "khaki": "#f0e68c", "indigo": "#4b0082",
    "violet": "#ee82ee", "tan": "#d2b48c", "beige": "#f5f5dc",
    "ivory": "#fffff0", "lavender": "#e6e6fa", "crimson": "#dc143c",
    "turquoise": "#40e0d0", "sienna": "#a0522d", "chocolate": "#d2691e",
    "skyblue": "#87ceeb", "steelblue": "#4682b4", "tomato": "#ff6347",
    "orchid": "#da70d6", "plum": "#dda0dd", "peru": "#cd853f",
    "wheat": "#f5deb3", "linen": "#faf0e6", "mintcream": "#f5fffa",
}


def normalize_color(color_str: str) -> Optional[str]:
    """
    Normalize any CSS color format to lowercase #rrggbb hex.

    Handles: #RGB, #RRGGBB, #RRGGBBAA, rgb(), rgba(), hsl(), hsla(), CSS names.
    Returns None for none/transparent/gradients/variables.
    """
    if not color_str:
        return None

    s = color_str.strip().lower()

    if s in ("none", "transparent", "inherit", "currentcolor", ""):
        return None
    if s.startswith(("url(", "var(", "linear-gradient", "radial-gradient")):
        return None

    # CSS named color
    if s in CSS_COLORS:
        return CSS_COLORS[s]

    # #RGB → #RRGGBB
    if re.match(r"^#[0-9a-f]{3}$", s):
        r, g, b = s[1], s[2], s[3]
        return f"#{r}{r}{g}{g}{b}{b}"

    # #RRGGBB
    if re.match(r"^#[0-9a-f]{6}$", s):
        return s

    # #RRGGBBAA → strip alpha
    if re.match(r"^#[0-9a-f]{8}$", s):
        return s[:7]

    # rgb(r, g, b) — values or percentages, comma or space separated
    m = re.match(
        r"^rgba?\(\s*([\d.]+%?)\s*[,\s]\s*([\d.]+%?)\s*[,\s]\s*([\d.]+%?)"
        r"(?:\s*[,/]\s*[\d.]+%?)?\s*\)$",
        s,
    )
    if m:
        def _ch(v: str) -> int:
            return round(float(v[:-1]) * 255 / 100) if v.endswith("%") else round(float(v))
        r, g, b = _ch(m.group(1)), _ch(m.group(2)), _ch(m.group(3))
        return f"#{max(0,min(255,r)):02x}{max(0,min(255,g)):02x}{max(0,min(255,b)):02x}"

    # hsl(h, s%, l%) / hsla(...)
    m = re.match(
        r"^hsla?\(\s*([\d.]+)\s*[,\s]\s*([\d.]+)%\s*[,\s]\s*([\d.]+)%"
        r"(?:\s*[,/]\s*[\d.]+%?)?\s*\)$",
        s,
    )
    if m:
        h = float(m.group(1)) / 360
        sat = float(m.group(2)) / 100
        lig = float(m.group(3)) / 100
        r_f, g_f, b_f = colorsys.hls_to_rgb(h, lig, sat)
        return (
            f"#{round(r_f*255):02x}{round(g_f*255):02x}{round(b_f*255):02x}"
        )

    return None


def hex_to_rgba(hex_color: str, alpha: int = 255) -> np.ndarray:
    """Convert #rrggbb hex string to a (4,) uint8 RGBA numpy array."""
    h = hex_color.lstrip("#")
    return np.array(
        [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha],
        dtype=np.uint8,
    )


def _color_to_filename_part(hex_color: str) -> str:
    """Return a human-readable name for use in filenames."""
    for name, val in CSS_COLORS.items():
        if val == hex_color:
            return name
    return hex_color.lstrip("#")


# ─── SVG Color Resolution ──────────────────────────────────────────────────────

def _style_value(style: str, prop: str) -> Optional[str]:
    """Extract a property value from a CSS inline style string."""
    for decl in style.split(";"):
        if ":" not in decl:
            continue
        k, _, v = decl.partition(":")
        if k.strip().lower() == prop:
            return v.strip()
    return None


def _resolve_fill(attrs: dict) -> Optional[str]:
    """
    Resolve the effective fill color from an SVG element's attribute dict.

    Priority: style.fill > fill attribute.
    Returns None if fill is 'none' or unresolvable.
    """
    style = attrs.get("style", "")
    if style:
        val = _style_value(style, "fill")
        if val is not None:
            return normalize_color(val)

    fill = attrs.get("fill")
    if fill:
        return normalize_color(fill)

    return None  # SVG default is black; caller decides


# ─── SVG Parsing ───────────────────────────────────────────────────────────────

def parse_svg_colors(svg_path: Union[str, Path]) -> list[ColorGroup]:
    """
    Parse an SVG file and group its paths by fill color.

    Uses svgpathtools.svg2paths2 which applies element transforms automatically.
    Paths with no explicit fill are assigned black (#000000).
    Paths with fill="none" or fill="transparent" are skipped.

    Args:
        svg_path: Path to the SVG file.

    Returns:
        List of ColorGroup, one per unique color found, in document order.

    Raises:
        SVGParseError: If the file cannot be opened or parsed.
    """
    svg_path = Path(svg_path)
    if not svg_path.exists():
        raise SVGParseError(f"File not found: {svg_path}")

    try:
        paths, attributes, _svg_attrs = svg2paths2(str(svg_path))
    except Exception as exc:
        raise SVGParseError(f"Could not parse SVG '{svg_path.name}': {exc}") from exc

    DEFAULT_COLOR = "#000000"
    groups: dict[str, ColorGroup] = {}

    for idx, (svg_path_obj, attrs) in enumerate(zip(paths, attributes)):
        if not svg_path_obj:  # empty path
            continue

        fill = _resolve_fill(attrs)
        if fill is None and "fill" in attrs and attrs["fill"].strip().lower() == "none":
            continue  # explicitly no fill → skip
        color = fill if fill is not None else DEFAULT_COLOR

        elem_id = attrs.get("id", f"element_{idx}")
        # Reconstruct d string from the already-transformed Path object
        d_str = svg_path_obj.d()

        if color not in groups:
            groups[color] = ColorGroup(color_hex=color)
        groups[color].paths.append(PathInfo(d=d_str, element_id=elem_id, color_hex=color))

    return list(groups.values())


# ─── Path → Shapely Polygon ────────────────────────────────────────────────────

def _discretize_svgpath(path: SvgPath, resolution: float) -> list[tuple[float, float]]:
    """
    Convert a svgpathtools Path to a list of (x, y) points.

    Curves are approximated by sampling at `resolution` intervals.
    Y axis is flipped (SVG ↓ → geometry ↑).
    """
    points: list[tuple[float, float]] = []

    for seg in path:
        if isinstance(seg, Line):
            pt = seg.start
            points.append((pt.real, -pt.imag))

        elif isinstance(seg, (CubicBezier, QuadraticBezier)):
            try:
                length = max(seg.length(), 1.0)
            except Exception:
                length = 10.0
            n = max(4, int(length / resolution))
            for i in range(n):
                pt = seg.point(i / n)
                points.append((pt.real, -pt.imag))

        elif isinstance(seg, Arc):
            try:
                length = max(seg.length(), 1.0)
            except Exception:
                length = 10.0
            n = max(4, int(length / resolution))
            for i in range(n):
                pt = seg.point(i / n)
                points.append((pt.real, -pt.imag))

    # Close with last segment's endpoint
    if path:
        end = path[-1].end
        points.append((end.real, -end.imag))

    return points


def _d_to_polygon(
    d_str: str,
    resolution: float = 0.1,
) -> Optional[Union[Polygon, MultiPolygon]]:
    """
    Convert an SVG path d-string to a Shapely geometry.

    Subpaths are combined using the even-odd rule (symmetric difference),
    which correctly creates holes for letters and logos.

    Args:
        d_str: SVG path data string.
        resolution: Sampling resolution for Bezier discretization (in SVG units).

    Returns:
        Shapely Polygon or MultiPolygon, or None if the path yields no valid geometry.
    """
    # Split at M/m to get individual closed subpaths
    subpath_strs = [s for s in re.split(r"(?=[Mm])", d_str.strip()) if s.strip()]

    polygons: list[Polygon] = []
    for sp_str in subpath_strs:
        try:
            sub_path = parse_path(sp_str)
        except Exception:
            continue
        pts = _discretize_svgpath(sub_path, resolution)
        if len(pts) < 3:
            continue
        try:
            poly = Polygon(pts)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if poly.is_valid and not poly.is_empty and poly.area > 1e-6:
                polygons.append(poly)
        except Exception:
            continue

    if not polygons:
        return None

    if len(polygons) == 1:
        return polygons[0]

    # Sort largest-first: the biggest polygon is the outer shell;
    # smaller contained polygons are holes (even-odd rule via containment).
    polygons.sort(key=lambda p: p.area, reverse=True)

    result: Union[Polygon, MultiPolygon] = polygons[0]
    for p in polygons[1:]:
        try:
            if result.contains(p):
                # Inner ring → subtract (creates a hole)
                result = result.difference(p)
            elif p.contains(result):
                # Encloses current result (rare) → invert
                result = p.difference(result)
            elif result.intersects(p):
                # Partial overlap → union (adjacent same-color regions)
                result = result.union(p)
            else:
                # Separate island → union
                result = result.union(p)
        except Exception:
            pass

    if result is None or result.is_empty:
        return None

    return result


# ─── White / Background Helpers ────────────────────────────────────────────────

def remove_background(
    color_groups: list[ColorGroup],
    bg_color: str = "#ffffff",
) -> list[ColorGroup]:
    """
    Remove the background polygon from the bg_color group.

    The background is identified as the path whose bounding box has the largest area.
    This is a reliable heuristic for SVGs exported from Illustrator/Inkscape, where the
    background is a single rectangle covering the entire canvas.

    If after removal the bg_color group becomes empty, it is also removed from the list.

    Args:
        color_groups: List of ColorGroup (after palette mapping).
        bg_color: Hex color to treat as background (default: white #ffffff).

    Returns:
        New list with the background path removed.
    """
    from svgpathtools import parse_path as _parse_path

    bg_group = next((g for g in color_groups if g.color_hex == bg_color), None)
    if bg_group is None or not bg_group.paths:
        return color_groups

    # Use path bounding box to find the largest (= background)
    max_area = -1.0
    max_id: Optional[str] = None
    for path_info in bg_group.paths:
        try:
            p = _parse_path(path_info.d)
            xmin, xmax, ymin, ymax = p.bbox()
            area = (xmax - xmin) * (ymax - ymin)
            if area > max_area:
                max_area = area
                max_id = path_info.element_id
        except Exception:
            pass

    if max_id is None:
        return color_groups

    result = []
    for group in color_groups:
        if group.color_hex == bg_color:
            remaining = [p for p in group.paths if p.element_id != max_id]
            if remaining:
                ng = ColorGroup(color_hex=bg_color)
                ng.paths = remaining
                result.append(ng)
            # If no remaining paths, the whole group disappears (background-only white)
        else:
            result.append(group)

    return result


def compute_hole_geometry(
    color_groups: list[ColorGroup],
    hole_color: str = "#ffffff",
    resolution: float = 0.1,
) -> Optional[Union[Polygon, MultiPolygon]]:
    """
    Compute the union of all polygons belonging to hole_color.

    Used by blanco_como_hueco: the result is subtracted from every other color's
    paths before extrusion, creating physical holes where the hole_color was.

    Args:
        color_groups: List of ColorGroup (after palette mapping and optional sin_fondo).
        hole_color: Hex color to turn into holes (default: white #ffffff).
        resolution: Bezier discretization resolution.

    Returns:
        Shapely geometry (union of all hole polygons) or None if hole_color not found.
    """
    hole_group = next((g for g in color_groups if g.color_hex == hole_color), None)
    if hole_group is None or not hole_group.paths:
        return None

    geoms: list[Union[Polygon, MultiPolygon]] = []
    for path_info in hole_group.paths:
        g = _d_to_polygon(path_info.d, resolution)
        if g is not None:
            geoms.append(g)

    if not geoms:
        return None

    try:
        return unary_union(geoms)
    except Exception:
        return geoms[0] if geoms else None


# ─── Extrusion ─────────────────────────────────────────────────────────────────

def extrude_path(
    path_d: str,
    height_mm: float,
    resolution: float = 0.1,
    scale: float = 1.0,
    subtract_geom: Optional[Union[Polygon, MultiPolygon]] = None,
) -> Optional[trimesh.Trimesh]:
    """
    Extrude an SVG path d-string into a 3D Trimesh.

    Args:
        path_d: SVG path data string.
        height_mm: Extrusion height in mm.
        resolution: Bezier discretization step (SVG units). Lower = smoother curves.
        scale: Multiplier to convert SVG units to mm (default 1.0 = 1 unit/mm).
        subtract_geom: Optional Shapely geometry to subtract from this path before
                       extrusion (used for blanco_como_hueco). Applied in SVG-unit
                       space, before the scale factor.

    Returns:
        Trimesh object or None if extrusion fails.
    """
    from shapely.affinity import scale as shapely_scale

    geom = _d_to_polygon(path_d, resolution)
    if geom is None:
        return None

    # Subtract holes before scaling (both are in SVG units at this point)
    if subtract_geom is not None:
        try:
            geom = geom.difference(subtract_geom)
            if geom is None or geom.is_empty:
                return None
        except Exception:
            pass  # Keep original geometry if difference fails

    if scale != 1.0:
        geom = shapely_scale(geom, xfact=scale, yfact=scale, origin=(0, 0, 0))

    try:
        if isinstance(geom, MultiPolygon):
            sub_meshes = []
            for poly in geom.geoms:
                if poly.area > 1e-6:
                    sub_meshes.append(trimesh.creation.extrude_polygon(poly, height_mm))
            if not sub_meshes:
                return None
            mesh = trimesh.util.concatenate(sub_meshes)
        else:
            mesh = trimesh.creation.extrude_polygon(geom, height_mm)
    except Exception as exc:
        logger.debug("Extrusion failed for path: %s", exc)
        return None

    return mesh


# ─── 3MF Export ────────────────────────────────────────────────────────────────

def export_3mf(
    meshes: list[trimesh.Trimesh],
    output_path: Union[str, Path],
    color_hex: Optional[str] = None,
) -> Path:
    """
    Export a list of meshes to a single .3mf file.

    Args:
        meshes: Trimesh objects to include.
        output_path: Destination .3mf path.
        color_hex: Optional hex color applied to all meshes (e.g. "#ff0000").

    Returns:
        Resolved Path of the output file.

    Raises:
        ExportError: If export fails or meshes list is empty.
    """
    if not meshes:
        raise ExportError("No meshes to export")

    output_path = Path(output_path)

    if color_hex:
        rgba = hex_to_rgba(color_hex)
        for mesh in meshes:
            mesh.visual.face_colors = rgba

    combined = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0].copy()

    try:
        combined.export(str(output_path))
    except Exception as exc:
        raise ExportError(f"Failed to write '{output_path.name}': {exc}") from exc

    return output_path


# ─── Base Plate ────────────────────────────────────────────────────────────────

def _create_base(
    all_meshes: list[trimesh.Trimesh],
    thickness_mm: float = 0.4,
    margin_mm: float = 1.0,
) -> trimesh.Trimesh:
    """
    Create a thin rectangular base plate encompassing all mesh footprints.

    The base is placed just below Z=0 so it sits under the extruded geometry.
    """
    bounds = np.array([m.bounds for m in all_meshes])
    min_x = float(bounds[:, 0, 0].min()) - margin_mm
    min_y = float(bounds[:, 0, 1].min()) - margin_mm
    max_x = float(bounds[:, 1, 0].max()) + margin_mm
    max_y = float(bounds[:, 1, 1].max()) + margin_mm

    base_poly = box(min_x, min_y, max_x, max_y)
    base_mesh = trimesh.creation.extrude_polygon(base_poly, thickness_mm)
    base_mesh.apply_translation([0.0, 0.0, -thickness_mm])
    return base_mesh


# ─── Palette Definitions & Printer Presets ────────────────────────────────────

# 8-color palette: the only colors allowed in output
PALETAS: dict[str, dict[str, str]] = {
    "base8": {
        "negro":    "#000000",
        "blanco":   "#ffffff",
        "gris":     "#808080",
        "rojo":     "#ff0000",
        "naranja":  "#ff8000",
        "amarillo": "#ffff00",
        "verde":    "#008000",
        "azul":     "#0000ff",
    },
}

# Build plate dimensions (width_mm, depth_mm, height_mm)
PRINTERS: dict[str, tuple[float, float, float]] = {
    "bambulab-x1e": (256.0, 256.0, 256.0),
    "bambulab-x1c": (256.0, 256.0, 256.0),
    "bambulab-p1s": (256.0, 256.0, 256.0),
    "bambulab-a1":  (256.0, 256.0, 256.0),
    "prusa-mk4":    (250.0, 210.0, 220.0),
    "creality-ender3": (220.0, 220.0, 250.0),
}


def _hsl(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Convert normalized RGB (0–1) to HSL. H in degrees [0,360), S and L in [0,1]."""
    max_c, min_c = max(r, g, b), min(r, g, b)
    l = (max_c + min_c) / 2
    delta = max_c - min_c
    if delta < 1e-6:
        return 0.0, 0.0, l
    s = delta / (1.0 - abs(2 * l - 1))
    if max_c == r:
        h = 60.0 * (((g - b) / delta) % 6)
    elif max_c == g:
        h = 60.0 * ((b - r) / delta + 2)
    else:
        h = 60.0 * ((r - g) / delta + 4)
    return h, s, l


def _nearest_palette_color(hex_color: str, palette: dict[str, str]) -> str:
    """
    Map a single hex color to the nearest palette color using HSL heuristics.

    Strategy:
    - Achromatic (low saturation, or very light/dark pastel) → negro / gris / blanco
    - Chromatic → mapped by hue angle to rojo / naranja / amarillo / verde / azul
    """
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0
    h, s, lum = _hsl(r, g, b)

    # A color is treated as achromatic if:
    #   - saturation < 20%, OR
    #   - it is a pastel (moderate sat, very light) or very dark shade
    is_achromatic = s < 0.20 or (s < 0.50 and (lum > 0.75 or lum < 0.20))

    if is_achromatic:
        if lum < 0.25:
            return palette.get("negro",    "#000000")
        elif lum < 0.60:
            return palette.get("gris",     "#808080")
        else:
            return palette.get("blanco",   "#ffffff")

    # Chromatic: map by hue angle
    # Red wraps around 0° / 360°
    if h < 20 or h >= 340:
        return palette.get("rojo",     "#ff0000")
    elif h < 45:
        return palette.get("naranja",  "#ff8000")
    elif h < 75:
        return palette.get("amarillo", "#ffff00")
    elif h < 165:
        return palette.get("verde",    "#008000")
    else:  # 165 – 340° covers cyan, blue, indigo, violet → azul
        return palette.get("azul",     "#0000ff")


def map_to_palette(
    color_groups: list[ColorGroup],
    palette: dict[str, str],
) -> list[ColorGroup]:
    """
    Map every color group to the perceptually nearest color in the given palette.

    Uses HSL-based heuristics (not k-means). Guarantees the output contains only
    colors present in the palette.

    Args:
        color_groups: List of ColorGroup from parse_svg_colors().
        palette: Dict of {name: hex} — e.g. PALETAS["base8"].

    Returns:
        New list of ColorGroups using only palette colors.
    """
    merged: dict[str, ColorGroup] = {}
    for group in color_groups:
        target = _nearest_palette_color(group.color_hex, palette)
        if target not in merged:
            merged[target] = ColorGroup(color_hex=target)
        merged[target].paths.extend(group.paths)
        for p in group.paths:
            p.color_hex = target
    return list(merged.values())


# ─── Color Quantization ────────────────────────────────────────────────────────

def quantize_colors(color_groups: list[ColorGroup], n_colors: int) -> list[ColorGroup]:
    """
    Reduce color groups to at most n_colors by k-means clustering in RGB space.

    Each original color is mapped to the nearest cluster centroid. Groups sharing
    a centroid are merged. The resulting group's color_hex is the average RGB of
    all colors in that cluster (weighted by path count).

    Args:
        color_groups: List of ColorGroup from parse_svg_colors().
        n_colors: Target number of color groups.

    Returns:
        New list with at most n_colors ColorGroups.
    """
    if len(color_groups) <= n_colors:
        return color_groups

    from scipy.cluster.vq import kmeans2, vq

    # Build RGB matrix and weights (path count per color)
    rgb = np.array(
        [
            [int(g.color_hex[1:3], 16), int(g.color_hex[3:5], 16), int(g.color_hex[5:7], 16)]
            for g in color_groups
        ],
        dtype=np.float64,
    )
    weights = np.array([max(g.count, 1) for g in color_groups], dtype=np.float64)

    # Repeat rows by weight so common colors influence centroids more
    rgb_weighted = np.repeat(rgb, weights.astype(int), axis=0)

    rng = np.random.default_rng(42)
    init_idx = rng.choice(len(rgb_weighted), size=min(n_colors, len(rgb_weighted)), replace=False)
    centroids, _ = kmeans2(rgb_weighted, rgb_weighted[init_idx], iter=30, minit="matrix")

    labels, _ = vq(rgb, centroids)

    # Compute weighted average color per cluster for the output hex
    merged: dict[int, ColorGroup] = {}
    cluster_rgb_sum: dict[int, np.ndarray] = {}
    cluster_weight_sum: dict[int, float] = {}

    for group_idx, (group, label) in enumerate(zip(color_groups, labels)):
        label = int(label)
        w = weights[group_idx]
        cluster_rgb_sum.setdefault(label, np.zeros(3))
        cluster_weight_sum.setdefault(label, 0.0)
        cluster_rgb_sum[label] += rgb[group_idx] * w
        cluster_weight_sum[label] += w

        if label not in merged:
            merged[label] = ColorGroup(color_hex="")  # placeholder
        merged[label].paths.extend(group.paths)

    # Assign averaged hex to each cluster
    for label, group in merged.items():
        avg = cluster_rgb_sum[label] / cluster_weight_sum[label]
        group.color_hex = (
            f"#{int(round(avg[0])):02x}{int(round(avg[1])):02x}{int(round(avg[2])):02x}"
        )
        # Update path_info color_hex to match new group color
        for p in group.paths:
            p.color_hex = group.color_hex

    return list(merged.values())


# ─── Main Entry Point ──────────────────────────────────────────────────────────

def convert(
    svg_path: Union[str, Path],
    altura_mm: float = 3.0,
    modo: str = "ambos",
    con_base: bool = False,
    output_dir: Optional[Union[str, Path]] = None,
    resolution: float = 0.1,
    scale: float = 1.0,
    base_thickness_mm: float = 0.4,
    n_colors: Optional[int] = None,
    palette: Optional[dict[str, str]] = None,
    build_plate_mm: Optional[tuple[float, float, float]] = None,
    sin_fondo: bool = False,
    blanco_como_hueco: bool = False,
    excluir_colores: Optional[list[str]] = None,
) -> ConvertResult:
    """
    Convert an SVG file to 3MF files, separated by fill color.

    Args:
        svg_path: Path to the input SVG file.
        altura_mm: Extrusion height in millimetres.
        modo: Output mode — "separado" (one file per color),
              "combinado" (all colors in one scene), or "ambos" (both).
        con_base: Whether to add a thin base plate under all geometry.
        output_dir: Directory for output files. Defaults to the SVG's directory.
        resolution: Bezier curve sampling step (SVG units). Lower = smoother.
        scale: Scale factor converting SVG units to mm (default 1 unit = 1 mm).
        base_thickness_mm: Base plate thickness when con_base=True.
        n_colors: If set, reduce colors via k-means to this many groups.
        palette: If set, map all colors to the nearest color in this palette dict.
                 Takes precedence over n_colors. Use PALETAS["base8"] for the 8-color palette.
        build_plate_mm: (width, depth, height) of the printer build plate.
                        If the geometry exceeds XY, it is auto-scaled to fit.
        sin_fondo: If True, remove the largest white polygon before converting
                   (assumed to be the canvas background). Requires palette or that
                   the background color is white (#ffffff).
        blanco_como_hueco: If True, white regions are subtracted from adjacent colored
                           regions and NOT printed. Creates physical holes in the model.
                           Implies the white color is excluded from output.
        excluir_colores: List of hex color codes to skip entirely (not extruded, not
                         exported). Example: ["#ffffff", "#808080"].

    Returns:
        ConvertResult with files generated, warnings, color groups, and final dimensions.

    Raises:
        SVGParseError: If the SVG cannot be parsed.
        ExportError: If a 3MF file cannot be written.
        ValueError: If modo is not a valid option.
    """
    valid_modes = {"separado", "combinado", "ambos"}
    if modo not in valid_modes:
        raise ValueError(f"modo must be one of {valid_modes}, got '{modo}'")

    svg_path = Path(svg_path)
    if output_dir is None:
        output_dir = svg_path.parent
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    stem = svg_path.stem
    warnings: list[PathWarning] = []
    files_generated: list[Path] = []

    # ── Parse colors ────────────────────────────────────────────────────────
    color_groups = parse_svg_colors(svg_path)

    # ── Color reduction — palette mapping takes precedence over k-means ────────
    if palette is not None:
        color_groups = map_to_palette(color_groups, palette)
    elif n_colors is not None and len(color_groups) > n_colors:
        color_groups = quantize_colors(color_groups, n_colors)

    # Determine the white hex for this run (from palette or default)
    white_hex = palette.get("blanco", "#ffffff") if palette else "#ffffff"

    # ── sin_fondo: remove the largest white polygon (canvas background) ──────
    if sin_fondo:
        before = len(color_groups)
        color_groups = remove_background(color_groups, bg_color=white_hex)
        removed = before - len(color_groups)
        if removed or any(g.color_hex == white_hex for g in color_groups):
            warnings.append(PathWarning(
                path_id="sin_fondo",
                reason="background polygon removed from white group",
            ))

    # ── blanco_como_hueco: compute white union → subtract from other paths ───
    hole_geom: Optional[Union[Polygon, MultiPolygon]] = None
    if blanco_como_hueco:
        hole_geom = compute_hole_geometry(color_groups, hole_color=white_hex, resolution=resolution)
        # Remove the white group — it won't be extruded, it becomes empty space
        color_groups = [g for g in color_groups if g.color_hex != white_hex]
        if hole_geom is not None:
            warnings.append(PathWarning(
                path_id="blanco_como_hueco",
                reason="white regions subtracted from adjacent colors and excluded from output",
            ))

    # ── excluir_colores: drop specified color groups entirely ─────────────────
    if excluir_colores:
        excluded_set = set(excluir_colores)
        color_groups = [g for g in color_groups if g.color_hex not in excluded_set]

    # ── Build meshes per color ───────────────────────────────────────────────
    color_meshes: dict[str, list[trimesh.Trimesh]] = {}

    for group in color_groups:
        group_meshes: list[trimesh.Trimesh] = []
        for path_info in group.paths:
            mesh = extrude_path(path_info.d, altura_mm, resolution, scale,
                                subtract_geom=hole_geom)
            if mesh is None:
                warnings.append(PathWarning(
                    path_id=path_info.element_id,
                    reason="extrusion failed (self-intersection or degenerate path, ignored)",
                ))
                continue
            # Validate mesh (trimesh 4.x removed is_valid; check geometry directly)
            if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
                warnings.append(PathWarning(
                    path_id=path_info.element_id,
                    reason="mesh is empty after extrusion, skipped",
                ))
                continue
            if not mesh.is_watertight:
                warnings.append(PathWarning(
                    path_id=path_info.element_id,
                    reason="mesh is non-watertight (open surface), included with warnings",
                ))
            group_meshes.append(mesh)

        if group_meshes:
            color_meshes[group.color_hex] = group_meshes

    if not color_meshes:
        return ConvertResult(
            colors_found=len(color_groups),
            color_groups=color_groups,
            files_generated=[],
            warnings=warnings,
        )

    # ── Optional base plate ──────────────────────────────────────────────────
    base_mesh: Optional[trimesh.Trimesh] = None
    if con_base:
        all_flat = [m for meshes in color_meshes.values() for m in meshes]
        try:
            base_mesh = _create_base(all_flat, base_thickness_mm)
        except Exception as exc:
            warnings.append(PathWarning(path_id="base", reason=f"base creation failed: {exc}"))

    # ── Build plate constraint — auto-scale XY if geometry is too large ──────
    all_flat = [m for meshes in color_meshes.values() for m in meshes]
    bounds = np.array([m.bounds for m in all_flat])
    geom_w = float(bounds[:, 1, 0].max() - bounds[:, 0, 0].min())
    geom_d = float(bounds[:, 1, 1].max() - bounds[:, 0, 1].min())

    xy_scale = 1.0
    if build_plate_mm is not None:
        bp_w, bp_d, _bp_z = build_plate_mm
        if geom_w > bp_w or geom_d > bp_d:
            xy_scale = min(bp_w / geom_w, bp_d / geom_d) * 0.98  # 2% safety margin
            matrix = np.diag([xy_scale, xy_scale, 1.0, 1.0]).astype(float)
            for meshes in color_meshes.values():
                for mesh in meshes:
                    mesh.apply_transform(matrix)
            if base_mesh:
                base_mesh.apply_transform(matrix)
            warnings.append(PathWarning(
                path_id="build_plate",
                reason=(
                    f"auto-escalado {xy_scale:.4f}x para caber en el build plate "
                    f"({geom_w:.1f}×{geom_d:.1f}mm → "
                    f"{geom_w*xy_scale:.1f}×{geom_d*xy_scale:.1f}mm)"
                ),
            ))

    final_w = geom_w * xy_scale
    final_d = geom_d * xy_scale

    # ── Center geometry on XY origin so it lands on the build plate ──────────
    all_flat_scaled = [m for meshes in color_meshes.values() for m in meshes]
    if base_mesh:
        all_flat_scaled.append(base_mesh)
    b2 = np.array([m.bounds for m in all_flat_scaled])
    cx = (b2[:, 0, 0].min() + b2[:, 1, 0].max()) / 2
    cy = (b2[:, 0, 1].min() + b2[:, 1, 1].max()) / 2
    center_t = np.array([-cx, -cy, 0.0])
    for meshes in color_meshes.values():
        for mesh in meshes:
            mesh.apply_translation(center_t)
    if base_mesh:
        base_mesh.apply_translation(center_t)

    # ── Export: separado ─────────────────────────────────────────────────────
    if modo in ("separado", "ambos"):
        for color_hex, meshes in color_meshes.items():
            color_name = _color_to_filename_part(color_hex)
            out = output_dir / f"{stem}_{color_name}.3mf"
            export_meshes = ([base_mesh] if base_mesh else []) + [m.copy() for m in meshes]
            export_3mf(export_meshes, out, color_hex)
            files_generated.append(out)

    # ── Export: combinado ────────────────────────────────────────────────────
    if modo in ("combinado", "ambos"):
        out = output_dir / f"{stem}_combinado.3mf"
        all_combined: list[trimesh.Trimesh] = []
        if base_mesh:
            bm = base_mesh.copy()
            bm.visual.face_colors = hex_to_rgba("#cccccc")
            all_combined.append(bm)
        for color_hex, meshes in color_meshes.items():
            rgba = hex_to_rgba(color_hex)
            for mesh in meshes:
                m = mesh.copy()
                m.visual.face_colors = rgba
                all_combined.append(m)
        try:
            combined = trimesh.util.concatenate(all_combined)
            combined.export(str(out))
            files_generated.append(out)
        except Exception as exc:
            raise ExportError(f"Failed to write combined mesh: {exc}") from exc

    return ConvertResult(
        colors_found=len(color_groups),
        color_groups=color_groups,
        files_generated=files_generated,
        warnings=warnings,
        dimensions_mm=(round(final_w, 1), round(final_d, 1), round(altura_mm, 1)),
    )
