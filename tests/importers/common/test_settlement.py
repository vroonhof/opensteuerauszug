"""Unit tests for US equity settlement date helpers."""

from datetime import date

import pytest

from opensteuerauszug.importers.common.settlement import next_business_day, settlement_date


@pytest.mark.parametrize(
    ("input_date", "expected"),
    [
        # Regular weekdays: Mon -> Tue, Thu -> Fri
        (date(2025, 12, 29), date(2025, 12, 30)),
        (date(2025, 1, 2), date(2025, 1, 3)),
        # Weekend rollovers -> Monday
        (date(2025, 12, 26), date(2025, 12, 29)),
        (date(2025, 12, 27), date(2025, 12, 29)),
        (date(2025, 12, 28), date(2025, 12, 29)),
        # NYSE holidays: New Year's Day (Jan 1 2026), Christmas (Dec 25 2025), Thanksgiving (Nov 27 2025)
        (date(2025, 12, 31), date(2026, 1, 2)),
        (date(2025, 12, 24), date(2025, 12, 26)),
        (date(2025, 11, 26), date(2025, 11, 28)),
    ],
)
def test_next_business_day_skips_weekends_and_nyse_holidays(
    input_date: date, expected: date
) -> None:
    assert next_business_day(input_date) == expected


def test_settlement_date_uses_next_business_day() -> None:
    trade_date = date(2025, 12, 31)
    assert settlement_date(trade_date) == next_business_day(trade_date)
