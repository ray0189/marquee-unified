"""Upgrade-and-rollback check of the database schema, against a scratch copy of a database.

Run each phase from inside an api/ folder, so `app` is the version under test:

  cd <production api>  && python migration_check.py seed               # only for a synthetic database
  cd <any api>         && python migration_check.py snapshot before.json
  cd <unified api>     && python migration_check.py migrate              # unified init_db, twice
  cd <any api>         && python migration_check.py verify before.json   # every original row unchanged
  cd <production api>  && python migration_check.py rollback before.json # production code still runs on it

DATABASE_URL must point at the scratch copy (never production). For a real copy, restore a pg_dump into a
scratch Postgres and skip `seed`. Only row counts and hashes are printed, never values.
"""
import asyncio
import hashlib
import json
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("SESSION_SECRET", "migration-check-" + "0" * 32)

ORIGINAL_TABLES = ["links", "history", "settings", "devices"]


def _url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        sys.exit("DATABASE_URL is not set (point it at a scratch copy)")
    return url


async def _snapshot() -> dict:
    from sqlalchemy import inspect, text
    from sqlalchemy.ext.asyncio import create_async_engine

    eng = create_async_engine(_url())
    out = {}
    async with eng.connect() as conn:
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        for t in ORIGINAL_TABLES:
            if t not in tables:
                sys.exit(f"table {t} is missing")
            cols = sorted(c["name"] for c in await conn.run_sync(lambda c, t=t: inspect(c).get_columns(t)))
            rows = (await conn.execute(text(f"SELECT {', '.join(cols)} FROM {t}"))).all()
            digests = sorted(hashlib.sha256(repr([str(v) for v in r]).encode()).hexdigest() for r in rows)
            out[t] = {"columns": cols, "count": len(rows), "hash": hashlib.sha256("".join(digests).encode()).hexdigest()}
    await eng.dispose()
    return out


async def _snapshot_cols(cols_by_table: dict) -> dict:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    eng = create_async_engine(_url())
    out = {}
    async with eng.connect() as conn:
        for t, cols in cols_by_table.items():
            rows = (await conn.execute(text(f"SELECT {', '.join(cols)} FROM {t}"))).all()
            digests = sorted(hashlib.sha256(repr([str(v) for v in r]).encode()).hexdigest() for r in rows)
            out[t] = {"columns": cols, "count": len(rows), "hash": hashlib.sha256("".join(digests).encode()).hexdigest()}
    await eng.dispose()
    return out


async def seed() -> None:
    from datetime import datetime, timezone

    from app import models
    from app.db import SessionLocal, init_db

    await init_db()
    now = datetime.now(timezone.utc)
    async with SessionLocal() as s:
        for i in range(1, 4):
            s.add(models.Link(id=i, label=f"link {i}", token_hash=hashlib.sha256(f"t{i}".encode()).hexdigest(),
                              token_enc=f"enc{i}", play_count=i, last_seen_at=now))
            s.add(models.Device(link_id=i, session_hash=hashlib.sha256(f"s{i}".encode()).hexdigest(),
                                user_agent="check", ip="127.0.0.1", last_seen_at=now))
            s.add(models.History(link_id=i, media_type="movie", tmdb_id=100 + i, position=12.5 * i, duration=6000,
                                 title=f"title {i}"))
        s.add(models.Device(link_id=1, session_hash=hashlib.sha256(b"revoked").hexdigest(), revoked_at=now))
        s.add(models.Setting(key="admin_password_hash", value="hash-placeholder"))
        s.add(models.Setting(key="torbox_api_key", value="encrypted-placeholder"))
        await s.commit()
    print("seeded")


async def migrate() -> None:
    from app.db import init_db

    await init_db()
    await init_db()  # must be idempotent: every API worker and the worker process run it on start
    print("migrated (init_db ran twice)")


async def verify(path: str) -> None:
    before = json.load(open(path))
    now = await _snapshot_cols({t: v["columns"] for t, v in before.items()})
    bad = [t for t in before if before[t]["count"] != now[t]["count"] or before[t]["hash"] != now[t]["hash"]]
    for t in before:
        print(f"{t}: {now[t]['count']} rows, {'unchanged' if t not in bad else 'CHANGED'}")
    if bad:
        sys.exit(f"original data changed in: {', '.join(bad)}")


async def rollback(path: str) -> None:
    from sqlalchemy import func, select

    from app import models
    from app.db import SessionLocal, init_db

    await init_db()  # what production does on start
    async with SessionLocal() as s:
        for name in ("Link", "Device", "History", "Setting"):
            m = getattr(models, name)
            list((await s.execute(select(m))).scalars())  # every row loads through production's models
            print(f"production reads {name}: {await s.scalar(select(func.count()).select_from(m))} rows")
    await verify(path)
    print("rollback ok: production code runs on the migrated database")


def main() -> None:
    phase, *args = sys.argv[1:] or ["?"]
    if phase == "snapshot":
        snap = asyncio.run(_snapshot())
        json.dump(snap, open(args[0], "w"))
        print({t: v["count"] for t, v in snap.items()})
    elif phase in ("seed", "migrate"):
        asyncio.run(globals()[phase]())
    elif phase in ("verify", "rollback"):
        asyncio.run(globals()[phase](args[0]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
