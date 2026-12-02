"""Strict loader for the immutable position book."""

import csv
import math
import re
from datetime import date
from pathlib import Path
from typing import TypedDict


class Position(TypedDict):
    ticker: str
    company: str
    side: str
    shares: int
    entry_date: str
    entry_price: float
    pct_of_nav: float


HEADER = ["ticker", "company", "side", "shares", "entry_date", "entry_price", "pct_of_nav"]


def load_positions(path: str | Path) -> list[Position]:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != HEADER:
            raise ValueError(f"positions header must be {','.join(HEADER)}")
        positions: list[Position] = []
        seen: set[str] = set()
        for line, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"row {line}: wrong number of columns")
            ticker = row["ticker"]
            if not re.fullmatch(r"[A-Z.]{1,6}", ticker):
                raise ValueError(f"row {line} ticker: invalid symbol")
            if ticker in seen:
                raise ValueError(f"row {line} ticker: duplicate {ticker}")
            seen.add(ticker)
            company = row["company"]
            if not company.strip():
                raise ValueError(f"row {line} company: empty")
            side = row["side"].lower()
            if side not in ("long", "short"):
                raise ValueError(f"row {line} side: expected long or short")
            shares_text = row["shares"]
            if not re.fullmatch(r"[1-9][0-9]*", shares_text):
                raise ValueError(f"row {line} shares: positive integer required")
            try:
                date.fromisoformat(row["entry_date"])
            except ValueError as exc:
                raise ValueError(f"row {line} entry_date: invalid ISO date") from exc
            numbers = {}
            for field in ("entry_price", "pct_of_nav"):
                try:
                    value = float(row[field])
                except ValueError as exc:
                    raise ValueError(f"row {line} {field}: invalid number") from exc
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f"row {line} {field}: positive finite number required")
                numbers[field] = value
            positions.append({"ticker": ticker, "company": company, "side": side,
                              "shares": int(shares_text), "entry_date": row["entry_date"],
                              "entry_price": numbers["entry_price"],
                              "pct_of_nav": numbers["pct_of_nav"]})
    if not positions:
        raise ValueError("positions: empty book")
    return positions
