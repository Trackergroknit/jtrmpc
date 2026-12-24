# free signals: https://194-242-56-10.sslip.io/m/gh
"""NiceGUI dashboard for watching the local historical-market replay."""

import asyncio
from datetime import datetime
import logging
from zoneinfo import ZoneInfo

from nicegui import ui

from bots import describe_market_context
from database import Store
from engine import BOT_LEVERAGE, BOT_NAMES, SimulationEngine
from evaluation import run_holdout_evaluation
from market_data import (
    NEW_YORK, fetch_recent_bars, fetch_recent_corporate_actions, generate_demo_bars,
    group_sessions, latest_completed_session_date,
)
from models import Bar
from performance import closed_trade_win_rates, percent_time_in_market
from settings import Settings


BOT_COLORS = {
    "trend": "#64d9a5",
    "bounce_back": "#f1bd70",
    "breakout": "#72a9ff",
    "adaptive": "#d09aff",
    "benchmark": "#9caec3",
}
CHART_WINDOW_BARS = 30


class Dashboard:
    def __init__(self, settings: Settings, store: Store):
        self.settings = settings
        self.store = store
        cached_bars = store.load_bars_for_symbols(settings.symbols)
        self.cached_symbols = {bar.symbol for bar in cached_bars}
        self.bars = self._latest_sessions(cached_bars)
        self.corporate_actions = self._cached_corporate_actions()
        self.chart_symbol = settings.symbol if settings.symbol in settings.symbols else settings.symbols[0]
        self.is_demo_data = False
        self.is_stale_cache = False
        self.engine: SimulationEngine | None = None
        self.playback_speed = 10.0
        self.bot_views: dict[str, dict] = {}
        self.last_trade_id = 0
        self.last_event_id = 0
        self.metrics_trade_id = -1
        self.trade_win_rates: dict[str, tuple[int, int]] = {}

    def _latest_sessions(self, bars: list[Bar]) -> list[Bar]:
        by_symbol = {}
        for symbol in self.settings.symbols:
            by_symbol[symbol] = [
                session for session in group_sessions([bar for bar in bars if bar.symbol == symbol])
                [-self.settings.sessions_to_load:]
            ]
        date_sets = [
            {session[0].timestamp.astimezone(NEW_YORK).date() for session in sessions}
            for sessions in by_symbol.values()
        ]
        shared_dates = set.intersection(*date_sets) if date_sets else set()
        return [
            bar for symbol in self.settings.symbols for session in by_symbol[symbol]
            if session[0].timestamp.astimezone(NEW_YORK).date() in shared_dates
            for bar in session
        ]

    def _cached_corporate_actions(self):
        sessions = group_sessions(self.bars)
        if not sessions:
            return []
        start = min(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in self.bars)
        end = max(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in self.bars)
        return self.store.load_corporate_actions(self.settings.symbols, start, end)

    def build(self) -> None:
        ui.page_title("Market Arena")
        ui.dark_mode().enable()
        ui.add_head_html("""<style>
            body { background: #08111d; color: #eaf0fa; }
            .nicegui-content { max-width: 1500px; margin: 0 auto; padding: 24px; }
            .arena-card { background: #101c2c; border: 1px solid #203149; border-radius: 16px; color: #eaf0fa; }
            .bot-card { min-width: 235px; flex: 1 1 225px; transition: border-color .3s ease, transform .3s ease, box-shadow .3s ease; }
            .bot-card:hover { transform: translateY(-2px); border-color: #466181; }
            .bot-card.trade-flash { box-shadow: 0 0 0 1px #64d9a5, 0 0 24px #64d9a522; }
            .muted { color: #91a3ba; }
            .tiny-caps { color: #91a3ba; letter-spacing: .12em; text-transform: uppercase; font-size: 11px; }
            .value-main { color: #f4f7fb; font-size: 26px; font-weight: 700; transition: color .35s ease, transform .35s ease; }
            .positive { color: #64d9a5; }
            .negative { color: #ff7c83; }
            .feed-line { border-bottom: 1px solid #223148; padding: 8px 0; }
            .q-linear-progress { background: #24344a; }
            .q-table { background: transparent; color: #eaf0fa; }
            .q-table thead tr { color: #91a3ba; }
            .activity-card { min-width: min(320px, 100%); max-width: 100%; }
            .trade-table, .bulletin-board { min-width: 0; max-width: 100%; }
            .trade-table .q-table__container { width: 100%; max-width: 100%; }
            .trade-table .q-table__middle { max-height: 360px; overflow-y: auto; overflow-x: hidden; }
            .trade-table .q-table { width: 100%; table-layout: fixed; }
            .trade-table .q-table th, .trade-table .q-table td {
                white-space: normal; overflow-wrap: anywhere; word-break: break-word;
            }
            .trade-table .q-table thead th { position: sticky; top: 0; z-index: 1; background: #101c2c; }
            @media (max-width: 700px) { .nicegui-content { padding: 12px; } }
        </style>""")

        with ui.column().classes("w-full gap-5"):
            self._build_header()
            self._build_controls()
            self._build_bot_cards()
            self._build_performance_panel()
            self._build_evaluation_panel()
            self._build_chart()
            self._build_activity_sections()

        ui.timer(0.1, self._on_timer)
        self.refresh(force=True)

    def _build_header(self) -> None:
        with ui.row().classes("w-full items-center justify-between gap-4"):
            with ui.column().classes("gap-0"):
                ui.label("MARKET ARENA").classes("tiny-caps")
                ui.label("Four bots. One market. One continuous account each.").classes("text-2xl font-bold")
                ui.label("Historical replay · virtual margin · no real orders").classes("muted")
            with ui.row().classes("items-stretch gap-3"):
                with ui.card().classes("arena-card min-w-44"):
                    ui.label("SIMULATION DAY").classes("tiny-caps")
                    self.day_label = ui.label("Waiting for market data").classes("text-xl font-semibold")
                    self.market_clock = ui.label("Market clock: --").classes("muted")
                with ui.card().classes("arena-card min-w-44"):
                    ui.label("REPLAY PRICE").classes("tiny-caps")
                    self.top_price_label = ui.label("—").classes("value-main")
                    self.top_price_detail = ui.label(f"{self.chart_symbol} · historical replay bars").classes("muted text-xs")

    def _build_controls(self) -> None:
        with ui.card().classes("arena-card w-full"):
            with ui.row().classes("w-full items-center justify-between gap-4"):
                with ui.row().classes("items-center gap-3"):
                    self.load_button = ui.button("Load market data", on_click=self.load_data).props("unelevated color=primary")
                    ui.button("Load demo data", on_click=self.load_demo_data).props("outline")
                    self.start_button = ui.button("Start new run", on_click=self.start_run).props("unelevated color=positive")
                    self.pause_button = ui.button("Pause", on_click=self.pause_run).props("outline")
                    ui.button("Step 1 bar", on_click=self.step_once).props("outline")
                    ui.button("Finish day", on_click=self.finish_day).props("outline")
                with ui.row().classes("items-center gap-3"):
                    ui.label("PLAYBACK SPEED").classes("tiny-caps")
                    self.speed_select = ui.select(
                        {
                            1.0: "1× · 10 min/day",
                            5.0: "5× · 2 min/day",
                            10.0: "10× · about 1 min/day",
                            30.0: "30× · about 20 sec/day",
                            60.0: "60× · about 10 sec/day",
                        },
                        value=self.playback_speed,
                        on_change=lambda event: self.set_speed(event.value),
                    ).props("dense outlined dark")
            self.data_status = ui.label(self._data_message()).classes("muted q-mt-sm")
            self.cost_assumptions = ui.label(self._cost_assumption_message()).classes("muted text-xs")
            self.session_progress = ui.linear_progress(value=0, show_value=False).props("rounded color=positive").classes("q-mt-sm")
            with ui.row().classes("w-full justify-between"):
                self.progress_text = ui.label("No session loaded").classes("muted text-xs")
                self.price_text = ui.label(f"{self.chart_symbol} · --").classes("muted text-xs")
                self.market_context_text = ui.label("Bot context: waiting for market data").classes("muted text-xs")

    def _build_bot_cards(self) -> None:
        ui.label("BOT ACCOUNTS").classes("tiny-caps")
        with ui.row().classes("w-full flex-wrap gap-3"):
            for bot_id, (name, strategy) in BOT_NAMES.items():
                with ui.card().classes("arena-card bot-card") as card:
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label(name).classes("font-semibold")
                        strategy_badge = ui.badge(strategy, color="grey-8").style(f"color:{BOT_COLORS[bot_id]}")
                    equity = ui.label("$10,000.00").classes("value-main")
                    pnl = ui.label("$0.00 · 0.00%").classes("muted")
                    drawdown = ui.label("Largest fall from a peak: 0.00%").classes("muted text-xs")
                    exposure = ui.label(f"Max position: {BOT_LEVERAGE[bot_id]:.2f}× account value").classes("muted text-xs")
                    progress = ui.linear_progress(value=2 / 3, show_value=False).props("rounded color=positive")
                    with ui.row().classes("w-full justify-between q-mt-sm"):
                        cash = ui.label("Cash $10,000.00 · loan $0.00").classes("muted text-xs")
                    shares = ui.label("Holdings: none").classes("muted text-xs")
                    exposure_now = ui.label("Current exposure $0.00 · 0.00×").classes("muted text-xs")
                    action = ui.label("Waiting for market data").classes("text-xs")
                    self.bot_views[bot_id] = {
                        "card": card,
                        "strategy": strategy_badge,
                        "equity": equity,
                        "pnl": pnl,
                        "drawdown": drawdown,
                        "exposure": exposure_now,
                        "cash": cash,
                        "shares": shares,
                        "action": action,
                        "progress": progress,
                    }

    def _build_chart(self) -> None:
        with ui.card().classes("arena-card w-full"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("ASSET PRICE · CANDLESTICKS").classes("tiny-caps")
                self.chart_symbol_select = ui.select(
                    list(self.settings.symbols), value=self.chart_symbol,
                    on_change=lambda event: self._set_chart_symbol(event.value),
                ).props("dense outlined dark")
                self.chart_hint = ui.label("Latest 30 minutes · follows the replay · future bars stay hidden").classes("muted text-xs")
            self.chart = ui.echart(self._price_chart_options([])).classes("w-full").style("height: 390px")

    def _build_performance_panel(self) -> None:
        with ui.card().classes("arena-card w-full"):
            ui.label("RUN PERFORMANCE · VS BUY-AND-HOLD").classes("tiny-caps q-mb-sm")
            columns = [
                {"name": "account", "label": "ACCOUNT", "field": "account", "align": "left"},
                {"name": "return", "label": "TOTAL RETURN", "field": "return", "align": "right"},
                {"name": "drawdown", "label": "MAX FALL", "field": "drawdown", "align": "right"},
                {"name": "time", "label": "TIME INVESTED", "field": "time", "align": "right"},
                {"name": "win_rate", "label": "WIN RATE · CLOSED TRADES", "field": "win_rate", "align": "right"},
            ]
            self.performance_table = ui.table(columns=columns, rows=[], row_key="account").classes("w-full")
            self.performance_table.props("flat dense dark")

    def _build_evaluation_panel(self) -> None:
        with ui.card().classes("arena-card w-full"):
            with ui.row().classes("w-full items-center justify-between gap-3"):
                with ui.column().classes("gap-1"):
                    ui.label("HELD-OUT CHECK · LEARN FIRST, TEST LATER").classes("tiny-caps")
                    self.evaluation_status = ui.label(
                        "Uses the first half of loaded sessions for learning and tests on the later half with memory frozen."
                    ).classes("muted text-sm")
                self.evaluate_button = ui.button("Run held-out check", on_click=self.evaluate_holdout).props("outline")
            columns = [
                {"name": "account", "label": "ACCOUNT", "field": "account", "align": "left"},
                {"name": "return", "label": "TEST RETURN", "field": "return", "align": "right"},
                {"name": "vs_benchmark", "label": "VS BUY-AND-HOLD", "field": "vs_benchmark", "align": "right"},
                {"name": "drawdown", "label": "MAX FALL", "field": "drawdown", "align": "right"},
                {"name": "time", "label": "TIME INVESTED", "field": "time", "align": "right"},
                {"name": "win_rate", "label": "CLOSED-TRADE WINS", "field": "win_rate", "align": "right"},
            ]
            self.evaluation_table = ui.table(columns=columns, rows=[], row_key="account").classes("w-full")
            self.evaluation_table.props("flat dense dark")

    def _build_activity_sections(self) -> None:
        with ui.row().classes("w-full items-stretch gap-4 flex-wrap"):
            with ui.card().classes("arena-card flex-1 activity-card"):
                ui.label("RECENT TRADES").classes("tiny-caps q-mb-sm")
                columns = [
                    {"name": "time", "label": "TIME", "field": "time", "align": "left"},
                    {"name": "bot", "label": "BOT", "field": "bot", "align": "left"},
                    {"name": "symbol", "label": "ASSET", "field": "symbol", "align": "left"},
                    {"name": "side", "label": "SIDE", "field": "side", "align": "left"},
                    {"name": "qty", "label": "QTY", "field": "qty", "align": "right"},
                    {"name": "price", "label": "PRICE", "field": "price", "align": "right"},
                ]
                self.trade_table = ui.table(columns=columns, rows=[], row_key="id").classes("w-full trade-table")
                self.trade_table.props("flat dense dark")
            with ui.card().classes("arena-card flex-1 activity-card"):
                ui.label("BULLETIN BOARD").classes("tiny-caps q-mb-sm")
                self.bulletin = ui.label("Simulation events will appear here.").classes("w-full text-sm bulletin-board")
                self.bulletin.style(
                    "white-space: pre-line; overflow-wrap: anywhere; word-break: break-word; "
                    "line-height: 1.8; max-height: 360px; overflow-y: auto; overflow-x: hidden"
                )

    def _data_message(self) -> str:
        if not self.bars:
            if self.settings.has_market_data_credentials:
                missing = [symbol for symbol in self.settings.symbols if symbol not in self.cached_symbols]
                if missing and self.cached_symbols:
                    return (
                        f"Cached bars exist for {', '.join(sorted(self.cached_symbols))}, but "
                        f"{', '.join(missing)} still need loading before the multi-asset run can start."
                    )
                if not self.cached_symbols:
                    return f"No cached bars for {', '.join(self.settings.symbols)}. Load historical one-minute data to begin."
                return f"Cached bars have no shared sessions across {', '.join(self.settings.symbols)}. Load overlapping data to begin."
            return "Add Alpaca API keys to .env, then load historical market data."
        present = {bar.symbol for bar in self.bars}
        missing = [symbol for symbol in self.settings.symbols if symbol not in present]
        if missing:
            return f"Missing cached bars for {', '.join(missing)}. Load all selected assets before starting."
        if self.is_demo_data:
            return f"SYNTHETIC DEMO DATA · {len(group_sessions([b for b in self.bars if b.symbol == self.chart_symbol]))} shared sessions · not real market prices"
        sessions = group_sessions(self.bars)
        dates = sorted({bar.timestamp.astimezone(NEW_YORK).date() for bar in self.bars})
        first, last = dates[0], dates[-1]
        action_status = "corporate actions loaded" if self._actions_covered() else "corporate actions need loading"
        if self.is_stale_cache:
            return f"CACHED MARKET DATA · {len(dates)} sessions · {first} to {last} · {action_status} · connection unavailable"
        return f"{len(dates)} sessions loaded · {first} to {last} · {', '.join(self.settings.symbols)} · {action_status}"

    def _actions_covered(self) -> bool:
        return self._actions_covered_for(self.bars)

    def _actions_covered_for(self, bars: list[Bar]) -> bool:
        if not bars:
            return False
        start = min(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in bars)
        end = max(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in bars)
        return self.store.has_corporate_action_coverage(self.settings.symbols, start, end)

    def _required_symbols_loaded(self, bars: list[Bar] | None = None) -> bool:
        loaded = {bar.symbol for bar in (bars if bars is not None else self.bars)}
        return bool(loaded) and all(symbol in loaded for symbol in self.settings.symbols)

    def _cost_assumption_message(self) -> str:
        return (
            f"Estimated costs per fill: {self.settings.spread_bps / 2:.1f} bps half-spread + "
            f"{self.settings.slippage_bps:.1f} bps base slippage + size impact "
            f"(coefficient {self.settings.impact_coefficient:.2f}, capped at {self.settings.max_impact_bps:.1f} bps) · "
            f"commission ${self.settings.commission_per_order:.2f} · warm-up assumes "
            f"{self.settings.fallback_opening_volume:,.0f} opening shares and "
            f"{self.settings.fallback_daily_volatility:.1%} daily volatility"
        )

    async def load_data(self) -> None:
        if not self.settings.has_market_data_credentials:
            ui.notify("Add ALPACA_API_KEY and ALPACA_SECRET_KEY to your local .env file first.", type="warning")
            return
        cached_bars = self._latest_sessions(self.store.load_bars_for_symbols(self.settings.symbols))
        cached_dates = sorted({bar.timestamp.astimezone(NEW_YORK).date() for bar in cached_bars})
        cache_complete = (
            len(cached_dates) >= self.settings.sessions_to_load
            and self._required_symbols_loaded(cached_bars)
        )
        if cache_complete and cached_dates[-1] >= latest_completed_session_date() and self._actions_covered_for(cached_bars):
            # A complete, current cache is already the requested historical dataset.
            actions = self.store.load_corporate_actions(
                self.settings.symbols, cached_dates[0].isoformat(), cached_dates[-1].isoformat()
            )
            self.bars = cached_bars
            self.cached_symbols = {bar.symbol for bar in cached_bars}
            self.corporate_actions = actions
            self.is_demo_data = False
            self.is_stale_cache = False
            self._prepare_new_run()
            self._update_price_chart()
            self.data_status.set_text(self._data_message())
            first = next(bar for bar in self.bars if bar.symbol == self.chart_symbol)
            self.price_text.set_text(f"{self.chart_symbol} · ${first.close:,.2f} at first bar")
            ui.notify(f"Reused {len(self.bars):,} current cached bars; no re-download needed.", type="positive")
            return
        request_sessions = min(5, self.settings.sessions_to_load) if cache_complete else self.settings.sessions_to_load
        self.load_button.props("loading")
        if cache_complete:
            self.data_status.set_text(
                f"Updating the latest {request_sessions} sessions for {', '.join(self.settings.symbols)} "
                f"and merging them into your cached {self.settings.sessions_to_load}-session history…"
            )
        else:
            self.data_status.set_text(
                f"Fetching {self.settings.sessions_to_load} sessions for "
                f"{', '.join(self.settings.symbols)} in parallel via Alpaca "
                f"{self.settings.market_data_feed.upper()}…"
            )
        try:
            downloaded_bars = await asyncio.to_thread(
                fetch_recent_bars,
                self.settings.symbols,
                self.settings.alpaca_api_key,
                self.settings.alpaca_secret_key,
                request_sessions,
                self.settings.market_data_feed,
            )
            if not downloaded_bars:
                raise ValueError("The data provider returned no regular-session bars for this period.")
            bars = self._latest_sessions(cached_bars + downloaded_bars) if cache_complete else downloaded_bars
            if len(group_sessions(bars)) < self.settings.sessions_to_load:
                raise ValueError("The combined cache and recent bars do not cover the requested session count.")
            self.data_status.set_text(
                f"Received {len(downloaded_bars):,} recent bars. Loading split and dividend history…"
            )
            actions = await asyncio.to_thread(
                fetch_recent_corporate_actions, self.settings.symbols,
                self.settings.alpaca_api_key, self.settings.alpaca_secret_key, bars,
            )
            self.store.save_bars(downloaded_bars)
            self.cached_symbols = {bar.symbol for bar in bars}
            start = min(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in bars)
            end = max(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in bars)
            self.store.save_corporate_actions(actions, self.settings.symbols, start, end)
            self.bars = self._latest_sessions(bars)
            self.corporate_actions = actions
            self.is_demo_data = False
            self.is_stale_cache = False
            self._prepare_new_run()
            self._update_price_chart()
            self.data_status.set_text(self._data_message())
            first = next(bar for bar in self.bars if bar.symbol == self.chart_symbol)
            self.price_text.set_text(f"{self.chart_symbol} · ${first.close:,.2f} at first bar")
            ui.notify(f"Loaded {len(self.bars):,} bars for {', '.join(self.settings.symbols)} and {len(actions)} corporate actions.", type="positive")
        except Exception as error:
            logging.exception("Unable to load market data")
            detail = str(error)
            if "WinError 10013" in detail or "forbidden by its access permissions" in detail:
                cached_bars = self._latest_sessions(self.store.load_bars_for_symbols(self.settings.symbols))
                if cached_bars and self._required_symbols_loaded(cached_bars):
                    self.bars = cached_bars
                    self.cached_symbols = {bar.symbol for bar in cached_bars}
                    self.corporate_actions = self._cached_corporate_actions()
                    self.is_demo_data = False
                    self.is_stale_cache = True
                    self._prepare_new_run()
                    self._update_price_chart()
                    self.data_status.set_text(self._data_message())
                    first = next(bar for bar in self.bars if bar.symbol == self.chart_symbol)
                    self.price_text.set_text(f"{self.chart_symbol} · ${first.close:,.2f} at first bar")
                    ui.notify("Alpaca is unreachable; using cached multi-asset bars and actions.", type="warning", timeout=10000)
                else:
                    message = (
                        "The app's runtime or Windows is blocking its outbound connection to Alpaca "
                        "(data.alpaca.markets on port 443). Allow network access and load all selected assets "
                        "with their split/dividend history before starting."
                    )
                    self.data_status.set_text(message)
                    ui.notify(message, type="negative", timeout=10000)
            else:
                lowered = detail.lower()
                if "timeout" in lowered or "timed out" in lowered:
                    message = "Alpaca did not respond within 30 seconds. Check the connection and retry."
                elif "401" in lowered or "unauthorized" in lowered or "authentication" in lowered:
                    message = "Alpaca rejected the API credentials. Check the key and secret in .env."
                elif "403" in lowered or "subscription does not permit" in lowered or "forbidden" in lowered:
                    message = (
                        f"Alpaca denied the {self.settings.market_data_feed.upper()} feed. "
                        "For historical data, keep the default SIP feed if your account permits it; "
                        "otherwise set SIM_DATA_FEED=iex and restart the app."
                    )
                else:
                    safe_detail = detail
                    for credential in (self.settings.alpaca_api_key, self.settings.alpaca_secret_key):
                        if credential:
                            safe_detail = safe_detail.replace(credential, "[hidden]")
                    message = f"Market data load failed: {safe_detail[:240]}"
                self.data_status.set_text(message)
                ui.notify(message, type="negative", timeout=10000)
        finally:
            self.load_button.props(remove="loading")

    def load_demo_data(self) -> None:
        """Load reproducible synthetic data so the simulator works without API keys."""
        self.bars = generate_demo_bars(self.settings.symbols, sessions=min(5, self.settings.sessions_to_load))
        self.corporate_actions = []
        self.is_demo_data = True
        self.is_stale_cache = False
        self._prepare_new_run()
        self._update_price_chart()
        self.data_status.set_text(self._data_message())
        first = next(bar for bar in self.bars if bar.symbol == self.chart_symbol)
        self.price_text.set_text(f"{self.chart_symbol} · ${first.close:,.2f} at first bar")
        self.top_price_detail.set_text(f"{self.chart_symbol} · synthetic replay bars")
        ui.notify("Loaded reproducible synthetic data. No real market data or orders are involved.", type="positive")

    def _prepare_new_run(self) -> None:
        """Reset run controls after data is loaded and make the start action available."""
        if self.engine and not self.engine.is_complete:
            self.engine.pause()
            self.store.set_run_status(self.engine.run_id, "paused")
        self.engine = None
        self.day_label.set_text("Ready to start")
        self.market_clock.set_text("Market clock: --")
        self.top_price_label.set_text("—")
        self.top_price_detail.set_text(f"{self.chart_symbol} · historical replay bars")
        self.session_progress.value = 0
        self.progress_text.set_text(f"{len(group_sessions(self.bars))} sessions · press Start new run")
        can_start = self.is_demo_data or (self._required_symbols_loaded() and self._actions_covered())
        self.start_button.enable() if can_start else self.start_button.disable()

    def _update_price_chart(self) -> None:
        self.chart.options.clear()
        visible_bars = self._visible_chart_bars()
        self.chart.options.update(self._price_chart_options(visible_bars))
        self.chart.update()

    def _visible_chart_bars(self) -> list[Bar]:
        """Reveal only bars the replay has already processed."""
        if not self.engine:
            return []
        return self.engine.processed_bars.get(self.chart_symbol, [])

    def _set_chart_symbol(self, symbol: str) -> None:
        if symbol not in self.settings.symbols:
            return
        self.chart_symbol = symbol
        self._update_price_chart()
        if self.engine:
            price = self.engine.last_prices.get(symbol)
            self.top_price_label.set_text(f"${price:,.2f}" if price is not None else "—")
            self.top_price_detail.set_text(f"{symbol} · historical replay price")
            self.price_text.set_text(f"{symbol} · ${price:,.2f}" if price is not None else f"{symbol} · waiting for bar")

    def start_run(self) -> None:
        if not self.bars:
            ui.notify("Load market data before starting a run.", type="warning")
            return
        if not self.is_demo_data and not self._required_symbols_loaded():
            ui.notify(f"Load bars for all selected assets: {', '.join(self.settings.symbols)}.", type="warning")
            return
        if not self.is_demo_data and not self._actions_covered():
            ui.notify("Load split and dividend history for this period before starting.", type="warning")
            return
        date_start = min(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in self.bars)
        date_end = max(bar.timestamp.astimezone(NEW_YORK).date().isoformat() for bar in self.bars)
        self.engine = SimulationEngine(
            store=self.store,
            bars=self.bars,
            symbol=self.settings.symbols,
            initial_cash=self.settings.initial_cash,
            seconds_per_session=self.settings.seconds_per_session,
            slippage_bps=self.settings.slippage_bps,
            commission_per_order=self.settings.commission_per_order,
            spread_bps=self.settings.spread_bps,
            impact_coefficient=self.settings.impact_coefficient,
            max_impact_bps=self.settings.max_impact_bps,
            fallback_opening_volume=self.settings.fallback_opening_volume,
            fallback_daily_volatility=self.settings.fallback_daily_volatility,
            corporate_actions=[] if self.is_demo_data else self.store.load_corporate_actions(
                self.settings.symbols, date_start, date_end
            ),
        )
        self.engine.set_speed(self.playback_speed)
        self.last_trade_id = 0
        self.last_event_id = 0
        self.metrics_trade_id = -1
        self.trade_win_rates = {}
        self.engine.start()
        self.refresh(force=True)
        ui.notify("New simulation run started.", type="positive")

    def pause_run(self) -> None:
        if self.engine:
            self.engine.pause()
            self.refresh(force=True)

    def step_once(self) -> None:
        if not self.engine:
            ui.notify("Start a run first.", type="warning")
            return
        self.engine.step_once()
        self.refresh(force=True)

    def finish_day(self) -> None:
        if not self.engine:
            ui.notify("Start a run first.", type="warning")
            return
        self.engine.finish_day()
        self.refresh(force=True)

    def set_speed(self, speed: float) -> None:
        self.playback_speed = float(speed)
        if self.engine:
            self.engine.set_speed(self.playback_speed)

    def _on_timer(self) -> None:
        advanced = self.engine.advance_if_due() if self.engine else False
        if advanced:
            self.refresh()

    def refresh(self, force: bool = False) -> None:
        if not self.engine:
            self.data_status.set_text(self._data_message())
            can_start = self.is_demo_data or (self._required_symbols_loaded() and self._actions_covered())
            self.start_button.enable() if can_start else self.start_button.disable()
            return

        engine = self.engine
        price = engine.last_prices.get(self.chart_symbol, 0.0)
        self.top_price_label.set_text(f"${price:,.2f}" if price else "—")
        self.top_price_detail.set_text(f"{self.chart_symbol} · historical replay price")
        self.day_label.set_text(f"{min(engine.day_number, engine.total_days):02d} / {engine.total_days:02d}")
        clock = engine.simulated_time
        if clock:
            ny = clock.astimezone(NEW_YORK)
            ist = clock.astimezone(ZoneInfo("Asia/Kolkata"))
            self.market_clock.set_text(f"{ny:%H:%M} ET  ·  {ist:%H:%M} IST")
        status = "Run complete" if engine.is_complete else ("Running" if engine.is_playing else "Paused")
        self.data_status.set_text(f"{status} · {', '.join(engine.symbols)} · {engine.total_days} sessions · corporate actions applied")
        self.session_progress.value = engine.day_progress
        bars_done = len(engine.current_session) if engine.is_complete else engine.current_bar_index
        bars_today = engine.current_session_bars
        self.progress_text.set_text(
            f"Day {min(engine.day_number, engine.total_days)} of {engine.total_days} · "
            f"{bars_done:,}/{bars_today:,} bars · {engine.day_progress:.0%} through session"
        )
        self.price_text.set_text(f"{self.chart_symbol} · ${price:,.2f}" if price else f"{self.chart_symbol} · waiting for bar")
        self.market_context_text.set_text(
            f"Bot context: {describe_market_context(engine.session_market_context)}"
        )
        visible_bars = self._visible_chart_bars()
        self.chart_hint.set_text(
            f"Day {min(engine.day_number, engine.total_days)} · latest {CHART_WINDOW_BARS} minutes · "
            f"{len(visible_bars):,} replay candles"
        )
        self.chart.options.clear()
        self.chart.options.update(self._price_chart_options(visible_bars))
        self.chart.update()

        for bot_id, account in engine.accounts.items():
            view = self.bot_views[bot_id]
            view["strategy"].set_text(account.strategy_name.removeprefix("Learning → "))
            equity = engine.equity(account)
            pnl = equity - engine.initial_cash
            pnl_pct = pnl / engine.initial_cash * 100
            view["equity"].set_text(f"${equity:,.2f}")
            view["pnl"].set_text(f"{'+' if pnl >= 0 else ''}${pnl:,.2f} · {pnl_pct:+.2f}%")
            view["pnl"].classes(remove="positive negative")
            view["pnl"].classes("positive" if pnl >= 0 else "negative")
            view["drawdown"].set_text(f"Largest fall from a peak: {account.max_drawdown:.2%}")
            cash = max(0.0, account.cash)
            borrowed = max(0.0, -account.cash)
            view["cash"].set_text(f"Cash ${cash:,.2f} · loan ${borrowed:,.2f}")
            holdings = [f"{ticker} {quantity:g}" for ticker, quantity in account.positions.items() if quantity > 0]
            view["shares"].set_text("Holdings: " + (" · ".join(holdings) if holdings else "none"))
            position_value = sum(quantity * engine.last_prices.get(ticker, 0.0)
                                 for ticker, quantity in account.positions.items())
            exposure_ratio = position_value / equity if equity > 0 else 0.0
            view["exposure"].set_text(f"Current exposure ${position_value:,.2f} · {exposure_ratio:.2f}× equity")
            view["action"].set_text(account.latest_action)
            view["progress"].value = max(0.0, min(1.0, equity / (engine.initial_cash * 1.5)))
            view["card"].classes(remove="trade-flash")

        trades = self.store.recent_trades(engine.run_id, 40)
        newest_trade_id = trades[0]["id"] if trades else 0
        if force or newest_trade_id != self.metrics_trade_id:
            self.trade_win_rates = closed_trade_win_rates(self.store.trades_for_run(engine.run_id))
            self.metrics_trade_id = newest_trade_id
        performance_rows = []
        comparison_accounts = [*engine.accounts.items(), ("benchmark", engine.benchmark)]
        for bot_id, account in comparison_accounts:
            equity = engine.equity(account)
            total_return = (equity / engine.initial_cash - 1) * 100 if engine.initial_cash else 0.0
            wins, completed = self.trade_win_rates.get(bot_id, (0, 0))
            win_rate = f"{wins / completed:.0%}" if completed else "—"
            invested_bars = engine.invested_bars.get(bot_id, 0)
            performance_rows.append({
                "account": account.name,
                "return": f"{total_return:+.2f}%",
                "drawdown": f"{account.max_drawdown:.2%}",
                "time": f"{percent_time_in_market(invested_bars, engine.bars_observed):.0f}%",
                "win_rate": win_rate,
            })
        self.performance_table.rows = performance_rows
        self.performance_table.update()

        if force or newest_trade_id != self.last_trade_id:
            rows = [
                {
                    "id": row["id"],
                    "time": datetime.fromisoformat(row["market_time"]).astimezone(NEW_YORK).strftime("%m/%d %H:%M"),
                    "bot": row["bot_name"],
                    "symbol": row["symbol"],
                    "side": row["side"],
                    "qty": row["quantity"],
                    "price": f"${row['price']:,.2f}",
                }
                for row in reversed(trades)
            ]
            self.trade_table.rows = rows
            self.trade_table.update()
            ui.timer(
                0.05,
                lambda: ui.run_javascript(
                    "(() => { const box = document.querySelector('.trade-table .q-table__middle'); "
                    "if (box) box.scrollTop = box.scrollHeight; })();"
                ),
                once=True,
            )
            if newest_trade_id > self.last_trade_id and trades[0]["bot_id"] in self.bot_views:
                newest_bot = trades[0]["bot_id"]
                card = self.bot_views[newest_bot]["card"]
                card.classes("trade-flash")
                ui.timer(0.8, lambda: card.classes(remove="trade-flash"), once=True)
            self.last_trade_id = newest_trade_id

        events = self.store.recent_events(engine.run_id, 30)
        newest_event_id = events[0]["id"] if events else 0
        if force or newest_event_id != self.last_event_id:
            self.bulletin.set_text("\n".join(
                f"{datetime.fromisoformat(row['market_time']).astimezone(NEW_YORK):%H:%M}  {row['message']}"
                for row in events
            ))
            self.last_event_id = newest_event_id

    async def evaluate_holdout(self) -> None:
        if not self.bars:
            ui.notify("Load market data before running the held-out check.", type="warning")
            return
        self.evaluate_button.disable()
        self.evaluation_status.set_text("Running isolated train/test replays. This may take a little while.")
        try:
            result = await asyncio.to_thread(
                run_holdout_evaluation, self.bars, self.settings, self.corporate_actions
            )
            self.evaluation_table.rows = result["rows"]
            self.evaluation_table.update()
            self.evaluation_status.set_text(
                f"Training: {result['training_dates']} ({result['training_sessions']} sessions) · "
                f"test: {result['test_dates']} ({result['test_sessions']} later sessions). "
                "Accounts reset to the same starting cash; test learning is frozen. "
                "One holdout is exploratory evidence, not proof of future profit."
            )
        except Exception as error:
            logging.exception("Held-out evaluation failed")
            self.evaluation_status.set_text(str(error))
            ui.notify(f"Held-out check could not run: {error}", type="negative", timeout=8000)
        finally:
            self.evaluate_button.enable()

    def _price_chart_options(self, bars: list[Bar]) -> dict:
        labels = [bar.timestamp.astimezone(NEW_YORK).strftime("%m/%d %H:%M") for bar in bars]
        candles = [[bar.open, bar.close, bar.low, bar.high] for bar in bars]
        latest_session_length = len(group_sessions(bars)[-1]) if bars else 0
        latest_session_start = max(0, len(bars) - latest_session_length)
        visible_start = max(latest_session_start, len(bars) - CHART_WINDOW_BARS)
        visible_start_percent = 100 * visible_start / len(bars) if bars else 0
        return {
            "backgroundColor": "transparent",
            "animation": True,
            "animationDurationUpdate": 180,
            "tooltip": {"trigger": "axis", "axisPointer": {"type": "cross"}},
            "grid": {"left": 64, "right": 24, "top": 24, "bottom": 72},
            "xAxis": {
                "type": "category",
                "data": labels,
                "boundaryGap": True,
                "axisLabel": {"color": "#91a3ba", "hideOverlap": True},
                "axisLine": {"lineStyle": {"color": "#34445a"}},
            },
            "yAxis": {
                "type": "value",
                "scale": True,
                "axisLabel": {"color": "#91a3ba", "formatter": "${value}"},
                "splitLine": {"lineStyle": {"color": "#233248"}},
            },
            "dataZoom": [
                {"type": "inside", "xAxisIndex": 0, "start": visible_start_percent, "end": 100},
                {"type": "slider", "xAxisIndex": 0, "start": visible_start_percent, "end": 100, "height": 18, "bottom": 12, "borderColor": "#34445a", "textStyle": {"color": "#91a3ba"}},
            ],
            "series": [
                {
                    "name": self.chart_symbol,
                    "type": "candlestick",
                    "data": candles,
                    "itemStyle": {
                        "color": "#64d9a5",
                        "color0": "#ff7c83",
                        "borderColor": "#64d9a5",
                        "borderColor0": "#ff7c83",
                    },
                }
            ],
        }
