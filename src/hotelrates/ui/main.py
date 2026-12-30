"""Démarrage de l'interface : python run_ui.py, puis http://127.0.0.1:8080"""
import os
import secrets
import sys
import tempfile

from loguru import logger

# Relancer l'interface redemande le mot de passe : les sessions n'ont pas à rester dans le projet.
_sessions = tempfile.TemporaryDirectory(prefix="hotelrates-ui-")
os.environ.setdefault("NICEGUI_STORAGE_PATH", _sessions.name)  # lu à l'import de nicegui

from nicegui import app, ui

from .. import api
from ..database import fill_database
from . import (
    analysis_page, auth, automation_page, dashboard_page, events_page, fetch_page, history_page, prices_page,
    settings_page, strategies_page, strips_page, theme,
)


def main():
    logger.remove()
    logger.add(sys.stdout, diagnose=False)  # sinon une erreur WuBook affiche le jeton dans les logs
    # L'interface peut démarrer avant l'automate : sans cette migration, lire une base sans colonne ville afficherait first_hotels().
    fill_database()
    theme.setup()
    app.add_middleware(auth.PasswordMiddleware)
    app.mount("/api", api.api)
    ui.page("/login")(auth.page)
    ui.page("/")(dashboard_page.page)
    ui.page("/analyse")(analysis_page.page)
    ui.page("/dashboard-3")(strips_page.page)
    ui.page("/prix")(prices_page.page)
    ui.page("/strategies")(strategies_page.page)
    ui.page("/historique")(history_page.page)
    ui.page("/recuperer")(fetch_page.page)
    ui.page("/evenements")(events_page.page)
    ui.page("/automate")(automation_page.page)
    ui.page("/parametres/hotel")(settings_page.my_hotel_page)
    ui.page("/parametres/hotels")(settings_page.hotels_page)
    ui.page("/parametres/wubook")(settings_page.wubook_page)
    ui.page("/parametres/reglages")(settings_page.other_settings_page)
    ui.run(
        host=os.getenv("UI_HOST", "127.0.0.1"),
        port=int(os.getenv("UI_PORT", "8080")),
        title="HotelRates",
        favicon="🏨",
        language="fr",
        storage_secret=secrets.token_hex(32),
        reconnect_timeout=30,
        reload=False,
        show=False,
    )


if __name__ == "__main__":
    main()
