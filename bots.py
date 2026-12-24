# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Small, inspectable trading rules for the first simulation version."""

from collections.abc import Callable
import math
from statistics import fmean, pstdev

from models import Bar, Signal


class Strategy:
    key = "base"
    name = "Base strategy"

    def decide(self, history: list[Bar], shares: int) -> Signal:
        raise NotImplementedError


class TrendStrategy(Strategy):
    key = "trend"
    name = "Daily trend (20/50 sessions)"

    def decide(self, history: list[Bar], shares: int) -> Signal:
        closes = [bar.close for bar in history]
        if len(closes) < 50:
            return Signal(reason="Waiting for 50 completed sessions to establish a trend")
        short_average = fmean(closes[-20:])
        long_average = fmean(closes[-50:])
        if short_average > long_average and shares == 0:
            return Signal("BUY", "The 20-session average is above the 50-session average")
        if short_average < long_average and shares > 0:
            return Signal("SELL", "The 20-session average fell below the 50-session average")
        return Signal(reason="Trend signal has not changed")


class BounceBackStrategy(Strategy):
    key = "bounce_back"
    name = "Trend-filtered daily pullback"

    def decide(self, history: list[Bar], shares: int) -> Signal:
        closes = [bar.close for bar in history]
        if len(closes) < 50:
            return Signal(reason="Waiting for 50 sessions to measure trend and pullback")
        uptrend = fmean(closes[-20:]) > fmean(closes[-50:])
        window = closes[-20:]
        average = fmean(window)
        spread = pstdev(window)
        if spread == 0:
            return Signal(reason="Prices have not moved enough to form a signal")
        latest = closes[-1]
        if latest < average - 2 * spread and uptrend and shares == 0:
            return Signal("BUY", "A sharp pullback occurred while the longer trend remains up")
        if shares > 0 and (latest >= average or not uptrend):
            return Signal("SELL", "The pullback recovered or its longer trend weakened")
        return Signal(reason="No bounce-back signal")


class BreakoutStrategy(Strategy):
    key = "breakout"
    name = "20-session breakout"

    def decide(self, history: list[Bar], shares: int) -> Signal:
        if len(history) < 21:
            return Signal(reason="Waiting for 20 completed sessions to set a range")
        latest = history[-1]
        previous_window = history[-21:-1]
        previous_high = max(bar.high for bar in previous_window)
        recent_floor = min(bar.low for bar in previous_window[-10:])
        if latest.close > previous_high and shares == 0:
            return Signal("BUY", "Price broke above the previous 20-session high")
        if latest.close < recent_floor and shares > 0:
            return Signal("SELL", "Price fell below the recent 10-session floor")
        return Signal(reason="Price is still inside its recent range")


class CashStrategy(Strategy):
    key = "cash"
    name = "Cash / wait"

    def decide(self, history: list[Bar], shares: int) -> Signal:
        if shares:
            return Signal("SELL", "This learner selected cash while waiting for a stronger setup")
        return Signal(reason="No position while waiting for a stronger setup")


class BuyAndHoldStrategy(Strategy):
    key = "buy_hold"
    name = "Buy and hold"

    def decide(self, history: list[Bar], shares: int) -> Signal:
        if not shares:
            return Signal("BUY", "Enter once and hold through the replay")
        return Signal(reason="Holding the position for the full market trend")


def classify_market_context(history: list[Bar]) -> str:
    """Classify the market from completed daily bars only, for contextual learning."""
    closes = [bar.close for bar in history if bar.close > 0]
    if len(closes) < 20:
        return "early"

    if len(closes) >= 50:
        short_average = fmean(closes[-20:])
        long_average = fmean(closes[-50:])
        relative_gap = short_average / long_average - 1 if long_average else 0.0
    else:
        average = fmean(closes[-20:])
        relative_gap = closes[-1] / average - 1 if average else 0.0

    if relative_gap > 0.005:
        trend = "uptrend"
    elif relative_gap < -0.005:
        trend = "downtrend"
    else:
        trend = "sideways"

    recent_closes = closes[-21:]
    daily_returns = [current / previous - 1 for previous, current in zip(recent_closes, recent_closes[1:])]
    volatility = pstdev(daily_returns) if len(daily_returns) >= 2 else 0.0
    volatility_state = "high_volatility" if volatility >= 0.015 else "calm"
    return f"{trend}_{volatility_state}"


def describe_market_context(context: str) -> str:
    """Turn the internal context key into a short UI label."""
    if context == "early":
        return "Building the first 20 completed sessions"
    trend, _, volatility = context.partition("_")
    trend_label = {
        "uptrend": "Uptrend",
        "downtrend": "Downtrend",
        "sideways": "Sideways market",
    }.get(trend, "Market")
    volatility_label = "higher volatility" if volatility == "high_volatility" else "lower volatility"
    return f"{trend_label} · {volatility_label}"


def make_strategies() -> dict[str, Strategy]:
    return {
        strategy.key: strategy
        for strategy in (
            TrendStrategy(), BounceBackStrategy(), BreakoutStrategy(), BuyAndHoldStrategy(), CashStrategy()
        )
    }


def choose_adaptive_strategy(
    memory: dict,
    strategy_names: dict[str, str],
    agent_index: int = 0,
    context: str = "early",
) -> tuple[str, str]:
    """Use overall and context-specific outcomes to compare strategy families."""
    history: dict[str, list[dict]] = memory.get("strategy_results", {})
    contextual_history: dict[str, dict[str, list[dict]]] = memory.get("context_results", {})
    keys = list(strategy_names)
    observed = {key: history.get(key, []) for key in keys}
    total = sum(len(values) for values in observed.values())
    untried = [key for key in keys if not observed[key]]
    if untried:
        key = untried[agent_index % len(untried)]
        return key, f"Exploring {strategy_names[key]} in {describe_market_context(context)}; no results yet"

    context_observed = contextual_history.get(context, {})
    context_total = sum(len(context_observed.get(key, [])) for key in keys)
    scores = {}
    for key, results in observed.items():
        local_results = context_observed.get(key, [])
        comparison = local_results or results
        average_reward = fmean(item["reward"] for item in comparison)
        # Unseen methods in this context inherit their overall score, but receive
        # a larger exploration bonus until they have local observations.
        local_count = len(local_results)
        exploration_bonus = 0.15 * math.sqrt(math.log(context_total + total + 1) / (local_count + 1))
        scores[key] = average_reward + exploration_bonus
    winner = max(scores, key=scores.get)
    return winner, (
        f"Context learner favours {strategy_names[winner]} in "
        f"{describe_market_context(context)} ({scores[winner]:+.2f})"
    )


def add_session_result(memory: dict, strategy_key: str, return_pct: float,
                       max_drawdown_pct: float, context: str = "early") -> dict:
    """Store the session outcome both overall and in the context active at its open."""
    history = {
        key: [dict(result) for result in values]
        for key, values in memory.get("strategy_results", {}).items()
    }
    result = {
        "return_pct": float(return_pct),
        "max_drawdown_pct": float(max_drawdown_pct),
        "reward": float(return_pct),
    }
    history.setdefault(strategy_key, []).append(dict(result))
    history[strategy_key] = history[strategy_key][-30:]
    contextual_history = {
        context_key: {
            key: [dict(item) for item in values]
            for key, values in strategies.items()
        }
        for context_key, strategies in memory.get("context_results", {}).items()
    }
    context_results = contextual_history.setdefault(context, {})
    context_results.setdefault(strategy_key, []).append(dict(result))
    context_results[strategy_key] = context_results[strategy_key][-30:]
    return {"strategy_results": history, "context_results": contextual_history}
