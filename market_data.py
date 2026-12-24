# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Alpaca historical market-data adapter and regular-session filtering."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import math
import random
from zoneinfo import ZoneInfo
from requests import Session

from models import Bar, CorporateAction


NEW_YORK = ZoneInfo("America/New_York")
REQUEST_TIMEOUT = (5, 30)


class AlpacaTimeoutSession(Session):
    """Give every Alpaca SDK HTTP request finite connect and response timeouts."""

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        return super().request(method, url, **kwargs)


def latest_completed_session_date(now: datetime | None = None) -> date:
    """Return the latest weekday whose regular 09:30–16:00 ET session has closed."""
    local_now = (now or datetime.now(timezone.utc)).astimezone(NEW_YORK)
    candidate = local_now.date()
    if candidate.weekday() < 5 and local_now.time().replace(tzinfo=None) < time(16, 0):
        candidate -= timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate -= timedelta(days=1)
    return candidate


def fetch_recent_bars(
    symbol: str | list[str] | tuple[str, ...],
    api_key: str,
    secret_key: str,
    sessions: int,
    feed: str = "sip",
) -> list[Bar]:
    """Fetch one-minute bars for one or more symbols and retain regular sessions."""
    from alpaca.data.enums import DataFeed
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame

    end_date = latest_completed_session_date()
    end = datetime.combine(end_date, time(16, 0), NEW_YORK).astimezone(timezone.utc)
    # Allow extra calendar days for weekends and market holidays.
    start = end - timedelta(days=max(45, int(sessions * 1.4) + 14))
    symbols = [symbol] if isinstance(symbol, str) else list(symbol)
    symbols = list(dict.fromkeys(item.strip().upper() for item in symbols if item.strip()))
    if not symbols:
        return []
    selected_feed = DataFeed(feed.strip().lower())

    def fetch_symbol_bars(ticker: str):
        client = StockHistoricalDataClient(api_key, secret_key)
        client._session = AlpacaTimeoutSession()
        request = StockBarsRequest(
            symbol_or_symbols=ticker,
            timeframe=TimeFrame.Minute,
            start=start,
            end=end,
            feed=selected_feed,
        )
        response = client.get_stock_bars(request)
        return response.data.get(ticker, [])

    # Fetch symbols separately so Alpaca pagination can't truncate the combined result.
    with ThreadPoolExecutor(max_workers=min(4, len(symbols)), thread_name_prefix="alpaca-bars") as pool:
        futures = {ticker: pool.submit(fetch_symbol_bars, ticker) for ticker in symbols}
        raw_bars_by_symbol = {ticker: future.result() for ticker, future in futures.items()}

    by_symbol: dict[str, dict[object, list[Bar]]] = {}
    for ticker in symbols:
        by_session: dict[object, list[Bar]] = defaultdict(list)
        for raw in raw_bars_by_symbol[ticker]:
            timestamp = raw.timestamp
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            local_time = timestamp.astimezone(NEW_YORK)
            if not (time(9, 30) <= local_time.time().replace(tzinfo=None) < time(16, 0)):
                continue
            by_session[local_time.date()].append(
                Bar(
                    symbol=ticker,
                    timestamp=timestamp.astimezone(timezone.utc),
                    open=float(raw.open), high=float(raw.high), low=float(raw.low),
                    close=float(raw.close), volume=float(raw.volume),
                )
            )
        by_symbol[ticker] = by_session

    dates_by_symbol = {
        ticker: set(by_session)
        for ticker, by_session in by_symbol.items()
    }
    common_dates = set.intersection(*(dates for dates in dates_by_symbol.values())) if dates_by_symbol else set()
    if len(common_dates) < sessions:
        raise ValueError(
            "The data provider did not return enough shared sessions for every selected symbol. "
            "Load fewer sessions or check symbol/feed access."
        )
    selected_dates = sorted(common_dates)[-sessions:]
    return [
        bar
        for session_date in selected_dates
        for ticker in symbols
        for bar in sorted(by_symbol[ticker].get(session_date, []), key=lambda item: item.timestamp)
    ]


def fetch_recent_corporate_actions(
    symbols: list[str] | tuple[str, ...],
    api_key: str,
    secret_key: str,
    bars: list[Bar],
) -> list[CorporateAction]:
    """Fetch raw-price split and cash-dividend events for the replay date range."""
    if not bars:
        return []
    from alpaca.data.enums import CorporateActionsType
    from alpaca.data.historical.corporate_actions import CorporateActionsClient
    from alpaca.data.requests import CorporateActionsRequest

    client = CorporateActionsClient(api_key, secret_key)
    client._session = AlpacaTimeoutSession()
    request = CorporateActionsRequest(
        symbols=list(symbols),
        types=[
            CorporateActionsType.FORWARD_SPLIT,
            CorporateActionsType.REVERSE_SPLIT,
            CorporateActionsType.CASH_DIVIDEND,
        ],
        start=min(bar.timestamp.astimezone(NEW_YORK).date() for bar in bars),
        end=max(bar.timestamp.astimezone(NEW_YORK).date() for bar in bars),
        limit=1000,
    )
    response = client.get_corporate_actions(request)
    actions: list[CorporateAction] = []
    for action_type, entries in response.data.items():
        for item in entries:
            ex_date = getattr(item, "ex_date", None)
            if ex_date is None:
                continue
            if action_type == "cash_dividends":
                actions.append(CorporateAction(
                    item.symbol, "cash_dividend", ex_date.isoformat(), cash_rate=float(item.rate)
                ))
            elif action_type in {"forward_splits", "reverse_splits"}:
                old_rate = float(item.old_rate)
                if old_rate <= 0:
                    continue
                actions.append(CorporateAction(
                    item.symbol, "split", ex_date.isoformat(),
                    share_multiplier=float(item.new_rate) / old_rate,
                ))
    return sorted(actions, key=lambda action: (action.ex_date, action.symbol, action.action_type))


def group_sessions(bars: list[Bar]) -> list[list[Bar]]:
    """Group bars by their New York market date, preserving chronological order."""
    sessions: dict[object, list[Bar]] = defaultdict(list)
    for bar in sorted(bars, key=lambda item: item.timestamp):
        sessions[bar.timestamp.astimezone(NEW_YORK).date()].append(bar)
    return [sessions[day] for day in sorted(sessions)]


def generate_demo_bars(symbol: str | list[str] | tuple[str, ...], sessions: int = 5, seed: int = 2026) -> list[Bar]:
    """Create deterministic, clearly synthetic intraday bars for an offline demo."""
    rng = random.Random(seed)
    today = datetime.now(NEW_YORK).date()
    dates: list[date] = []
    candidate = today - timedelta(days=1)
    while len(dates) < max(1, sessions):
        if candidate.weekday() < 5:
            dates.append(candidate)
        candidate -= timedelta(days=1)
    dates.reverse()

    bars: list[Bar] = []
    symbols = [symbol] if isinstance(symbol, str) else list(symbol)
    starting_prices = {ticker: base for ticker, base in zip(symbols, (500.0, 450.0, 220.0, 100.0))}
    for day_index, session_date in enumerate(dates):
        # A different gentle regime each session gives strategies something to compare.
        regime = (0.00012, -0.00008, 0.00018, -0.00012, 0.00005)[day_index % 5]
        for ticker_index, ticker in enumerate(symbols):
            price = starting_prices[ticker]
            for minute in range(390):
                timestamp = datetime.combine(session_date, time(9, 30), NEW_YORK) + timedelta(minutes=minute)
                open_price = price
                intraday_wave = math.sin(minute / 37 + day_index + ticker_index) * 0.00012
                change = regime + intraday_wave + rng.gauss(0, 0.00075)
                close = max(5.0, open_price * (1 + change))
                high = max(open_price, close) * (1 + rng.random() * 0.00045)
                low = min(open_price, close) * (1 - rng.random() * 0.00045)
                volume = float(rng.randint(2_000, 30_000))
                bars.append(Bar(ticker, timestamp.astimezone(timezone.utc), open_price, high, low, close, volume))
                price = close
            starting_prices[ticker] = price
    return bars
