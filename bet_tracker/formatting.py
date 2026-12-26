"""Display formatting shared by the CLI and the web UI."""

from decimal import Decimal


def format_percent(value: Decimal | None) -> str:
    return "-" if value is None else f"{value:+.2f}%"


def format_profit(value: Decimal | None) -> str:
    if value is None:
        return "-"
    sign = "+" if value > 0 else "-" if value < 0 else ""
    return f"{sign}${abs(value):,.2f}"
