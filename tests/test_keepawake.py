import datetime as dt

import keepawake
from config import IST


def at(*a):
    return keepawake.needed(dt.datetime(*a, tzinfo=IST))


def test_awake_on_market_days_and_nights_between():
    assert at(2027, 1, 1, 9, 15) and at(2027, 1, 1, 16, 29)      # Friday session
    assert at(2027, 1, 4, 23, 0) and at(2027, 1, 5, 3, 0)        # Monday night to Tuesday


def test_rests_over_the_weekend_until_sunday_evening():
    assert not at(2027, 1, 1, 16, 30) and not at(2027, 1, 2, 12, 0) and not at(2027, 1, 3, 17, 59)
    assert at(2027, 1, 3, 18, 0) and at(2027, 1, 4, 8, 0)


def test_holiday():
    assert not at(2027, 1, 25, 17, 0) and not at(2027, 1, 26, 10, 0)   # 26 January: closed
    assert at(2027, 1, 26, 18, 0)


def test_off_outside_render(monkeypatch):
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    assert keepawake.start() is False
