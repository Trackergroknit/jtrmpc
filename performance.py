# free signals: https://194-242-56-10.sslip.io/m/gh
"""Small, dependency-free calculations for the live performance comparison."""


def closed_trade_win_rates(trades: list) -> dict[str, tuple[int, int]]:
    """Return wins and completed position count per bot, including fees in P&L.

    Each symbol is tracked independently; fractional shares and partial exits
    are supported.
    """
    positions: dict[str, dict[str, float]] = {}
    results: dict[str, list[int]] = {}
    for trade in trades:
        bot_id = trade["bot_id"]
        symbol = trade["symbol"] if "symbol" in trade.keys() else ""
        position_key = (bot_id, symbol)
        side = trade["side"].upper()
        quantity = float(trade["quantity"])
        price = float(trade["price"])
        fee = float(trade["fee"])
        position = positions.setdefault(position_key, {"quantity": 0.0, "cost": 0.0, "realized_pnl": 0.0})
        results.setdefault(bot_id, [0, 0])

        if side == "BUY":
            position["quantity"] += quantity
            position["cost"] += quantity * price + fee
        elif side == "SELL" and position["quantity"] > 0:
            closing_quantity = min(quantity, position["quantity"])
            allocated_cost = position["cost"] * closing_quantity / position["quantity"]
            allocated_proceeds = closing_quantity * price - fee * closing_quantity / quantity
            position["quantity"] -= closing_quantity
            position["cost"] -= allocated_cost
            position["realized_pnl"] += allocated_proceeds - allocated_cost
            if position["quantity"] == 0:
                results.setdefault(bot_id, [0, 0])
                if position["realized_pnl"] > 1e-9:
                    results[bot_id][0] += 1
                results[bot_id][1] += 1
                position["cost"] = 0.0
                position["realized_pnl"] = 0.0

    return {bot_id: (wins, completed) for bot_id, (wins, completed) in results.items()}


def percent_time_in_market(invested_bars: int, bars_observed: int) -> float:
    """Return the share of observed one-minute bars with an open position."""
    if bars_observed <= 0:
        return 0.0
    return max(0.0, min(1.0, invested_bars / bars_observed)) * 100
