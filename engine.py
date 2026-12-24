"""Historical multi-symbol replay with corporate actions and learning accounts."""

from collections import defaultdict
from copy import deepcopy
from datetime import timedelta
import math
from statistics import fmean, pstdev
import time
from uuid import uuid4

from bots import add_session_result, choose_adaptive_strategy, classify_market_context, make_strategies
from database import Store
from market_data import NEW_YORK
from models import Bar, BotAccount, CorporateAction, FeedEvent, Signal, Trade


BOT_NAMES = {
    "trend": ("Learning bot 1", "Learning"),
    "bounce_back": ("Learning bot 2", "Learning"),
    "breakout": ("Learning bot 3", "Learning"),
    "adaptive": ("Learning bot 4", "Learning"),
}
BOT_LEVERAGE = {bot_id: 1.0 for bot_id in BOT_NAMES}


class SimulationEngine:
    def __init__(
        self,
        store: Store,
        bars: list[Bar],
        symbol: str | list[str] | tuple[str, ...],
        initial_cash: float = 10_000.0,
        seconds_per_session: float = 600.0,
        slippage_bps: float = 2.0,
        commission_per_order: float = 0.0,
        spread_bps: float = 2.0,
        impact_coefficient: float = 0.5,
        max_impact_bps: float = 50.0,
        fallback_opening_volume: float = 100_000.0,
        fallback_daily_volatility: float = 0.015,
        initial_history: dict[str, list[Bar]] | list[Bar] | None = None,
        initial_memory: dict[str, dict] | None = None,
        prior_opening_volumes: dict[str, list[float]] | list[float] | None = None,
        corporate_actions: list[CorporateAction] | None = None,
        learn_from_session: bool = True,
        enter_from_warmup: bool = False,
        commit_each_bar: bool = True,
    ):
        self.store = store
        requested = [symbol] if isinstance(symbol, str) else list(symbol)
        self.symbols = tuple(dict.fromkeys(item.upper() for item in requested))
        self.symbol = self.symbols[0] if self.symbols else "SPY"
        present = {bar.symbol for bar in bars}
        self.symbols = tuple(item for item in self.symbols if item in present)
        if not self.symbols:
            self.symbols = tuple(sorted(present))
        self.initial_cash = initial_cash
        self.seconds_per_session = seconds_per_session
        self.slippage_bps = max(0.0, slippage_bps)
        self.commission_per_order = max(0.0, commission_per_order)
        self.spread_bps = max(0.0, spread_bps)
        self.impact_coefficient = max(0.0, impact_coefficient)
        self.max_impact_bps = max(0.0, max_impact_bps)
        self.fallback_opening_volume = max(1.0, fallback_opening_volume)
        self.fallback_daily_volatility = max(0.0, fallback_daily_volatility)
        self.sessions = self._build_sessions(bars)
        self.session_dates = [session[0]["_date"] for session in self.sessions]
        self.strategies = make_strategies()
        self.strategy_names = {key: strategy.name for key, strategy in self.strategies.items()}
        self.run_id = str(uuid4())
        self.accounts = {
            bot_id: BotAccount(
                bot_id=bot_id, name=name, strategy_name=label, cash=initial_cash,
                max_leverage=BOT_LEVERAGE[bot_id], peak_equity=initial_cash,
                memory=deepcopy((initial_memory or {}).get(bot_id, {"strategy_results": {}})),
            )
            for bot_id, (name, label) in BOT_NAMES.items()
        }
        self.benchmark = BotAccount(
            bot_id="benchmark", name="Buy-and-hold benchmark", strategy_name="Benchmark",
            cash=initial_cash, peak_equity=initial_cash,
        )
        self.history_by_symbol: dict[str, list[Bar]] = {ticker: [] for ticker in self.symbols}
        if isinstance(initial_history, dict):
            self.history_by_symbol.update({key: list(value) for key, value in initial_history.items()})
        elif initial_history:
            self.history_by_symbol[self.symbol] = list(initial_history)
        self.history = self.history_by_symbol.get(self.symbol, [])
        if isinstance(prior_opening_volumes, dict):
            self.prior_opening_volumes = {key: list(value) for key, value in prior_opening_volumes.items()}
        elif prior_opening_volumes:
            self.prior_opening_volumes = {self.symbol: list(prior_opening_volumes)}
        else:
            self.prior_opening_volumes = {}
        self.actions_by_date: dict[str, list[CorporateAction]] = defaultdict(list)
        for action in corporate_actions or []:
            self.actions_by_date[action.ex_date].append(action)
        self.applied_action_keys: set[tuple[str, str, str]] = set()
        self.pending: dict[tuple[str, str], Signal] = {}
        self.current_session_index = 0
        self.current_bar_index = 0
        self.current_frame: dict[str, Bar] = {}
        self.current_bar: Bar | None = None
        self.last_prices: dict[str, float] = {}
        self.processed_bars: dict[str, list[Bar]] = {ticker: [] for ticker in self.symbols}
        self.bars_observed = 0
        self.invested_bars = {key: 0 for key in (*self.accounts, "benchmark")}
        self.is_playing = False
        self.is_complete = not self.sessions
        self.speed = 1.0
        self.next_step_at = 0.0
        self.bot_strategies: dict[str, str] = {}
        self.session_activity: set[str] = set()
        self.last_session_close_prices: dict[str, float] = {}
        self.session_start_equity = {key: initial_cash for key in self.accounts}
        self.session_peak_equity = dict(self.session_start_equity)
        self.session_max_drawdown = {key: 0.0 for key in self.accounts}
        self.session_market_context = "early"
        self.learn_from_session = learn_from_session
        self.enter_from_warmup = enter_from_warmup
        self.commit_each_bar = commit_each_bar
        self.benchmark_symbols_bought: set[str] = set()
        if self.sessions:
            self.current_frame = self.sessions[0][0]
            self.current_bar = self.current_frame.get(self.symbol) or next(iter(self.current_frame.values()))
            self.store.create_run(self.run_id, ",".join(self.symbols), initial_cash)
            self._add_event(self.current_bar.timestamp, "System", "run",
                            f"Simulation ready across {', '.join(self.symbols)}. Accounts share the same starting cash.")
            self._start_session()

    @staticmethod
    def _build_sessions(bars: list[Bar]) -> list[list[dict]]:
        by_date: dict[str, dict[object, dict[str, Bar]]] = defaultdict(lambda: defaultdict(dict))
        for bar in sorted(bars, key=lambda item: (item.timestamp, item.symbol)):
            day = bar.timestamp.astimezone(NEW_YORK).date().isoformat()
            by_date[day][bar.timestamp][bar.symbol] = bar
        return [
            [{**frames[stamp], "_date": day} for stamp in sorted(frames)]
            for day, frames in sorted(by_date.items())
        ]

    @property
    def day_number(self) -> int:
        return len(self.sessions) if self.is_complete else self.current_session_index + 1

    @property
    def total_days(self) -> int:
        return len(self.sessions)

    @property
    def current_session(self) -> list[dict]:
        return self.sessions[min(self.current_session_index, len(self.sessions) - 1)] if self.sessions else []

    @property
    def current_session_bars(self) -> int:
        return len(self.current_session)

    @property
    def day_progress(self) -> float:
        if self.is_complete:
            return 1.0
        return min(1.0, self.current_bar_index / max(1, len(self.current_session)))

    @property
    def simulated_time(self):
        if self.current_bar is None:
            return None
        return self.current_bar.timestamp + timedelta(minutes=1)

    def equity(self, account: BotAccount) -> float:
        return account.equity(self.last_prices)

    def start(self) -> None:
        if not self.is_complete:
            self.is_playing = True
            self.next_step_at = time.monotonic() + self._bar_interval()

    def pause(self) -> None:
        self.is_playing = False

    def set_speed(self, speed: float) -> None:
        self.speed = max(1.0, float(speed))
        if self.is_playing:
            self.next_step_at = time.monotonic() + self._bar_interval()

    def _bar_interval(self) -> float:
        return self.seconds_per_session / max(1, len(self.current_session)) / self.speed

    def advance_if_due(self) -> bool:
        if not self.is_playing or self.is_complete:
            return False
        now, advanced = time.monotonic(), False
        for _ in range(10):
            if self.is_complete or now < self.next_step_at:
                break
            interval = self._bar_interval()
            self.step_bar()
            self.next_step_at += interval
            advanced = True
        return advanced

    def step_once(self) -> bool:
        if self.is_complete:
            return False
        self.is_playing = False
        self.step_bar()
        return True

    def finish_day(self) -> None:
        if self.is_complete:
            return
        self.is_playing = False
        day = self.current_session_index
        while not self.is_complete and self.current_session_index == day:
            self.step_bar()

    def _start_session(self) -> None:
        if self.is_complete:
            return
        self.current_frame = self.current_session[0]
        self.current_bar = self.current_frame.get(self.symbol) or next(iter(self.current_frame.values()))
        self.session_start_equity = {
            key: account.equity(self.last_session_close_prices or self.last_prices)
            for key, account in self.accounts.items()
        }
        self.session_peak_equity = dict(self.session_start_equity)
        self.session_max_drawdown = {key: 0.0 for key in self.accounts}
        self.session_activity = {
            bot_id for bot_id, account in self.accounts.items()
            if any(quantity > 0 for quantity in account.positions.values())
        }
        self.session_market_context = classify_market_context(self.history)
        for index, (bot_id, account) in enumerate(self.accounts.items()):
            pending_for_bot = any(pending_bot == bot_id for pending_bot, _ in self.pending)
            if bot_id not in self.bot_strategies or (
                not any(account.positions.values()) and not pending_for_bot
            ):
                strategy_key, reason = choose_adaptive_strategy(
                    account.memory, self.strategy_names, index, context=self.session_market_context
                )
                self.bot_strategies[bot_id] = strategy_key
                account.strategy_name = f"Learning → {self.strategies[strategy_key].name}"
                account.latest_action = reason
                self._add_event(self.current_bar.timestamp, account.name, "learning",
                                f"Day {self.day_number}: {reason}.")
            if self.enter_from_warmup and self.current_session_index == 0:
                for ticker in self.symbols:
                    warmup = self.history_by_symbol.get(ticker, [])
                    signal = self.strategies[self.bot_strategies[bot_id]].decide(
                        warmup, account.positions.get(ticker, 0)
                    )
                    if signal.action == "BUY":
                        self.pending[(bot_id, ticker)] = signal
        self._add_event(self.current_bar.timestamp, "System", "day_open",
                        f"Market session {self.day_number} opened across {', '.join(self.symbols)}.")

    def step_bar(self) -> None:
        if self.is_complete:
            return
        frame = self.current_session[self.current_bar_index]
        self.current_frame = frame
        self.current_bar = frame.get(self.symbol) or next(iter(frame.values()))
        timestamp = self.current_bar.timestamp
        day = frame["_date"]
        if self.current_bar_index == 0:
            self._apply_corporate_actions(day, timestamp)

        for ticker, bar in frame.items():
            if ticker == "_date":
                continue
            self.last_prices[ticker] = bar.open
            if ticker not in self.benchmark_symbols_bought:
                self._start_benchmark(ticker, bar)
                self.benchmark_symbols_bought.add(ticker)
            for bot_id in self.accounts:
                signal = self.pending.pop((bot_id, ticker), None)
                if signal:
                    self._execute_signal(bot_id, ticker, signal, bar.open, bar.timestamp)
            self.last_prices[ticker] = bar.close
            self.processed_bars[ticker].append(bar)

        self.bars_observed += 1
        for bot_id, account in [*self.accounts.items(), ("benchmark", self.benchmark)]:
            if any(quantity > 0 for quantity in account.positions.values()):
                self.invested_bars[bot_id] += 1

        if self.current_bar_index == len(self.current_session) - 1:
            self._finish_session(day)
        self._mark_accounts(timestamp)
        self.current_bar_index += 1
        if self.current_bar_index >= len(self.current_session):
            self.current_session_index += 1
            self.current_bar_index = 0
            if self.current_session_index >= len(self.sessions):
                self.is_complete = True
                self.is_playing = False
                self.store.set_run_status(self.run_id, "complete")
            else:
                self._start_session()

    def _apply_corporate_actions(self, day: str, timestamp) -> None:
        for action in self.actions_by_date.get(day, []):
            key = (action.symbol, action.action_type, action.ex_date)
            if key in self.applied_action_keys:
                continue
            self.applied_action_keys.add(key)
            if action.action_type == "split":
                for account in [*self.accounts.values(), self.benchmark]:
                    shares = account.positions.get(action.symbol, 0.0)
                    if shares:
                        account.positions[action.symbol] = shares * action.share_multiplier
                detail = f"{action.symbol} split applied: {action.share_multiplier:g} shares per share held."
            elif action.action_type == "cash_dividend":
                for account in [*self.accounts.values(), self.benchmark]:
                    shares = account.positions.get(action.symbol, 0.0)
                    if shares:
                        account.cash += shares * action.cash_rate
                detail = f"{action.symbol} dividend credited at ${action.cash_rate:.4f} per share."
            else:
                continue
            self._add_event(timestamp, "System", "corporate_action", detail)

    def _execute_signal(self, bot_id: str, symbol: str, signal: Signal,
                        reference_price: float, timestamp) -> bool:
        account = self.accounts[bot_id]
        if account.bankrupt:
            return False
        shares = account.positions.get(symbol, 0.0)
        if signal.action == "BUY" and shares <= 0:
            equity = account.equity(self.last_prices)
            target_value = equity / max(1, len(self.symbols))
            buying_power = min(max(0.0, account.cash - self.commission_per_order), target_value)
            quantity, fill_price = self._affordable_buy(buying_power, symbol, reference_price)
            if quantity <= 0:
                account.latest_action = f"Not enough cash to buy {symbol}"
                return False
            fee = self.commission_per_order
            account.cash -= quantity * fill_price + fee
            account.positions[symbol] = quantity
            account.latest_action = f"Bought {quantity:g} {symbol} share(s)"
            self.session_activity.add(bot_id)
            self._record_trade(bot_id, symbol, "BUY", quantity, fill_price, fee, signal.reason, timestamp)
            return True
        if signal.action == "SELL" and shares > 0:
            self._execute_sell(bot_id, symbol, reference_price, timestamp, signal.reason)
            return True
        return False

    def _execute_sell(self, bot_id: str, symbol: str, reference_price: float,
                      timestamp, reason: str) -> bool:
        account = self.benchmark if bot_id == "benchmark" else self.accounts[bot_id]
        quantity = account.positions.get(symbol, 0.0)
        if quantity <= 0:
            return False
        fill_price = self._estimated_fill_price("SELL", symbol, reference_price, quantity)
        fee = self.commission_per_order
        account.cash += quantity * fill_price - fee
        account.positions[symbol] = 0.0
        account.latest_action = f"Sold {quantity:g} {symbol} share(s)"
        if bot_id in self.accounts:
            self.session_activity.add(bot_id)
        self._record_trade(bot_id, symbol, "SELL", quantity, fill_price, fee, reason, timestamp)
        return True

    def _expected_opening_volume(self, symbol: str) -> float:
        prior = self.prior_opening_volumes.get(symbol, [])[:]
        for session in self.sessions[max(0, self.current_session_index - 20):self.current_session_index]:
            first = next((frame[symbol] for frame in session if symbol in frame), None)
            if first:
                prior.append(first.volume)
        if not prior:
            return self.fallback_opening_volume
        return max(1.0, fmean(prior[-20:]))

    def _recent_daily_volatility(self, symbol: str) -> float:
        closes = [bar.close for bar in self.history_by_symbol.get(symbol, [])[-21:]]
        returns = [now / before - 1 for before, now in zip(closes, closes[1:]) if before > 0]
        if len(returns) >= 2:
            return pstdev(returns)
        if returns:
            return max(abs(returns[-1]), self.fallback_daily_volatility)
        history = self.history_by_symbol.get(symbol, [])
        if history and history[-1].close > 0:
            bar = history[-1]
            return max((bar.high - bar.low) / bar.close, self.fallback_daily_volatility)
        return self.fallback_daily_volatility

    def _market_impact_bps(self, symbol: str, quantity: float) -> float:
        if quantity <= 0 or self.impact_coefficient == 0 or self.max_impact_bps == 0:
            return 0.0
        participation = quantity / self._expected_opening_volume(symbol)
        impact = self.impact_coefficient * self._recent_daily_volatility(symbol) * 10_000 * math.sqrt(participation)
        return min(self.max_impact_bps, max(0.0, impact))

    def _estimated_fill_price(self, side: str, symbol: str, reference_price: float, quantity: float) -> float:
        costs = self.slippage_bps + self.spread_bps / 2 + self._market_impact_bps(symbol, quantity)
        direction = 1 if side.upper() == "BUY" else -1
        return reference_price * (1 + direction * costs / 10_000)

    def _affordable_buy(self, buying_power: float, symbol: str, reference_price: float) -> tuple[float, float]:
        if buying_power <= 0 or reference_price <= 0:
            return 0.0, reference_price
        quantity = math.floor(buying_power / reference_price * 1000) / 1000
        for _ in range(20):
            if quantity <= 0:
                return 0.0, reference_price
            fill = self._estimated_fill_price("BUY", symbol, reference_price, quantity)
            affordable = math.floor(buying_power / fill * 1000) / 1000
            if affordable == quantity:
                return quantity, fill
            quantity = affordable
        fill = self._estimated_fill_price("BUY", symbol, reference_price, quantity)
        while quantity > 0 and quantity * fill > buying_power:
            quantity = max(0.0, quantity - 0.001)
            fill = self._estimated_fill_price("BUY", symbol, reference_price, quantity)
        return quantity, fill

    def _record_trade(self, bot_id: str, symbol: str, side: str, quantity: float, price: float,
                      fee: float, reason: str, timestamp) -> None:
        account = self.benchmark if bot_id == "benchmark" else self.accounts[bot_id]
        self.store.save_trade(self.run_id, Trade(bot_id, account.name, timestamp, side,
                                                quantity, price, fee, reason, symbol))
        self._add_event(timestamp, account.name, "trade",
                        f"{side.title()} {quantity:g} {symbol} share(s) at ${price:,.2f} — {reason}.")

    def _mark_accounts(self, timestamp) -> None:
        for bot_id, account in [*self.accounts.items(), ("benchmark", self.benchmark)]:
            equity = account.equity(self.last_prices)
            exposure = sum(
                quantity * self.last_prices.get(symbol, 0.0)
                for symbol, quantity in account.positions.items()
            )
            if account.positions and exposure and equity <= exposure * 0.25:
                for symbol in self.symbols:
                    self._execute_sell(bot_id, symbol, self.last_prices.get(symbol, 0.0),
                                       timestamp, "Virtual margin call at 25% maintenance equity")
                equity = account.equity(self.last_prices)
            account.peak_equity = max(account.peak_equity, equity)
            drawdown = (account.peak_equity - equity) / account.peak_equity if account.peak_equity else 0.0
            account.max_drawdown = max(account.max_drawdown, drawdown)
            if bot_id != "benchmark":
                self.session_peak_equity[bot_id] = max(self.session_peak_equity[bot_id], equity)
                session_peak = self.session_peak_equity[bot_id]
                session_dd = (session_peak - equity) / session_peak if session_peak else 0.0
                self.session_max_drawdown[bot_id] = max(self.session_max_drawdown[bot_id], session_dd)
            account.bankrupt = equity <= 0.01
            self.store.save_snapshot(self.run_id, bot_id, timestamp, self.day_number,
                                     account.cash, account.shares, equity, drawdown, account.positions)
            if bot_id != "benchmark":
                self.store.save_bot_state(self.run_id, account)
        if self.commit_each_bar:
            self.store.connection.commit()

    def _start_benchmark(self, symbol: str, bar: Bar) -> None:
        fee = self.commission_per_order
        target = self.initial_cash / max(1, len(self.symbols))
        buying_power = min(max(0.0, self.benchmark.cash - fee), target)
        quantity, fill = self._affordable_buy(buying_power, symbol, bar.open)
        if quantity <= 0:
            return
        self.benchmark.cash -= quantity * fill + fee
        self.benchmark.positions[symbol] = quantity
        self.store.save_trade(self.run_id, Trade(
            "benchmark", self.benchmark.name, bar.timestamp, "BUY", quantity, fill,
            fee, "Equal-weight buy-and-hold benchmark", symbol,
        ))
        self._add_event(bar.timestamp, self.benchmark.name, "benchmark",
                        f"Bought {quantity:g} {symbol} for the equal-weight benchmark.")

    def _finish_session(self, day: str) -> None:
        daily_bars: dict[str, Bar] = {}
        for symbol in self.symbols:
            day_bars = [frame[symbol] for frame in self.current_session if symbol in frame]
            if not day_bars:
                continue
            first, last = day_bars[0], day_bars[-1]
            daily = Bar(symbol, last.timestamp, first.open, max(bar.high for bar in day_bars),
                        min(bar.low for bar in day_bars), last.close,
                        sum(bar.volume for bar in day_bars))
            daily_bars[symbol] = daily
            self.history_by_symbol.setdefault(symbol, []).append(daily)
        self.history = self.history_by_symbol.get(self.symbol, [])

        for bot_id, account in self.accounts.items():
            end_equity = account.equity(self.last_prices)
            start_equity = self.session_start_equity[bot_id]
            self.store.save_daily_result(
                self.run_id, self.day_number, day, bot_id, account.strategy_name,
                start_equity, end_equity,
            )
            for symbol in daily_bars:
                strategy_key = self.bot_strategies[bot_id]
                signal = self.strategies[strategy_key].decide(
                    self.history_by_symbol[symbol], account.positions.get(symbol, 0.0)
                )
                if signal.action in {"BUY", "SELL"}:
                    self.pending[(bot_id, symbol)] = signal
                    account.latest_action = f"{signal.action} {symbol}: {signal.reason}"
            strategy_key = self.bot_strategies[bot_id]
            if self.learn_from_session and (bot_id in self.session_activity or strategy_key == "cash"):
                # Portfolio return and total portfolio drawdown are the learner's common score.
                return_pct = (end_equity / start_equity - 1) * 100 if start_equity else -100.0
                self.accounts[bot_id].memory = add_session_result(
                    account.memory, strategy_key, return_pct,
                    self.session_max_drawdown[bot_id] * 100,
                    context=self.session_market_context,
                )
        self.last_session_close_prices = dict(self.last_prices)
        self._add_event(next(iter(daily_bars.values())).timestamp if daily_bars else self.current_bar.timestamp,
                        "System", "day_close", f"Market session {self.day_number} closed across {len(daily_bars)} assets.")

    def _add_event(self, timestamp, bot_name: str, category: str, message: str) -> None:
        self.store.save_event(self.run_id, FeedEvent(timestamp, self.day_number, bot_name, category, message))
