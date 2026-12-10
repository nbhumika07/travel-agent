"""Indicative exchange rates (fixed, not live) used to show every estimate in the traveller's currency."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

RATES_AS_OF = "2026-09-01"
RATES_NOTE = f"Currency conversion uses fixed indicative rates (as of {RATES_AS_OF}), not live rates."

# Indian rupees per one unit of each currency. NPR and BTN follow their fixed INR pegs.
INR_PER_UNIT: dict[str, Decimal] = {
    code: Decimal(rate) for code, rate in {
        "INR": "1", "USD": "84.00", "EUR": "91.00", "GBP": "107.00", "AED": "22.87", "SGD": "62.50",
        "THB": "2.35", "LKR": "0.28", "NPR": "0.625", "BTN": "1", "MVR": "5.45", "JPY": "0.56",
        "KRW": "0.062", "KWD": "273.00", "BHD": "223.00", "AUD": "55.50", "CAD": "61.50",
        "CHF": "95.00", "MYR": "18.00", "IDR": "0.0052", "VND": "0.0033", "CNY": "11.60",
        "QAR": "23.05", "SAR": "22.40", "NZD": "50.50",
    }.items()
}

SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "SGD": "S$", "AED": "AED "}


def supported(code: str) -> bool:
    return code in INR_PER_UNIT


def convert(amount: float | Decimal, source: str, target: str) -> Decimal:
    value = Decimal(str(amount))
    if source != target:
        value = value * INR_PER_UNIT[source] / INR_PER_UNIT[target]
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def from_inr(amount_inr: float | Decimal, target: str) -> Decimal:
    return convert(amount_inr, "INR", target)
