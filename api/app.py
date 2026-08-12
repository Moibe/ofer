"""HTTP API for the generated-username queue.

    POST /siguiente             -> reserve and return one available username (-> 'retrieved')
    POST /marcar-usado/{name}   -> confirm it was actually used (-> 'used')
    POST /liberar/{name}        -> a retrieved-but-unused one goes back to 'available'
    POST /generar?n=50          -> generate N more usernames into the pool
    GET  /estadisticas          -> counts by status
    GET  /usernames?status=...  -> list usernames, optionally filtered by status

Run with: uvicorn api.app:app --reload --port 8020
"""

from __future__ import annotations

from typing import Iterator

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from ofer.db import Database
from ofer.generator import UsernameGenerator

app = FastAPI(
    title="ofer API",
    description="Cola de usernames generados: pedir uno, confirmarlo usado, o liberarlo.",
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
