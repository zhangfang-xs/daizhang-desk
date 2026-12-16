from datetime import date, datetime

import pytest

from daizhang import clock, services
from daizhang.db import make_engine, make_sessionmaker, migrate

TODAY = date(2026, 12, 10)  # 周四；12 月征期截止 12 月 15 日


@pytest.fixture(autouse=True)
def frozen_clock():
    clock.freeze(datetime(2026, 12, 10, 9, 0, 0))
    yield
    clock.freeze(None)


@pytest.fixture
def session():
    engine = make_engine(":memory:")
    migrate(engine)
    Session = make_sessionmaker(engine)
    with Session() as s:
        services.seed(s)
        s.commit()
        yield s
    engine.dispose()
