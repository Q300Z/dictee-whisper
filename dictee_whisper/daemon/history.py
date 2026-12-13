"""Historique des dictées : SQLite dans ~/.local/share/dictee-whisper/history.db."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from dictee_whisper.config import HISTORY_DB

log = logging.getLogger("dictee.history")

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,          -- ISO 8601 local
    audio_path TEXT,
    duration_s REAL NOT NULL DEFAULT 0,
    text TEXT NOT NULL,
    model TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    segments TEXT NOT NULL DEFAULT '[]',
    analysis_version INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_entries_created ON entries(created_at);
"""


@dataclass(slots=True)
class Entry:
    id: int
    created_at: str
    audio_path: str | None
    duration_s: float
    text: str
    model: str | None
    size_bytes: int
    segments: list[dict[str, object]] = field(default_factory=list)
    analysis_version: int = 0

    @property
    def dt(self) -> datetime:
        return datetime.fromisoformat(self.created_at)


class HistoryStore:
    def __init__(self, db_path: Path = HISTORY_DB) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(entries)").fetchall()}
            if "segments" not in cols:
                self._conn.execute("ALTER TABLE entries ADD COLUMN segments TEXT NOT NULL DEFAULT '[]'")
            if "analysis_version" not in cols:
                self._conn.execute("ALTER TABLE entries ADD COLUMN analysis_version INTEGER NOT NULL DEFAULT 0")
            self._conn.commit()

    def add(
        self,
        *,
        text: str,
        audio_path: str | None,
        duration_s: float,
        model: str | None,
        segments: list[dict[str, object]] | None = None,
        analysis_version: int = 0,
    ) -> Entry:
        size = Path(audio_path).stat().st_size if audio_path and Path(audio_path).exists() else 0
        seg_json = json.dumps(segments or [], ensure_ascii=False)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO entries(created_at, audio_path, duration_s, text, model, size_bytes, segments, "
                "analysis_version) VALUES(?,?,?,?,?,?,?,?)",
                (
                    datetime.now().isoformat(timespec="seconds"),
                    audio_path,
                    duration_s,
                    text,
                    model,
                    size,
                    seg_json,
                    analysis_version,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM entries WHERE id=?", (cur.lastrowid,)).fetchone()
        return _row_to_entry(row)

    def _filtres(self, *, start: datetime | None, end: datetime | None, query: str | None) -> tuple[str, list[object]]:
        """Clause WHERE + paramètres partagés par list() et count()."""
        clauses: list[str] = []
        params: list[object] = []
        if start:
            clauses.append("created_at >= ?")
            params.append(start.isoformat(timespec="seconds"))
        if end:
            clauses.append("created_at <= ?")
            params.append(end.isoformat(timespec="seconds"))
        if query:
            clauses.append("text LIKE ?")
            params.append(f"%{query}%")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def list(
        self,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        query: str | None = None,
        order: str = "desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Entry]:
        """Entrées filtrées. ``limit``/``offset`` sont poussés en SQL : une page
        ne matérialise que les lignes demandées (recherche comprise)."""
        where, params = self._filtres(start=start, end=end, query=query)
        sql = f"SELECT * FROM entries{where} ORDER BY created_at " + ("ASC" if order == "asc" else "DESC")
        if limit is not None:
            sql += " LIMIT ?"
            params.append(max(0, int(limit)))
        elif offset > 0:
            sql += " LIMIT -1"  # SQLite : OFFSET exige LIMIT (-1 = pas de limite)
        if offset > 0:
            sql += " OFFSET ?"
            params.append(int(offset))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_entry(r) for r in rows]

    def count(self, *, start: datetime | None = None, end: datetime | None = None, query: str | None = None) -> int:
        """Nombre d'entrées correspondant aux filtres, sans matérialiser les lignes."""
        where, params = self._filtres(start=start, end=end, query=query)
        with self._lock:
            row = self._conn.execute(f"SELECT COUNT(*) AS n FROM entries{where}", params).fetchone()
        return int(row["n"])

    def get(self, entry_id: int) -> Entry | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
        return _row_to_entry(row) if row else None

    def delete(self, entry_id: int) -> bool:
        """Supprime une entrée : d'abord la ligne BDD (validée), puis le fichier
        audio. L'ordre inverse laisserait, après un crash entre les deux, une
        entrée fantôme pointant vers un fichier absent ; un fichier orphelin,
        lui, est inoffensif et récupérable par une purge ultérieure."""
        with self._lock:
            row = self._conn.execute("SELECT audio_path FROM entries WHERE id=?", (entry_id,)).fetchone()
            if row is None:
                return False
            audio_path = row["audio_path"]
            self._conn.execute("DELETE FROM entries WHERE id=?", (entry_id,))
            self._conn.commit()
        if audio_path:
            try:
                Path(audio_path).unlink(missing_ok=True)
            except OSError:
                log.warning("Fichier audio orphelin après suppression de l'entrée %s : %s", entry_id, audio_path)
        return True

    def total_size(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COALESCE(SUM(size_bytes),0) AS s FROM entries").fetchone()
        return int(row["s"])

    def purge_older_than(self, cutoff_iso: str) -> int:
        """Supprime les entrées créées strictement avant ``cutoff_iso`` (ISO 8601),
        fichier audio compris. Même ordre que delete() : lignes BDD validées
        d'abord, puis fichiers (un orphelin est inoffensif, loggé). Renvoie le
        nombre d'entrées supprimées."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, audio_path FROM entries WHERE created_at < ?", (cutoff_iso,)
            ).fetchall()
            ids = [int(r["id"]) for r in rows]
            if not ids:
                return 0
            self._conn.executemany("DELETE FROM entries WHERE id=?", [(i,) for i in ids])
            self._conn.commit()
        for row in rows:
            audio = row["audio_path"]
            if audio:
                try:
                    Path(audio).unlink(missing_ok=True)
                except OSError:
                    log.warning("Fichier audio orphelin après purge : %s", audio)
        return len(ids)

    def list_pending_migration(self, target_version: int) -> list[Entry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM entries WHERE analysis_version < ? AND audio_path IS NOT NULL AND audio_path != '' "
                "ORDER BY created_at ASC",
                (target_version,),
            ).fetchall()
        return [_row_to_entry(r) for r in rows]

    def count_pending_migration(self, target_version: int) -> int:
        with self._lock:
            rows = self._conn.execute(
                "SELECT audio_path FROM entries WHERE analysis_version < ? "
                "AND audio_path IS NOT NULL AND audio_path != ''",
                (target_version,),
            ).fetchall()
        return sum(1 for r in rows if Path(r["audio_path"]).is_file())

    def update_analysis(
        self,
        entry_id: int,
        *,
        segments: list[dict[str, object]],
        analysis_version: int,
        text: str | None = None,
        model: str | None = None,
    ) -> bool:
        seg_json = json.dumps(segments, ensure_ascii=False)
        clauses = ["segments=?", "analysis_version=?"]
        params: list[object] = [seg_json, analysis_version]
        if text is not None:
            clauses.append("text=?")
            params.append(text)
        if model is not None:
            clauses.append("model=?")
            params.append(model)
        params.append(entry_id)
        sql = f"UPDATE entries SET {', '.join(clauses)} WHERE id=?"
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
        return cur.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _row_to_entry(row: sqlite3.Row) -> Entry:
    raw_seg = row["segments"] if "segments" in row.keys() else "[]"  # noqa: SIM118
    try:
        parsed = json.loads(raw_seg) if raw_seg else []
        segments = parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        segments = []
    raw_ver = row["analysis_version"] if "analysis_version" in row.keys() else 0  # noqa: SIM118
    return Entry(
        id=row["id"],
        created_at=row["created_at"],
        audio_path=row["audio_path"],
        duration_s=row["duration_s"],
        text=row["text"],
        model=row["model"],
        size_bytes=row["size_bytes"],
        segments=segments,
        analysis_version=int(raw_ver or 0),
    )
