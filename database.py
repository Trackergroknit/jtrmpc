"""SQLite persistence for cached bars and a replayable simulation run."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from models import Bar, CorporateAction, FeedEvent, Trade


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self._create_schema()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS market_bars (
                symbol TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                PRIMARY KEY (symbol, timestamp)
            );
            CREATE TABLE IF NOT EXISTS corporate_actions (
                symbol TEXT NOT NULL,
                action_type TEXT NOT NULL,
                ex_date TEXT NOT NULL,
                cash_rate REAL NOT NULL DEFAULT 0,
                share_multiplier REAL NOT NULL DEFAULT 1,
                PRIMARY KEY (symbol, action_type, ex_date)
            );
            CREATE TABLE IF NOT EXISTS corporate_action_coverage (
                symbol TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                PRIMARY KEY (symbol, start_date, end_date)
            );
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                initial_cash REAL NOT NULL,
                started_at TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                bot_id TEXT NOT NULL,
                bot_name TEXT NOT NULL,
                market_time TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                price REAL NOT NULL,
                fee REAL NOT NULL,
                reason TEXT NOT NULL,
                symbol TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS feed_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                market_time TEXT NOT NULL,
                day_number INTEGER NOT NULL,
                bot_name TEXT NOT NULL,
                category TEXT NOT NULL,
                message TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS equity_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                bot_id TEXT NOT NULL,
                market_time TEXT NOT NULL,
                day_number INTEGER NOT NULL,
                cash REAL NOT NULL,
                shares INTEGER NOT NULL,
                equity REAL NOT NULL,
                drawdown REAL NOT NULL,
                positions_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS daily_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                day_number INTEGER NOT NULL,
                session_date TEXT NOT NULL,
                bot_id TEXT NOT NULL,
                strategy_name TEXT NOT NULL,
                start_equity REAL NOT NULL,
                end_equity REAL NOT NULL,
                return_pct REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bot_state (
                run_id TEXT NOT NULL,
                bot_id TEXT NOT NULL,
                bot_name TEXT NOT NULL,
                strategy_name TEXT NOT NULL,
                cash REAL NOT NULL,
                shares INTEGER NOT NULL,
                peak_equity REAL NOT NULL,
                max_drawdown REAL NOT NULL,
                bankrupt INTEGER NOT NULL,
                latest_action TEXT NOT NULL,
                memory_json TEXT NOT NULL,
                positions_json TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (run_id, bot_id)
            );
            """
        )
        self._ensure_column("trades", "symbol", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("equity_snapshots", "positions_json", "TEXT NOT NULL DEFAULT '{}'")
        self._ensure_column("bot_state", "positions_json", "TEXT NOT NULL DEFAULT '{}'")
        self.connection.commit()

    def _ensure_column(self, table: str, column: str, declaration: str) -> None:
        existing = {row["name"] for row in self.connection.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    @staticmethod
    def _stamp(value: datetime) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="seconds")

    def save_bars(self, bars: list[Bar]) -> None:
        self.connection.executemany(
            """INSERT OR REPLACE INTO market_bars
               (symbol, timestamp, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (bar.symbol, self._stamp(bar.timestamp), bar.open, bar.high, bar.low, bar.close, bar.volume)
                for bar in bars
            ],
        )
        self.connection.commit()

    def load_bars(self, symbol: str) -> list[Bar]:
        rows = self.connection.execute(
            "SELECT * FROM market_bars WHERE symbol = ? ORDER BY timestamp", (symbol,)
        ).fetchall()
        return [
            Bar(
                symbol=row["symbol"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
            )
            for row in rows
        ]

    def load_bars_for_symbols(self, symbols: list[str] | tuple[str, ...]) -> list[Bar]:
        if not symbols:
            return []
        marks = ",".join("?" for _ in symbols)
        rows = self.connection.execute(
            f"SELECT * FROM market_bars WHERE symbol IN ({marks}) ORDER BY timestamp, symbol",
            tuple(symbols),
        ).fetchall()
        return [
            Bar(row["symbol"], datetime.fromisoformat(row["timestamp"]), row["open"],
                row["high"], row["low"], row["close"], row["volume"])
            for row in rows
        ]

    def save_corporate_actions(self, actions: list[CorporateAction], symbols=(), start: str = "", end: str = "") -> None:
        self.connection.executemany(
            """INSERT OR REPLACE INTO corporate_actions
               (symbol, action_type, ex_date, cash_rate, share_multiplier)
               VALUES (?, ?, ?, ?, ?)""",
            [(a.symbol, a.action_type, a.ex_date, a.cash_rate, a.share_multiplier) for a in actions],
        )
        self.connection.executemany(
            "INSERT OR REPLACE INTO corporate_action_coverage VALUES (?, ?, ?)",
            [(symbol, start, end) for symbol in symbols],
        )
        self.connection.commit()

    def has_corporate_action_coverage(self, symbols, start: str, end: str) -> bool:
        for symbol in symbols:
            row = self.connection.execute(
                """SELECT 1 FROM corporate_action_coverage
                   WHERE symbol=? AND start_date<=? AND end_date>=? LIMIT 1""",
                (symbol, start, end),
            ).fetchone()
            if row is None:
                return False
        return True

    def load_corporate_actions(self, symbols: list[str] | tuple[str, ...], start: str, end: str) -> list[CorporateAction]:
        if not symbols:
            return []
        marks = ",".join("?" for _ in symbols)
        rows = self.connection.execute(
            f"""SELECT * FROM corporate_actions
                WHERE symbol IN ({marks}) AND ex_date >= ? AND ex_date <= ?
                ORDER BY ex_date, symbol""",
            (*symbols, start, end),
        ).fetchall()
        return [CorporateAction(**dict(row)) for row in rows]

    def create_run(self, run_id: str, symbol: str, initial_cash: float) -> None:
        self.connection.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?)",
            (run_id, symbol, initial_cash, self._stamp(datetime.now(timezone.utc)), "running"),
        )
        self.connection.commit()

    def set_run_status(self, run_id: str, status: str) -> None:
        self.connection.execute("UPDATE runs SET status = ? WHERE run_id = ?", (status, run_id))
        self.connection.commit()

    def save_trade(self, run_id: str, trade: Trade) -> None:
        self.connection.execute(
            """INSERT INTO trades
               (run_id, bot_id, bot_name, market_time, side, quantity, price, fee, reason, symbol)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, trade.bot_id, trade.bot_name, self._stamp(trade.timestamp), trade.side,
                trade.quantity, trade.price, trade.fee, trade.reason, trade.symbol,
            ),
        )
        self.connection.commit()

    def save_event(self, run_id: str, event: FeedEvent) -> None:
        self.connection.execute(
            """INSERT INTO feed_events
               (run_id, market_time, day_number, bot_name, category, message)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (run_id, self._stamp(event.timestamp), event.day_number, event.bot_name, event.category, event.message),
        )
        self.connection.commit()

    def save_snapshot(self, run_id: str, bot_id: str, timestamp: datetime, day_number: int,
                      cash: float, shares: float, equity: float, drawdown: float,
                      positions: dict[str, float] | None = None) -> None:
        self.connection.execute(
            """INSERT INTO equity_snapshots
               (run_id, bot_id, market_time, day_number, cash, shares, equity, drawdown, positions_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, bot_id, self._stamp(timestamp), day_number, cash, shares, equity, drawdown,
             json.dumps(positions or {})),
        )

    def save_daily_result(self, run_id: str, day_number: int, session_date: str, bot_id: str,
                          strategy_name: str, start_equity: float, end_equity: float) -> None:
        return_pct = (end_equity / start_equity - 1.0) * 100 if start_equity > 0 else -100.0
        self.connection.execute(
            """INSERT INTO daily_results
               (run_id, day_number, session_date, bot_id, strategy_name, start_equity, end_equity, return_pct)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, day_number, session_date, bot_id, strategy_name, start_equity, end_equity, return_pct),
        )
        self.connection.commit()

    def save_bot_state(self, run_id: str, account) -> None:
        self.connection.execute(
            """INSERT OR REPLACE INTO bot_state
               (run_id, bot_id, bot_name, strategy_name, cash, shares, peak_equity,
               max_drawdown, bankrupt, latest_action, memory_json, positions_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, account.bot_id, account.name, account.strategy_name, account.cash,
                account.shares, account.peak_equity, account.max_drawdown, int(account.bankrupt),
                account.latest_action, json.dumps(account.memory), json.dumps(account.positions),
            ),
        )

    def results_for_day(self, run_id: str, day_number: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT * FROM daily_results WHERE run_id = ? AND day_number = ?",
            (run_id, day_number),
        ).fetchall()

    def recent_trades(self, run_id: str, limit: int = 30) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT * FROM trades WHERE run_id = ? ORDER BY id DESC LIMIT ?", (run_id, limit)
        ).fetchall()

    def trades_for_run(self, run_id: str) -> list[sqlite3.Row]:
        """Return every fill for a run in execution order for completed-trade metrics."""
        return self.connection.execute(
            "SELECT * FROM trades WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()

    def recent_events(self, run_id: str, limit: int = 40) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT * FROM feed_events WHERE run_id = ? ORDER BY id DESC LIMIT ?", (run_id, limit)
        ).fetchall()

    def snapshots_for_run(self, run_id: str, limit: int = 1000) -> list[sqlite3.Row]:
        return self.connection.execute(
            """SELECT * FROM equity_snapshots WHERE run_id = ?
               ORDER BY id DESC LIMIT ?""", (run_id, limit)
        ).fetchall()[::-1]

    def close(self) -> None:
        self.connection.close()
