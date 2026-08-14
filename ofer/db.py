"""SQLite-backed queue of generated usernames.

State machine per username: available -> retrieved -> used
(or retrieved -> available again via release(), for a retrieved-but-never-used one).

This is the source of truth for the "give me one, mark it used later" workflow
served by api/app.py. generate.py's txt output is a separate, unrelated
preview tool - usernames you print with it are NOT added to this queue.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "output" / "ofer.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS usernames (
    username      TEXT PRIMARY KEY,
    status        TEXT NOT NULL DEFAULT 'available',  -- 'available' | 'retrieved' | 'used'
    generated_at  TEXT NOT NULL,
    retrieved_at  TEXT,
    used_at       TEXT,
    source        TEXT NOT NULL DEFAULT 'generated'  -- 'generated' | 'manual'
);
CREATE INDEX IF NOT EXISTS ix_usernames_status ON usernames (status);

-- Un row por pais revisado; todos los rows de un mismo click de "Revisar"
-- (api/app.py::geo_revisar) comparten lote_id. No guarda el screenshot -
-- solo el registro de que se revisto y que salio, no la imagen.
CREATE TABLE IF NOT EXISTS revisiones (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lote_id    TEXT NOT NULL,
    url        TEXT NOT NULL,
    pais       TEXT NOT NULL,
    etiqueta   TEXT NOT NULL,
    status     INTEGER,
    url_final  TEXT,
    error      TEXT,
    creado_at  TEXT NOT NULL,
    proveedor  TEXT NOT NULL DEFAULT 'proxy',  -- 'tor' | 'proxy'
    aviso      TEXT                            -- ej. muro anti-bot: hay captura, pero no es la pagina real
);
CREATE INDEX IF NOT EXISTS ix_revisiones_lote ON revisiones (lote_id);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: FastAPI can open this dependency in one
        # threadpool thread and use it from another for the same request.
        # Safe here because each request gets its own connection via get_db()
        # and closes it when done - no two threads ever share one.
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._migrar()

    def _migrar(self) -> None:
        """CREATE TABLE IF NOT EXISTS no agrega columnas a una tabla que ya
        existia sin ellas - las bases de datos viejas necesitan estos ALTER
        una sola vez."""
        columnas = {r["name"] for r in self.conn.execute("PRAGMA table_info(usernames)")}
        if "source" not in columnas:
            self.conn.execute(
                "ALTER TABLE usernames ADD COLUMN source TEXT NOT NULL DEFAULT 'generated'"
            )
            self.conn.commit()
        cols_rev = {r["name"] for r in self.conn.execute("PRAGMA table_info(revisiones)")}
        if cols_rev and "proveedor" not in cols_rev:
            # 'proxy' como default porque todo lo revisado antes de que Tor
            # existiera salio por ahi.
            self.conn.execute(
                "ALTER TABLE revisiones ADD COLUMN proveedor TEXT NOT NULL DEFAULT 'proxy'"
            )
            self.conn.commit()
        if cols_rev and "aviso" not in cols_rev:
            self.conn.execute("ALTER TABLE revisiones ADD COLUMN aviso TEXT")
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def all_usernames(self) -> set[str]:
        rows = self.conn.execute("SELECT username FROM usernames").fetchall()
        return {r["username"] for r in rows}

    def insert_generated(self, names: list[str], source: str = "generated") -> int:
        now = now_utc()
        cur = self.conn.executemany(
            "INSERT OR IGNORE INTO usernames (username, status, generated_at, source)"
            " VALUES (?, 'available', ?, ?)",
            [(name, now, source) for name in names],
        )
        self.conn.commit()
        return cur.rowcount

    def next_available(self) -> str | None:
        row = self.conn.execute(
            "SELECT username FROM usernames WHERE status = 'available' ORDER BY generated_at ASC LIMIT 1"
        ).fetchone()
        return row["username"] if row else None

    def mark_retrieved(self, username: str) -> bool:
        cur = self.conn.execute(
            "UPDATE usernames SET status = 'retrieved', retrieved_at = ?"
            " WHERE username = ? AND status = 'available'",
            (now_utc(), username),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def mark_used(self, username: str) -> bool:
        cur = self.conn.execute(
            "UPDATE usernames SET status = 'used', used_at = ?"
            " WHERE username = ? AND status IN ('available', 'retrieved')",
            (now_utc(), username),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def release(self, username: str) -> bool:
        """Send a retrieved-but-unused username back to the available pool."""
        cur = self.conn.execute(
            "UPDATE usernames SET status = 'available', retrieved_at = NULL"
            " WHERE username = ? AND status = 'retrieved'",
            (username,),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def stats(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM usernames GROUP BY status"
        ).fetchall()
        counts = {r["status"]: r["n"] for r in rows}
        counts["total"] = sum(counts.values())
        return counts

    def list_by_status(self, status: str | None = None, limit: int = 200) -> list[dict]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM usernames WHERE status = ? ORDER BY generated_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM usernames ORDER BY generated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def guardar_revision(
        self, lote_id: str, url: str, resultados: list[dict], proveedor: str = "proxy"
    ) -> None:
        ahora = now_utc()
        self.conn.executemany(
            "INSERT INTO revisiones"
            " (lote_id, url, pais, etiqueta, status, url_final, error, creado_at, proveedor, aviso)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    lote_id, url, r["pais"], r["etiqueta"], r["status"],
                    r["url_final"], r["error"], ahora, proveedor, r.get("aviso"),
                )
                for r in resultados
            ],
        )
        self.conn.commit()

    def historial_revisiones(self, limit: int = 30) -> list[dict]:
        """Lotes mas recientes primero, cada uno con sus resultados por pais."""
        lotes = self.conn.execute(
            "SELECT lote_id, url, MIN(creado_at) AS creado_at, MIN(proveedor) AS proveedor"
            " FROM revisiones GROUP BY lote_id ORDER BY creado_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        resultado = []
        for lote in lotes:
            detalles = self.conn.execute(
                "SELECT pais, etiqueta, status, url_final, error, aviso FROM revisiones"
                " WHERE lote_id = ? ORDER BY etiqueta",
                (lote["lote_id"],),
            ).fetchall()
            resultado.append(
                {
                    "lote_id": lote["lote_id"],
                    "url": lote["url"],
                    "creado_at": lote["creado_at"],
                    "proveedor": lote["proveedor"],
                    "resultados": [dict(d) for d in detalles],
                }
            )
        return resultado
