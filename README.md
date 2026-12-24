> 📊 **free trading signals — daily picks** · [daily picks](https://194-242-56-10.sslip.io/m/gh)

<h1 align="center">Market Arena</h1>

<p align="center">A historical market lab for learning trading bots.</p>
<p align="center">Python  ·  NiceGUI  ·  SQLite  ·  Alpaca market data</p>

<p align="center">
  <a href="#what-it-is">Overview</a> ·
  <a href="#final-aim">Project aim</a> ·
  <a href="#install">Install</a> ·
  <a href="#where-it-is-right-now-and-how-it-works">Current state</a> ·
  <a href="#future-additions">Roadmap</a>
</p>

---

## What it is

Market Arena is a local Python project that replays historical stock-market data and lets four learning bots trade the same market through separate virtual accounts. It is meant for exploring how trading rules behave over time. It does not place real orders or use real money.

## Final aim

The goal is to grow Market Arena into a quant machine-learning project where bots learn from previous market experience, retain useful knowledge between experiments, and make decisions aimed at growing their accounts.

The project should make those results meaningful: bots will be compared on dates they did not train on, against simple benchmarks, with trading costs and risk included. Profit is the objective, not a promise.

## Install

**Requirements:** Python 3.11 or newer. Clone or download the repository, then run these commands from its folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

On macOS or Linux, activate the environment with `source .venv/bin/activate`.

Open [http://127.0.0.1:8080](http://127.0.0.1:8080). Select **Load demo data** to try the app without credentials. To use Alpaca data, create an .env file, add your API key and secret, then select **Load market data**.

## Where it is right now and how it works

The current version is a working historical-replay prototype. By default, it loads 120 market sessions for SPY, QQQ, and IWM. Alpaca provides the historical price bars and split/dividend records; locally generated synthetic data is available for an offline demo. Market data and run history are stored in `data/market_arena.sqlite3`.

```mermaid
flowchart LR
    D[Historical bars] --> R[Replay engine]
    R --> B[Four learning bots]
    B --> A[Separate virtual accounts]
    R --> U[Dashboard]
    A --> U
    B --> E[Held-out evaluation]
```

Each bot starts with the same cash and can choose from a shared menu: moving-average trend, trend-filtered pullback, breakout, buy-and-hold, or cash. A lightweight learning method compares strategy outcomes in broad trend and volatility conditions and uses those results to guide later choices during that run. Its memory currently resets when a new run starts.

The replay uses completed daily bars for decisions and simulates fills at the next session's open. It estimates slippage, spread, and market impact, and applies split and dividend events. These are educational approximations, not exact broker execution. The held-out check trains on earlier sessions and evaluates on later sessions when at least 100 sessions are loaded.

Bots currently use price and corporate-action data only. They do not receive company news, merger announcements, or other event information as decision inputs. Historical results do not predict or guarantee future performance.

## Future additions

- Select the exact historical start and end dates for a run, with earlier data available to initialize indicators.
- Save and load bot learning memory across runs, independently of each run's virtual account balance.
- Strengthen chronological evaluation, benchmarks, and reporting of returns and risk.
- Add timestamped company events and news, making sure bots only see information that was public at the simulated time.
- Expand the asset universe and improve assumptions about liquidity, trading costs, and execution.

## The UI is temporary

The current dashboard is a functional prototype. Its layout, styling, and animations are temporary and will be refined as the project develops.


---

**📡 free trading signals — daily picks** → https://194-242-56-10.sslip.io/m/gh
