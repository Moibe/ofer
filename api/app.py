"""HTTP API for the generated-username queue.

    POST /siguiente             -> reserve and return one available username (-> 'retrieved')
    POST /marcar-usado/{name}   -> confirm it was actually used (-> 'used')
    POST /liberar/{name}        -> a retrieved-but-unused one goes back to 'available'
    POST /generar?n=50          -> generate N more usernames into the pool
    POST /agregar               -> add specific usernames (manual entry) into the pool
    GET  /estadisticas          -> counts by status
    GET  /usernames?status=...  -> list usernames, optionally filtered by status
    GET  /geo/paises                    -> paises disponibles para /geo/revisar
    POST /geo/revisar                   -> revisa una URL desde varios paises (proxy + navegador real)
    GET  /geo/historial                 -> revisiones pasadas (registro, no la imagen)
    GET  /geo/captura/{lote_id}/{pais}   -> el screenshot guardado de esa revision

Run with: uvicorn api.app:app --reload --port 8020
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Iterator

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ofer.db import Database
from ofer.generator import UsernameGenerator
from ofer.geocheck import (
    PAISES,
    PROVEEDOR_DEFAULT,
    ErrorConfig,
    estado_proveedores,
    guardar_capturas,
    revisar,
    ruta_captura,
)
from ofer.geo_tor import limpiar_huerfanos

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Si al backend anterior lo mataron a la fuerza, sus tor quedaron
    # sueltos comiendo RAM y puertos - este es el momento de barrerlos.
    n = limpiar_huerfanos()
    if n:
        print(f"[geo] {n} proceso(s) tor huerfano(s) del arranque anterior, terminados.")
    yield


app = FastAPI(
    title="ofer API",
    description="Cola de usernames generados: pedir uno, confirmarlo usado, o liberarlo.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


def get_db() -> Iterator[Database]:
    db = Database()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/estadisticas")
def estadisticas(db: Database = Depends(get_db)) -> dict:
    return db.stats()


@app.get("/usernames")
def listar(status: str | None = None, limit: int = 200, db: Database = Depends(get_db)) -> list[dict]:
    return db.list_by_status(status=status, limit=limit)


@app.post("/siguiente")
def siguiente(db: Database = Depends(get_db)) -> dict:
    username = db.next_available()
    if username is None:
        raise HTTPException(
            status_code=404, detail="No hay usernames disponibles - genera mas con POST /generar"
        )
    db.mark_retrieved(username)
    return {"username": username, "status": "retrieved"}


@app.post("/marcar-usado/{username}")
def marcar_usado(username: str, db: Database = Depends(get_db)) -> dict:
    if not db.mark_used(username):
        raise HTTPException(status_code=404, detail="Username no existe o ya estaba 'used'")
    return {"username": username, "status": "used"}


@app.post("/liberar/{username}")
def liberar(username: str, db: Database = Depends(get_db)) -> dict:
    if not db.release(username):
        raise HTTPException(status_code=404, detail="Username no existe o no estaba en 'retrieved'")
    return {"username": username, "status": "available"}


@app.post("/generar")
def generar(n: int = 50, seed: int | None = None, db: Database = Depends(get_db)) -> dict:
    existing = db.all_usernames()
    generator = UsernameGenerator(seed=seed)
    names = generator.generate_many(n, exclude=existing)
    inserted = db.insert_generated(names)
    return {"solicitados": n, "generados": len(names), "insertados_nuevos": inserted}


class AgregarPayload(BaseModel):
    usernames: list[str]


@app.post("/agregar")
def agregar(payload: AgregarPayload, db: Database = Depends(get_db)) -> dict:
    limpios = [u.strip() for u in payload.usernames if u.strip()]
    if not limpios:
        raise HTTPException(status_code=400, detail="No se recibió ningún username válido.")
    inserted = db.insert_generated(limpios, source="manual")
    return {"solicitados": len(limpios), "insertados_nuevos": inserted}


@app.get("/geo/paises")
def geo_paises() -> dict:
    return {
        "paises": [{"codigo": c, "etiqueta": e} for c, e in PAISES.items()],
        **estado_proveedores(),
    }


class RevisarPayload(BaseModel):
    url: str
    paises: list[str] | None = None
    proveedor: str | None = None


@app.post("/geo/revisar")
async def geo_revisar(payload: RevisarPayload, db: Database = Depends(get_db)) -> dict:
    proveedor = payload.proveedor or PROVEEDOR_DEFAULT
    try:
        resultados = await revisar(payload.url, payload.paises, proveedor)
    except ErrorConfig as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    lote_id = uuid.uuid4().hex
    guardar_capturas(lote_id, resultados)
    dicts = [asdict(r) for r in resultados]
    db.guardar_revision(lote_id, payload.url, dicts, proveedor=proveedor)
    return {"lote_id": lote_id, "proveedor": proveedor, "resultados": dicts}


@app.get("/geo/historial")
def geo_historial(limit: int = 30, db: Database = Depends(get_db)) -> dict:
    lotes = db.historial_revisiones(limit=limit)
    for lote in lotes:
        for r in lote["resultados"]:
            r["tiene_captura"] = ruta_captura(lote["lote_id"], r["pais"]) is not None
    return {"lotes": lotes}


@app.get("/geo/captura/{lote_id}/{pais}")
def geo_captura(lote_id: str, pais: str):
    ruta = ruta_captura(lote_id, pais)
    if not ruta:
        raise HTTPException(status_code=404, detail="No hay captura guardada para ese país en ese lote.")
    return FileResponse(ruta, media_type="image/jpeg")
