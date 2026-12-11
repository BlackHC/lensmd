"""In-memory stock keeping with an audit log."""

from __future__ import annotations


class OutOfStock(Exception):
    pass


class Stock:
    def __init__(self) -> None:
        self._levels: dict[str, int] = {}
        self._log: list[tuple[str, int, str]] = []

    def level(self, sku: str) -> int:
        return self._levels.get(sku, 0)

    @property
    def log(self) -> tuple[tuple[str, int, str], ...]:
        return tuple(self._log)

    def receive(self, sku: str, qty: int) -> None:
        if qty <= 0:
            raise ValueError("qty must be positive")
        self._apply(sku, qty, "receive")

    def reserve(self, sku: str, qty: int) -> None:
        if qty <= 0:
            raise ValueError("qty must be positive")
        if self.level(sku) < qty:
            raise OutOfStock(f"{sku}: want {qty}, have {self.level(sku)}")
        self._apply(sku, -qty, "reserve")

    def _apply(self, sku: str, delta: int, reason: str) -> None:
        self._levels[sku] = self.level(sku) + delta
        self._log.append((sku, delta, reason))
