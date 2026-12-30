"""Money is always whole cents plus a currency code. Never floats."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCIES = ("USD", "CAD")


class OfficeError(Exception):
    """A request the back office refuses. The message is safe to show to agents and people."""


def cents(amount) -> int:
    """Turn 1850, 1850.5 or "1850.50" into cents, refusing anything that is not a real amount."""
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        raise OfficeError(f"{amount!r} is not an amount of money") from None
    if not value.is_finite() or value < 0:
        raise OfficeError(f"{amount!r} is not a valid amount of money")
    scaled = value * 100
    if scaled != scaled.to_integral_value():
        raise OfficeError(f"{amount!r} has fractions of a cent")
    return int(scaled)


def currency(code: str) -> str:
    if code not in CURRENCIES:
        raise OfficeError(f"Currency must be USD or CAD, not {code!r}")
    return code


def show(amount_cents: int, code: str) -> str:
    sign = "-" if amount_cents < 0 else ""
    return f"{sign}{abs(amount_cents) // 100:,}.{abs(amount_cents) % 100:02d} {code}"


def scale(amount_cents: int, factor: Decimal) -> int:
    return int((Decimal(amount_cents) * factor).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def convert(amount_cents: int, source: str, target: str, usd_cad) -> int:
    """usd_cad is how many Canadian dollars one US dollar buys."""
    if source == target:
        return amount_cents
    if not usd_cad or Decimal(str(usd_cad)) <= 0:
        raise OfficeError("This mixes USD and CAD, and no exchange rate is set (usd_cad in firm.json)")
    rate = Decimal(str(usd_cad))
    return scale(amount_cents, rate if source == "USD" else 1 / rate)
