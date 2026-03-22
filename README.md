# flat3D

Convert SVG files to **3MF** (3D printing format), automatically separated by fill color.
Each fill color becomes an independent body — ready to print in multiple materials or colors.

```
logo.svg  ──► logo_rojo.3mf
          ──► logo_azul.3mf
          ──► logo_negro.3mf
          ──► logo_combinado.3mf   (all colors in one file)
```

---

## Installation

```bash
cd flat3D

# Create virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate       # macOS / Linux
# .venv\Scripts\activate        # Windows

# Install dependencies
pip install -r requirements.txt
```

**Python 3.10+ required.**

---

## CLI Usage

```bash
python cli.py <svg_file> [options]
```

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--altura MM` | `3` | Extrusion height in mm |
| `--modo` | `ambos` | `separado` · `combinado` · `ambos` |
| `--base` | off | Add a thin base plate under all geometry |
| `--output-dir DIR` | SVG directory | Output folder for .3mf files |
| `--resolution STEP` | `0.1` | Bezier discretization step (smaller = smoother) |
| `--scale FACTOR` | `1.0` | SVG units → mm multiplier |

### Examples

```bash
# Basic — generate one 3MF per color + one combined file, 3 mm tall
python cli.py logo.svg

# 4 mm tall, with base plate, all modes
python cli.py logo.svg --altura 4 --modo ambos --base

# Only one file with all colors
python cli.py logo.svg --modo combinado

# SVG designed at 96 DPI (Inkscape default since v1.0)
python cli.py logo.svg --scale 0.2646 --altura 2

# Output to a specific folder, extra smooth curves
python cli.py logo.svg --output-dir ./output --resolution 0.05
```

### Sample output

```
flat3D — logo.svg
========================================
  altura  : 4 mm
  modo    : ambos
  base    : sí
  escala  : 1.0x

Analizando SVG
──────────────
  ✓ Colores encontrados: 3
     #e63946  (5 paths)
     #457b9d  (3 paths)
     #000000  (1 path)

Convirtiendo
────────────

Resultado
─────────
  ✓ Archivos generados: logo_e63946.3mf, logo_457b9d.3mf, logo_000000.3mf, logo_combinado.3mf
     /ruta/logo_e63946.3mf   (14.2 KB)
     /ruta/logo_457b9d.3mf   (9.8 KB)
     /ruta/logo_000000.3mf   (3.1 KB)
     /ruta/logo_combinado.3mf  (28.4 KB)
```

---

## SVG Preparation Tips

- **Define fill colors directly on `<path>` elements** (not only on parent `<g>` groups).
  Color inheritance from parent elements is not yet fully supported.
- **Flatten transforms** in your SVG editor before exporting (Inkscape: *File → Clean Up Document*).
- For **text**, convert to paths before exporting (*Path → Object to Path* in Inkscape).
- Strokes are ignored — only `fill` colors are extruded.
- Gradients, patterns, and `fill="none"` paths are skipped.

### Scale reference

| SVG designed in | `--scale` value |
|-----------------|-----------------|
| mm (default)    | `1.0` |
| px at 96 DPI    | `0.2646` |
| px at 90 DPI    | `0.2822` |
| pt (points)     | `0.3528` |

---

## Run the API (optional)

```bash
pip install fastapi uvicorn python-multipart

python api.py
# → http://localhost:8000
# → http://localhost:8000/docs  (Swagger UI)
```

### Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | Health check |
| `POST` | `/preview` | Parse SVG, return color groups (no files generated) |
| `POST` | `/convertir` | Upload SVG, receive 3MF |

---

## Architecture

```
flat3D/
├── core.py          ← Pure logic. No CLI, no HTTP. Import from anywhere.
├── cli.py           ← Terminal interface. Calls core.py.
├── api.py           ← FastAPI stubs. Calls core.py.
└── requirements.txt
```

`core.py` has no side effects and is framework-agnostic — it can be imported by CLI, API, tests, or any other runner.

---

## Próximos pasos: envolver con React 19 + FastAPI

The architecture is already ready for a web frontend. Planned roadmap:

### Backend (`api.py`)
- [ ] ZIP response when `modo=ambos` (multiple files)
- [ ] Proper file staging area (don't delete files during response)
- [ ] Streaming progress via Server-Sent Events (SSE)
- [ ] Authentication / API key middleware
- [ ] Background task queue (Celery / ARQ) for large SVGs

### Frontend (React 19)
- [ ] Drag-and-drop SVG upload
- [ ] Color picker — pick which colors to include / exclude
- [ ] Interactive 3D preview using `@react-three/fiber` (Three.js)
- [ ] Per-color height control
- [ ] Download button for individual colors or ZIP of all files
- [ ] Dark mode

### Infrastructure
- [ ] Docker image with `uvicorn` + `nginx`
- [ ] GitHub Actions CI — run `pytest` on PRs
- [ ] Deploy to Fly.io / Railway

---

## License

MIT
