"""Small data objects shared by the simulator, data loader, and interface."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class Bar:
    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class Signal:
    action: str = "HOLD"
    reason: str = "No signal"


@dataclass
class BotAccount:
    bot_id: str
    name: str
    strategy_name: str
    cash: float
    max_leverage: float = 1.0
    positions: dict[str, float] = field(default_factory=dict)
    peak_equity: float = 0.0
    max_drawdown: float = 0.0
    bankrupt: bool = False
    latest_action: str = "Waiting for market data"
    memory: dict[str, Any] = field(default_factory=dict)

    @property
    def shares(self) -> float:
        """Total shares across symbols, retained for compact legacy summaries."""
        return sum(self.positions.values())

    def equity(self, prices: dict[str, float] | float) -> float:
        if isinstance(prices, (int, float)):
            if len(self.positions) == 1:
                prices = {next(iter(self.positions)): float(prices)}
            else:
                prices = {symbol: float(prices) for symbol in self.positions}
        return self.cash + sum(
            quantity * prices.get(symbol, 0.0)
            for symbol, quantity in self.positions.items()
        )


@dataclass(frozen=True)
class Trade:
    bot_id: str
    bot_name: str
    timestamp: datetime
    side: str
    quantity: int
    price: float
    fee: float
    reason: str
    symbol: str = ""


@dataclass(frozen=True)
class CorporateAction:
    symbol: str
    action_type: str
    ex_date: str
    cash_rate: float = 0.0
    share_multiplier: float = 1.0


@dataclass(frozen=True)
class FeedEvent:
    timestamp: datetime
    day_number: int
    bot_name: str
    category: str
    message: str
