# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Chronological, isolated train/test evaluation for the learning bots."""

import copy
from pathlib import Path
from tempfile import TemporaryDirectory

from engine import SimulationEngine
from market_data import NEW_YORK, group_sessions
from models import Bar, CorporateAction
from performance import closed_trade_win_rates, percent_time_in_market
from database import Store


MINIMUM_SESSIONS = 100


def split_history(bars: list[Bar], minimum_sessions: int = MINIMUM_SESSIONS):
    """Split sessions in time order; never mix bars from one day across the split."""
    sessions = group_sessions(bars)
    if len(sessions) < minimum_sessions:
        raise ValueError(
            f"This check needs at least {minimum_sessions} complete market sessions; "
            f"only {len(sessions)} are loaded."
        )
    midpoint = len(sessions) // 2
    train, test = sessions[:midpoint], sessions[midpoint:]
    return train, test


def _daily_history(bars: list[Bar], symbol: str) -> list[Bar]:
    return [
        Bar(
            symbol=bar_session[0].symbol,
            timestamp=bar_session[-1].timestamp,
            open=bar_session[0].open,
            high=max(bar.high for bar in bar_session),
            low=min(bar.low for bar in bar_session),
            close=bar_session[-1].close,
            volume=sum(bar.volume for bar in bar_session),
        )
        for bar_session in group_sessions([bar for bar in bars if bar.symbol == symbol])
    ]


def run_holdout_evaluation(
    bars: list[Bar], settings, corporate_actions: list[CorporateAction] | None = None
) -> dict:
    """Train online memories on the earlier half, then evaluate frozen on later bars."""
    training_sessions, test_sessions = split_history(bars)
    training_bars = [bar for session in training_sessions for bar in session]
    test_bars = [bar for session in test_sessions for bar in session]
    symbols = settings.symbols
    warmup_history = {symbol: _daily_history(training_bars, symbol) for symbol in symbols}
    prior_opening_volumes = {
        symbol: [next(bar for bar in session if bar.symbol == symbol).volume
                 for session in training_sessions if any(bar.symbol == symbol for bar in session)]
        for symbol in symbols
    }
    train_dates = {bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in training_bars}
    test_dates = {bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in test_bars}
    training_actions = [a for a in (corporate_actions or []) if a.ex_date in train_dates]
    test_actions = [a for a in (corporate_actions or []) if a.ex_date in test_dates]

    engine_options = {
        "symbol": symbols,
        "initial_cash": settings.initial_cash,
        "seconds_per_session": settings.seconds_per_session,
        "slippage_bps": settings.slippage_bps,
        "commission_per_order": settings.commission_per_order,
        "spread_bps": settings.spread_bps,
        "impact_coefficient": settings.impact_coefficient,
        "max_impact_bps": settings.max_impact_bps,
        "fallback_opening_volume": settings.fallback_opening_volume,
        "fallback_daily_volatility": settings.fallback_daily_volatility,
        "commit_each_bar": False,
    }

    with TemporaryDirectory(prefix="market-arena-eval-") as temp_dir:
        temp = Path(temp_dir)
        training_store = Store(temp / "training.sqlite3")
        test_store = Store(temp / "test.sqlite3")
        try:
            training_engine = SimulationEngine(
                training_store, training_bars, corporate_actions=training_actions, **engine_options
            )
            while not training_engine.is_complete:
                training_engine.step_bar()

            # The test starts from an independent copy of trained memories.
            trained_memory = copy.deepcopy({
                bot_id: account.memory for bot_id, account in training_engine.accounts.items()
            })

            test_engine = SimulationEngine(
                test_store,
                test_bars,
                initial_history=warmup_history,
                initial_memory=trained_memory,
                prior_opening_volumes=prior_opening_volumes,
                corporate_actions=test_actions,
                learn_from_session=False,
                enter_from_warmup=True,
                **engine_options,
            )
            starting_memories = copy.deepcopy({
                bot_id: account.memory for bot_id, account in test_engine.accounts.items()
            })
            while not test_engine.is_complete:
                test_engine.step_bar()

            final_prices = test_engine.last_prices
            win_rates = closed_trade_win_rates(test_store.trades_for_run(test_engine.run_id))
            comparison = [*test_engine.accounts.items(), ("benchmark", test_engine.benchmark)]
            benchmark_return = (
                test_engine.benchmark.equity(final_prices) / settings.initial_cash - 1
            ) * 100
            rows = []
            for bot_id, account in comparison:
                total_return = (account.equity(final_prices) / settings.initial_cash - 1) * 100
                wins, closed = win_rates.get(bot_id, (0, 0))
                rows.append({
                    "account": account.name,
                    "return": f"{total_return:+.2f}%",
                    "vs_benchmark": "—" if bot_id == "benchmark" else f"{total_return - benchmark_return:+.2f} pp",
                    "drawdown": f"{account.max_drawdown:.2%}",
                    "time": f"{percent_time_in_market(test_engine.invested_bars.get(bot_id, 0), test_engine.bars_observed):.0f}%",
                    "win_rate": f"{wins / closed:.0%} ({wins}/{closed})" if closed else "—",
                })

            ending_memories = {
                bot_id: account.memory for bot_id, account in test_engine.accounts.items()
            }
            if ending_memories != starting_memories:
                raise RuntimeError("Learning memory changed during the frozen test period.")

            first_test = test_sessions[0][0].timestamp.date()
            last_test = test_sessions[-1][-1].timestamp.date()
            first_train = training_sessions[0][0].timestamp.date()
            last_train = training_sessions[-1][-1].timestamp.date()
            return {
                "rows": rows,
                "training_sessions": len(training_sessions),
                "test_sessions": len(test_sessions),
                "training_dates": f"{first_train} to {last_train}",
                "test_dates": f"{first_test} to {last_test}",
                "frozen": True,
            }
        finally:
            training_store.close()
            test_store.close()
