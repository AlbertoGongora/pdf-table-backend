import io
import re
from typing import List, Optional, Dict, Any

import pdfplumber
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()

# En producción, cambia allow_origins a tu dominio del frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def _norm(s: Optional[str]) -> str:
    if s is None:
        return ""
    s = str(s).replace("\u00a0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s

def _row_empty(row: List[str]) -> bool:
    return all((_norm(c) == "") for c in row)

def _looks_like_items_header(row: List[str]) -> bool:
    """
    Detecta el header de la tabla principal de items.
    Heurística: que contenga varias de estas palabras clave.
    """
    text = " ".join(_norm(c).lower() for c in row)
    must = ["packlist", "quantity", "batch", "expiry"]
    hits = sum(1 for k in must if k in text)
    return hits >= 2  # suficiente robusto para este formato

def _pick_main_items_table(tables: List[pdfplumber.table.Table]) -> Optional[pdfplumber.table.Table]:
    """
    Elige la tabla que más probablemente sea la tabla de items.
    Prioriza:
      - que su primera fila parezca header de items
      - más celdas
    """
    best = None
    best_score = -1

    for t in tables:
        data = t.extract()
        if not data or len(data) < 2:
            continue

        header = [ _norm(x) for x in data[0] ]
        is_items = _looks_like_items_header(header)

        # score: celdas totales + bonus si es items
        cells = sum(len(r) for r in data if r)
        score = cells + (10_000 if is_items else 0)

        if score > best_score:
            best_score = score
            best = t

    return best

def extract_items_rows_from_pdf(file_bytes: bytes) -> Dict[str, Any]:
    """
    Extrae SOLO la tabla principal de items por página.
    No extrae texto suelto fuera de tablas.
    """
    rows: List[List[str]] = []
    pages_used = 0
    header: Optional[List[str]] = None

    # Estrategia lattice: usa líneas dibujadas para detectar celdas.
    # Esto evita “capturar” el texto de la cabecera.
    table_settings = {
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "intersection_tolerance": 5,
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "edge_min_length": 20,
        "min_words_vertical": 1,
        "min_words_horizontal": 1,
        "text_tolerance": 3,
    }

    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            found = page.find_tables(table_settings)
            if not found:
                continue

            table = _pick_main_items_table(found)
            if not table:
                continue

            data = table.extract()
            if not data or len(data) < 2:
                continue

            # normaliza filas
            data = [[_norm(c) for c in r] for r in data]

            # elimina filas vacías
            data = [r for r in data if not _row_empty(r)]

            if not data:
                continue

            # Si la primera fila es header de items, úsala como header global
            if _looks_like_items_header(data[0]):
                if header is None:
                    header = data[0]
                data = data[1:]  # quita header de filas
            else:
                # Si no parece header de items, NO lo mezclamos
                # (Evita que en páginas de “Statistical codes” se cuele otra tabla)
                continue

            for r in data:
                # Ajusta ancho a header
                if header is not None:
                    if len(r) < len(header):
                        r = r + [""] * (len(header) - len(r))
                    elif len(r) > len(header):
                        r = r[:len(header)]
                rows.append(r)

            pages_used += 1

    if header is None or not rows:
        raise ValueError("No se detectó la tabla principal de items en el PDF.")

    return {
        "pages_used": pages_used,
        "columns": header,
        "rows": rows,
        "row_count": len(rows),
    }

@app.get("/health")
def health():
    return {"ok": True}

@app.post("/extract")
async def extract(file: UploadFile = File(...)):
    try:
        file_bytes = await file.read()
        result = extract_items_rows_from_pdf(file_bytes)
        return result
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error extrayendo tabla: {e}")
