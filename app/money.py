"""Money is whole centavos (int). Nothing here uses float."""

import re
from decimal import Decimal

MAX_CENTAVOS = 100_000_000_00  # ₱100 million: anything above is a typing mistake

# At most one minus: "-50", "-₱50", "₱-50", or "50.00-" as tills print discounts.
_AMOUNT = re.compile(
    r"""
    (?P<before>-)? \s*
    (?:₱|PHP|P(?=[\s0-9.-]))? \s*
    (?P<after>-)? \s*
    (?P<number>(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]*)?|\.[0-9]+)
    \s* (?P<end>-)?
    """,
    re.VERBOSE | re.IGNORECASE,
)


class MoneyError(ValueError):
    """The text is not an amount. The message is safe to show to the user."""


def parse_pesos(text: str | int | None) -> int:
    """'1,234.50', '₱1,234.50', 'P 20', '(50.00)' or '-50' to centavos."""
    raw = str(text if text is not None else "").strip()
    if not raw:
        raise MoneyError("Enter an amount.")
    value = raw.replace("\u2212", "-")
    in_brackets = value.startswith("(") and value.endswith(")")
    match = _AMOUNT.fullmatch(value[1:-1].strip() if in_brackets else value)
    signs = (
        [in_brackets] + [bool(match[part]) for part in ("before", "after", "end")] if match else []
    )
    if match is None or sum(signs) > 1:
        raise MoneyError(f"“{raw}” is not an amount. Write it like 1,234.50.")
    centavos = Decimal(match["number"].replace(",", "")) * 100
    if centavos != centavos.to_integral_value():
        raise MoneyError(f"“{raw}” has more than two decimal places.")
    if centavos > MAX_CENTAVOS:
        raise MoneyError(f"“{raw}” is too large. Check the number.")
    return -int(centavos) if any(signs) else int(centavos)


def format_plain(centavos: int) -> str:
    """'-1,234.50'. For form fields and spreadsheets."""
    sign = "-" if centavos < 0 else ""
    pesos, cents = divmod(abs(centavos), 100)
    return f"{sign}{pesos:,}.{cents:02d}"


def format_pesos(centavos: int, *, sign: bool = False) -> str:
    """'₱1,234.50', with whole amounts as '₱1,234'. sign=True always shows + or −."""
    pesos, cents = divmod(abs(centavos), 100)
    number = f"₱{pesos:,}" + (f".{cents:02d}" if cents else "")
    if centavos < 0:
        return f"\u2212{number}"
    return f"+{number}" if sign and centavos > 0 else number
