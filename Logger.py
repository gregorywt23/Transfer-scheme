# db_logger.py
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional, Iterable


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class DBConfig:
    path: str = "sim.db"


def init_db(cfg: DBConfig) -> None:
    with sqlite3.connect(cfg.path) as con:
        cur = con.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS meter_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                voltage INTEGER NOT NULL,
                current INTEGER NOT NULL,
                pq_bad INTEGER NOT NULL,
                s1_status TEXT NOT NULL,
                s2_status TEXT NOT NULL,
                cb1 TEXT NOT NULL,
                cb2 TEXT NOT NULL,
                generator_running INTEGER NOT NULL,
                meter_comm_ok INTEGER NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                event_type TEXT NOT NULL,
                details TEXT
            )
        """)
        cur.execute("""CREATE INDEX IF NOT EXISTS idx_meter_ts ON meter_samples(ts)""")
        cur.execute("""CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)""")
        con.commit()


def insert_meter_sample(cfg: DBConfig, state: Any) -> None:
    """
    'state' can be your Pydantic SystemState. We only read attributes.
    """
    with sqlite3.connect(cfg.path) as con:
        con.execute("""
            INSERT INTO meter_samples (
              ts, voltage, current, pq_bad, s1_status, s2_status, cb1, cb2,
              generator_running, meter_comm_ok
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            utc_now_iso(),
            int(state.Voltage),
            int(state.Current),
            1 if bool(getattr(state, "pq_bad", False)) else 0,
            str(state.s1_status),
            str(state.s2_status),
            str(state.cb1),
            str(state.cb2),
            1 if bool(state.generator_running) else 0,
            1 if bool(getattr(state, "meter_comm_ok", False)) else 0,
        ))
        con.commit()


def insert_event(cfg: DBConfig, event_type: str, details: Optional[dict] = None) -> None:
    with sqlite3.connect(cfg.path) as con:
        con.execute("""
            INSERT INTO events (ts, event_type, details)
            VALUES (?, ?, ?)
        """, (utc_now_iso(), event_type, json.dumps(details or {})))
        con.commit()


def get_recent_events(cfg: DBConfig, limit: int = 50) -> list[dict]:
    with sqlite3.connect(cfg.path) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute("""
            SELECT ts, event_type, details
            FROM events
            ORDER BY id DESC
            LIMIT ?
        """, (limit,)).fetchall()
    out = []
    for r in rows:
        out.append({
            "ts": r["ts"],
            "event_type": r["event_type"],
            "details": json.loads(r["details"] or "{}"),
        })
    return out

def get_events_after_id(cfg: DBConfig, after_id: int = 0, limit: int = 200) -> list[dict]:
    with sqlite3.connect(cfg.path) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute("""
            SELECT id, ts, event_type, details
            FROM events
            WHERE id > ?
            ORDER BY id ASC
            LIMIT ?
        """, (after_id, limit)).fetchall()

    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "ts": r["ts"],
            "event_type": r["event_type"],
            "details": json.loads(r["details"] or "{}"),
        })
    return out
