# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Run the local Market Arena dashboard with: python main.py"""

from nicegui import ui

from dashboard import Dashboard
from database import Store
from settings import DATABASE_PATH, load_settings


def main() -> None:
    settings = load_settings()
    store = Store(DATABASE_PATH)
    Dashboard(settings, store).build()
    ui.run(title="Market Arena", host="127.0.0.1", port=8080, reload=False)


if __name__ in {"__main__", "__mp_main__"}:
    main()
