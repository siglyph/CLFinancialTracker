import pytest

from app.money import MoneyError, format_pesos, format_plain, parse_pesos


@pytest.mark.parametrize(
    ("text", "centavos"),
    [
        ("1234.50", 123450),
        ("1,234.50", 123450),
        ("₱1,234.50", 123450),
        ("PHP 20", 2000),
        ("P20.00", 2000),
        ("P 20", 2000),
        ("  7 ", 700),
        ("7.5", 750),
        ("7.", 700),
        (".75", 75),
        ("0", 0),
        ("-50", -5000),
        ("−50", -5000),
        ("(50.00)", -5000),
        ("50.00-", -5000),
        ("₱-50", -5000),
        ("-₱50", -5000),
        ("1234567.89", 123456789),
        # Values that go wrong in floating point.
        ("0.29", 29),
        ("1.15", 115),
        ("4.35", 435),
    ],
)
def test_reads_amounts(text, centavos):
    assert parse_pesos(text) == centavos


@pytest.mark.parametrize(
    "text",
    [
        *("", "  ", "abc", "12a", "1.234", "1,23.00", "1,2345", "--5", "-5-", "(-5)"),
        *("1e5", "nan", "inf", ".", "٣", "-", "₱", "P", "1 000", "100,000,000.01", None),
    ],
)
def test_refuses_anything_else(text):
    with pytest.raises(MoneyError):
        parse_pesos(text)


def test_writes_amounts():
    assert format_pesos(4663600) == "₱46,636"
    assert format_pesos(123450) == "₱1,234.50"
    assert format_pesos(5) == "₱0.05"
    assert format_pesos(-5000) == "−₱50"
    assert format_pesos(5000, sign=True) == "+₱50"
    assert format_pesos(0, sign=True) == "₱0"
    assert format_plain(-123405) == "-1,234.05"


def test_round_trip():
    for value in (0, 1, 99, 100, 12345, -12345, 99999999):
        assert parse_pesos(format_plain(value)) == value
