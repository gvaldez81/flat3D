"""
cli.py — Terminal interface for flat3D.
Wraps core.py with argparse, progress output, and friendly error handling.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from core import (
    PALETAS,
    PRINTERS,
    ConvertResult,
    Flat3DError,
    SVGParseError,
    convert,
    map_to_palette,
    parse_svg_colors,
    quantize_colors,
    remove_background,
    compute_hole_geometry,
)


# ─── Output Helpers ────────────────────────────────────────────────────────────

def ok(msg: str) -> None:
    print(f"  \u2713 {msg}")


def warn(msg: str) -> None:
    print(f"  \u26a0 {msg}")


def err(msg: str) -> None:
    print(f"  \u2717 {msg}", file=sys.stderr)


def section(title: str) -> None:
    print(f"\n{title}")
    print("─" * (len(title) + 2))


# ─── Argument Parser ───────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flat3D",
        description="Convert SVG files to 3MF, separated by fill color.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python cli.py logo.svg
  python cli.py logo.svg --altura 4 --modo ambos --base
  python cli.py logo.svg --modo separado --output-dir ./output
  python cli.py logo.svg --altura 2 --scale 0.2646 --modo combinado

Scale hint:
  SVG designed at 96 DPI → use --scale 0.2646  (1 px = 25.4/96 mm)
  SVG designed at 90 DPI → use --scale 0.2822  (1 px = 25.4/90 mm)
  SVG designed in mm     → use --scale 1.0 (default)
        """,
    )
    parser.add_argument(
        "svg_path",
        type=Path,
        help="Input SVG file",
    )
    parser.add_argument(
        "--altura",
        type=float,
        default=3.0,
        metavar="MM",
        help="Extrusion height in mm (default: 3)",
    )
    parser.add_argument(
        "--modo",
        choices=["separado", "combinado", "ambos"],
        default="ambos",
        help="Output mode (default: ambos)",
    )
    parser.add_argument(
        "--base",
        action="store_true",
        default=False,
        help="Add a thin base plate under all geometry",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Output directory (default: same directory as the SVG)",
    )
    parser.add_argument(
        "--resolution",
        type=float,
        default=0.1,
        metavar="STEP",
        help="Bezier curve discretization step in SVG units (default: 0.1). "
             "Lower = smoother curves, slower conversion.",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=1.0,
        metavar="FACTOR",
        help="Scale factor: SVG units → mm (default: 1.0). "
             "Use 0.2646 for 96-DPI SVGs.",
    )
    parser.add_argument(
        "--agrupar",
        type=int,
        default=None,
        metavar="N",
        help="Reduce all colors to N representative groups using k-means (ignored if --paleta is set).",
    )
    parser.add_argument(
        "--paleta",
        choices=list(PALETAS.keys()),
        default=None,
        help="Map all colors to a fixed palette. 'base8' = negro, blanco, gris, rojo, naranja, amarillo, verde, azul.",
    )
    parser.add_argument(
        "--impresora",
        choices=list(PRINTERS.keys()),
        default=None,
        help="Printer model. Enables build plate size checking and auto-scaling if needed.",
    )

    white_group = parser.add_argument_group(
        "manejo del blanco",
        "Las tres opciones son mutuamente excluyentes. Si no se especifica ninguna, "
        "el blanco se imprime como color normal.",
    )
    white_ex = white_group.add_mutually_exclusive_group()
    white_ex.add_argument(
        "--sin-fondo",
        action="store_true",
        default=False,
        help=(
            "Elimina el polígono blanco más grande antes de convertir (asume que es el fondo "
            "del canvas). El resto de blancos internos se imprimen normalmente."
        ),
    )
    white_ex.add_argument(
        "--blanco-como-hueco",
        action="store_true",
        default=False,
        help=(
            "Convierte TODAS las regiones blancas en huecos físicos: se restan de los colores "
            "adyacentes y NO se imprimen. Úsalo cuando el blanco representa espacio vacío "
            "(ventanas, agujeros, letras caladas)."
        ),
    )
    white_ex.add_argument(
        "--excluir-colores",
        metavar="COLORES",
        default=None,
        help=(
            "Omite completamente los colores indicados (no se extruyen ni exportan). "
            "Acepta nombres de paleta separados por coma: blanco,gris  "
            "o valores hex: #ffffff,#808080"
        ),
    )
    return parser


# ─── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    svg_path: Path = args.svg_path

    # ── Pre-flight checks ────────────────────────────────────────────────────
    if not svg_path.exists():
        err(f"File not found: {svg_path}")
        sys.exit(1)
    if svg_path.suffix.lower() != ".svg":
        warn(f"File does not have .svg extension: {svg_path.name}")

    print(f"\nflat3D — {svg_path.name}")
    print("=" * 40)
    print(f"  altura  : {args.altura} mm")
    print(f"  modo    : {args.modo}")
    print(f"  base    : {'sí' if args.base else 'no'}")
    print(f"  escala  : {args.scale}x")
    if args.paleta:
        print(f"  paleta  : {args.paleta}")
    elif args.agrupar:
        print(f"  agrupar : {args.agrupar} colores (k-means)")
    if args.sin_fondo:
        print(f"  blanco  : --sin-fondo (elimina fondo del canvas)")
    elif args.blanco_como_hueco:
        print(f"  blanco  : --blanco-como-hueco (huecos físicos)")
    elif args.excluir_colores:
        print(f"  blanco  : --excluir-colores {args.excluir_colores}")
    if args.impresora:
        bp = PRINTERS[args.impresora]
        print(f"  impresora: {args.impresora}  ({bp[0]}×{bp[1]}×{bp[2]} mm)")
    if args.output_dir:
        print(f"  destino : {args.output_dir}")

    # ── Preview colors ───────────────────────────────────────────────────────
    section("Analizando SVG")
    try:
        color_groups = parse_svg_colors(svg_path)
    except SVGParseError as exc:
        err(str(exc))
        sys.exit(1)

    if not color_groups:
        warn("No se encontraron paths con relleno en el SVG.")
        sys.exit(0)

    ok(f"Colores encontrados: {len(color_groups)}")

    # Reverse lookup: hex → name for display
    def _hex_name(h: str, pal: dict[str, str]) -> str:
        for name, val in pal.items():
            if val == h:
                return name
        return h.lstrip("#")

    if args.paleta:
        section(f"Mapeando → paleta {args.paleta}")
        palette = PALETAS[args.paleta]
        color_groups = map_to_palette(color_groups, palette)
        ok(f"Colores resultantes: {len(color_groups)}")
        for group in color_groups:
            name = _hex_name(group.color_hex, palette)
            print(f"     {group.color_hex}  {name:<10}  ({group.count} path{'s' if group.count != 1 else ''})")
    elif args.agrupar and len(color_groups) > args.agrupar:
        section(f"Agrupando → {args.agrupar} colores (k-means)")
        color_groups = quantize_colors(color_groups, args.agrupar)
        ok(f"Colores resultantes: {len(color_groups)}")
        for group in color_groups:
            print(f"     {group.color_hex}  ({group.count} path{'s' if group.count != 1 else ''})")
    else:
        for group in color_groups:
            print(f"     {group.color_hex}  ({group.count} path{'s' if group.count != 1 else ''})")

    # ── Convert ──────────────────────────────────────────────────────────────
    section("Convirtiendo")
    try:
        # Resolve --excluir-colores: accept palette names or raw hex codes
        excluir_hex: Optional[list[str]] = None
        if args.excluir_colores:
            active_palette = PALETAS[args.paleta] if args.paleta else {}
            excluir_hex = []
            for token in args.excluir_colores.split(","):
                token = token.strip().lower()
                if token in active_palette:
                    excluir_hex.append(active_palette[token])
                elif token.startswith("#"):
                    excluir_hex.append(token)
                else:
                    warn(f"Color '{token}' no reconocido en la paleta activa, ignorado.")

        result: ConvertResult = convert(
            svg_path=svg_path,
            altura_mm=args.altura,
            modo=args.modo,
            con_base=args.base,
            output_dir=args.output_dir,
            resolution=args.resolution,
            scale=args.scale,
            n_colors=args.agrupar,
            palette=PALETAS[args.paleta] if args.paleta else None,
            build_plate_mm=PRINTERS[args.impresora] if args.impresora else None,
            sin_fondo=args.sin_fondo,
            blanco_como_hueco=args.blanco_como_hueco,
            excluir_colores=excluir_hex,
        )
    except SVGParseError as exc:
        err(f"Error al leer SVG: {exc}")
        sys.exit(1)
    except Flat3DError as exc:
        err(f"Error de conversión: {exc}")
        sys.exit(1)
    except Exception as exc:
        err(f"Error inesperado: {exc}")
        sys.exit(1)

    # ── Results ──────────────────────────────────────────────────────────────
    section("Resultado")

    w_mm, d_mm, h_mm = result.dimensions_mm
    ok(f"Dimensiones finales: {w_mm} × {d_mm} × {h_mm} mm")
    if args.impresora:
        bp = PRINTERS[args.impresora]
        fits = "✓ cabe" if w_mm <= bp[0] and d_mm <= bp[1] else "⚠ no cabe"
        print(f"     Build plate {args.impresora}: {bp[0]}×{bp[1]} mm → {fits}")

    if result.files_generated:
        ok(f"Archivos generados: {len(result.files_generated)}")
        for f in result.files_generated:
            size_kb = f.stat().st_size / 1024
            print(f"     {f.name}  ({size_kb:.1f} KB)")
    else:
        warn("No se generaron archivos. Revisa que el SVG tenga paths con relleno.")

    if result.warnings:
        print()
        for w in result.warnings:
            if w.path_id == "build_plate":
                warn(f"Build plate: {w.reason}")
            else:
                warn(f"Path problemático: {w.path_id} ({w.reason})")

    print()


if __name__ == "__main__":
    main()
