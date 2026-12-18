"""Decision-time inputs, independent of subsequent edits to the season.

Only source tables, including prior alerts needed for repeat-call warnings, are
copied. No database files, executable SQL, pickle or recursive copies of runs.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import datetime

from lockin import __version__, clock
from lockin.core.projections import ProjectionParams
from lockin.store import db

TABLES = (
    "league_settings",
    "db_identity",
    "rosters",
    "players",
    "nba_schedule",
    "game_links",
    "box_scores",
    "status_captures",
    "player_status_events",
    "weekly_matchups",
    "weekly_matchup_teams",
    "lock_ledger",
    "start_confirmations",
    "ingest_runs",
    "ingest_stats_fetches",
    "ingest_log",
    "digest_runs",
    "recommendations",
)


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(report) -> str:
    """Include every decision, warning, standing rule and forecast."""
    omitted = {"run_id", "frozen", "shadow", "shadow_error"}
    if report.decision_state is None:
        omitted.add("decision_state")
    body = {f.name: getattr(report, f.name) for f in fields(report) if f.name not in omitted}
    return checksum(json.dumps(body, default=asdict, sort_keys=True).encode())


@dataclass
class Snapshot:
    manifest: str
    chunks: dict[str, bytes]

    def save(self, conn, report):
        conn.executemany("INSERT OR IGNORE INTO decision_chunks VALUES (?,?)", self.chunks.items())
        conn.execute(
            "INSERT INTO decision_inputs VALUES (?,?,?,?)",
            (report.run_id, self.manifest, checksum(self.manifest.encode()), fingerprint(report)),
        )


def capture(conn, season, params, **args) -> Snapshot:
    """Called inside the digest's read transaction, before persisting any output."""
    now = args["now"]
    args["now"] = now.isoformat() if now else None
    chunks = {}
    tables = {}
    for table in TABLES:
        # The raw API blobs are never used by the decision engine. The typed
        # columns, including the observed player team and positions, are.
        columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        if not columns:
            continue
        source = ",".join("''" if c == "raw_stats" else f'"{c}"' for c in columns)
        cursor = conn.execute(f"SELECT {source} FROM {table} ORDER BY rowid")
        ids = []
        while rows := cursor.fetchmany(256):
            data = json.dumps([tuple(r) for r in rows], separators=(",", ":")).encode()
            key = checksum(data)
            ids.append(key)
            chunks[key] = zlib.compress(data, level=3)
        tables[table] = [columns, ids]
    info = dict(
        format=1,
        season=season,
        version=__version__,
        timezone=clock.zone().key,
        params=asdict(params),
        args=args,
        tables=tables,
    )
    return Snapshot(json.dumps(info, sort_keys=True), chunks)


@contextmanager
def restore(conn: sqlite3.Connection, run_id: str):
    row = conn.execute(
        "SELECT manifest,checksum,output_hash FROM decision_inputs WHERE run_id=?", (run_id,)
    ).fetchone()
    if not row:
        raise ValueError("No frozen inputs for this run. Older runs support only --date.")
    if checksum(row[0].encode()) != row[1]:
        raise ValueError("Damaged input manifest")
    info = json.loads(row[0])
    if info["format"] != 1 or info["timezone"] != clock.zone().key:
        raise ValueError("Replay requires the recorded format and LOCKIN_TZ=" + info["timezone"])
    memory = sqlite3.connect(":memory:")
    memory.row_factory = sqlite3.Row
    try:
        db.apply_schema(memory)
        tables = info.pop("tables")
        for name in TABLES:
            if name not in tables:
                continue
            columns, ids = tables[name]
            if set(columns) - {r[1] for r in memory.execute(f"PRAGMA table_info({name})")}:
                raise ValueError("Unsupported frozen schema")
            sql = (
                f"INSERT INTO {name} ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})"
            )
            for key in ids:
                blob = conn.execute(
                    "SELECT payload FROM decision_chunks WHERE digest=?", (key,)
                ).fetchone()
                if blob is None:
                    raise ValueError("Missing decision input " + key)
                try:
                    data = zlib.decompress(blob[0])
                except zlib.error as exc:
                    raise ValueError("Unreadable decision input " + key) from exc
                if checksum(data) != key:
                    raise ValueError("Damaged decision input " + key)
                memory.executemany(sql, json.loads(data))
        args = info["args"]
        args.setdefault("engine_version", info["version"])
        if args["now"]:
            args["now"] = datetime.fromisoformat(args["now"])
        info["params"]["minutes_buckets"] = tuple(info["params"]["minutes_buckets"])
        params = ProjectionParams(**info["params"])
        yield memory, info["season"], params, args, row[2]
    finally:
        memory.close()


def replay(conn, run_id):
    from lockin import digest

    with restore(conn, run_id) as (memory, season, params, args, expected):
        if args.pop("early", False):
            report = digest.morning(memory, season, params=params, **args)
        else:
            ctx = digest.load_context(memory, season, params=params)
            report = digest.build(ctx, freeze=False, **args)
            if report.note:
                report.retrospective = not args["live"]
        if fingerprint(report) != expected:
            raise ValueError("Reproduction failed. Check the recorded engine version and inputs.")
        report.frozen = None
        report.run_id = run_id
        report.retrospective = True
        return report
