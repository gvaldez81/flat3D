"""
api.py — FastAPI REST interface for flat3D.
Stubs only — connect to core.py when ready to deploy.

# TODO: conectar con frontend React 19
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from core import SVGParseError, convert, parse_svg_colors

app = FastAPI(
    title="flat3D API",
    description="Converts SVG files to 3MF format, separated by fill color.",
    version="0.1.0",
)

# Allow React dev server during development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─── Schemas ───────────────────────────────────────────────────────────────────

from pydantic import BaseModel


class ColorGroupSchema(BaseModel):
    color_hex: str
    count: int
    path_ids: list[str]


class PreviewResponse(BaseModel):
    colors: list[ColorGroupSchema]
    total_paths: int


class ConvertResponse(BaseModel):
    files_generated: list[str]
    colors_found: int
    warnings: list[dict]


# ─── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/", tags=["health"])
async def root():
    """Health check."""
    return {"status": "ok", "service": "flat3D"}


@app.post(
    "/preview",
    response_model=PreviewResponse,
    summary="Parse SVG and return color groups without converting",
    tags=["conversion"],
)
async def preview(
    file: Annotated[UploadFile, File(description="SVG file to analyze")],
) -> PreviewResponse:
    """
    Receive an SVG and return a list of color groups (color + path count).
    Does NOT generate any 3MF files. Use this to preview before converting.

    # TODO: conectar con frontend React 19 — mostrar preview visual del SVG
    #       con cada color resaltado antes de confirmar la conversión.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_svg = Path(tmp_dir) / (file.filename or "input.svg")
        content = await file.read()
        tmp_svg.write_bytes(content)

        try:
            groups = parse_svg_colors(tmp_svg)
        except SVGParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return PreviewResponse(
            colors=[
                ColorGroupSchema(
                    color_hex=g.color_hex,
                    count=g.count,
                    path_ids=[p.element_id for p in g.paths],
                )
                for g in groups
            ],
            total_paths=sum(g.count for g in groups),
        )


@app.post(
    "/convertir",
    summary="Convert SVG to 3MF files separated by color",
    tags=["conversion"],
)
async def convertir(
    file: Annotated[UploadFile, File(description="SVG file to convert")],
    altura_mm: Annotated[float, Form(description="Extrusion height in mm")] = 3.0,
    modo: Annotated[str, Form(description="separado | combinado | ambos")] = "ambos",
    con_base: Annotated[bool, Form(description="Add base plate")] = False,
    scale: Annotated[float, Form(description="SVG units to mm scale factor")] = 1.0,
    resolution: Annotated[float, Form(description="Bezier discretization step")] = 0.1,
):
    """
    Upload an SVG and receive 3MF file(s) in return.

    - **separado**: one .3mf per color
    - **combinado**: one .3mf with all colors as a multi-object scene
    - **ambos**: both of the above

    # TODO: conectar con frontend React 19 — retornar un ZIP cuando modo=ambos,
    #       y permitir preview 3D interactivo de los meshes antes de descargar.
    """
    if modo not in ("separado", "combinado", "ambos"):
        raise HTTPException(status_code=422, detail=f"modo must be separado|combinado|ambos")

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_dir_path = Path(tmp_dir)
        tmp_svg = tmp_dir_path / (file.filename or "input.svg")
        content = await file.read()
        tmp_svg.write_bytes(content)

        try:
            result = convert(
                svg_path=tmp_svg,
                altura_mm=altura_mm,
                modo=modo,
                con_base=con_base,
                output_dir=tmp_dir_path,
                resolution=resolution,
                scale=scale,
            )
        except SVGParseError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        if not result.files_generated:
            raise HTTPException(
                status_code=422,
                detail="No meshes could be generated. Check that the SVG has filled paths.",
            )

        # Return the first file directly; TODO: ZIP for multiple files
        first_file = result.files_generated[0]
        # Note: file will be deleted after response because of TemporaryDirectory context.
        # TODO: use a proper staging area or object storage in production.
        return FileResponse(
            path=str(first_file),
            media_type="model/3mf",
            filename=first_file.name,
        )


# ─── Dev runner ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("api:app", host="0.0.0.0", port=8000, reload=True)
