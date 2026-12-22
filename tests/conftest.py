"""Offline tests: no network, a throw-away SQLite database."""
import os
import pathlib
import random
import sys
import datetime as dt
import tempfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["DATABASE_URL"] = ""
os.chdir(tempfile.mkdtemp())


@pytest.fixture()
def factory():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from models import Base
    e = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(e)
    return sessionmaker(bind=e)


@pytest.fixture(scope="session")
def market():
    """90 made-up sessions of 1-minute candles: (days, {day: candles}, {day: context})."""
    import breakout
    import config
    rng, out, d, p = random.Random(7), {}, dt.date(2026, 8, 3), 25000.0
    while len(out) < 90:
        if config.is_trading_day(d):
            p += rng.gauss(0, 60)
            drift, c = rng.gauss(0, .35), []
            for i in range(375):
                o = p
                a = p + rng.gauss(drift / 2, 5)
                p = a + rng.gauss(drift / 2, 5)
                c.append((33300 + i * 60, o, max(o, a, p), min(o, a, p), p))
            out[d] = c
        d += dt.timedelta(1)
    days = sorted(out)
    rows = [(k, max(x[2] for x in out[k]), min(x[3] for x in out[k]), out[k][-1][4]) for k in days]
    return days, out, breakout.build_contexts(rows, days[-1] + dt.timedelta(1))
