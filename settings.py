# free signals: https://194-242-56-10.sslip.io/m/gh
"""Project settings loaded from environment variables or a local .env file."""

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv


ROOT_DIR = Path(__file__).resolve().parent
DATA_DIR = ROOT_DIR / "data"
DATABASE_PATH = DATA_DIR / "market_arena.sqlite3"


@dataclass(frozen=True)
class Settings:
    alpaca_api_key: str
    alpaca_secret_key: str
    symbol: str
    initial_cash: float
    sessions_to_load: int
    seconds_per_session: float = 600.0
    slippage_bps: float = 2.0
    commission_per_order: float = 0.0
    spread_bps: float = 2.0
    impact_coefficient: float = 0.5
    max_impact_bps: float = 50.0
    fallback_opening_volume: float = 100_000.0
    fallback_daily_volatility: float = 0.015
    symbols: tuple[str, ...] = ("SPY", "QQQ", "IWM")
    market_data_feed: str = "sip"

    @property
    def has_market_data_credentials(self) -> bool:
        return bool(self.alpaca_api_key and self.alpaca_secret_key)


def load_settings() -> Settings:
    load_dotenv(ROOT_DIR / ".env")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    primary_symbol = os.getenv("SIM_SYMBOL", "SPY").strip().upper() or "SPY"
    requested_symbols = os.getenv("SIM_SYMBOLS", "SPY,QQQ,IWM")
    symbols = tuple(dict.fromkeys(
        symbol.strip().upper()
        for symbol in requested_symbols.split(",")
        if symbol.strip()
    ))
    if primary_symbol not in symbols:
        symbols = (primary_symbol, *symbols)
    market_data_feed = os.getenv("SIM_DATA_FEED", "sip").strip().lower() or "sip"
    if market_data_feed not in {"iex", "sip"}:
        raise ValueError("SIM_DATA_FEED must be either 'iex' or 'sip'.")
    return Settings(
        alpaca_api_key=os.getenv("ALPACA_API_KEY", "").strip(),
        alpaca_secret_key=os.getenv("ALPACA_SECRET_KEY", "").strip(),
        symbol=primary_symbol,
        initial_cash=float(os.getenv("SIM_INITIAL_CASH", "10000")),
        sessions_to_load=max(1, int(os.getenv("SIM_DAYS", "120"))),
        slippage_bps=max(0.0, float(os.getenv("SIM_BASE_SLIPPAGE_BPS", "2"))),
        commission_per_order=max(0.0, float(os.getenv("SIM_COMMISSION_PER_ORDER", "0"))),
        spread_bps=max(0.0, float(os.getenv("SIM_ESTIMATED_FULL_SPREAD_BPS", "2"))),
        impact_coefficient=max(0.0, float(os.getenv("SIM_IMPACT_COEFFICIENT", "0.5"))),
        max_impact_bps=max(0.0, float(os.getenv("SIM_MAX_IMPACT_BPS", "50"))),
        fallback_opening_volume=max(1.0, float(os.getenv("SIM_FALLBACK_OPENING_VOLUME", "100000"))),
        fallback_daily_volatility=max(0.0, float(os.getenv("SIM_FALLBACK_DAILY_VOLATILITY", "0.015"))),
        symbols=symbols,
        market_data_feed=market_data_feed,
    )
