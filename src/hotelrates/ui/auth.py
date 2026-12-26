"""Accès par mot de passe (UI_PASSWORD) et jeton d'API (API_TOKEN), dans le fichier .env."""
import asyncio
import hmac
import os

from fastapi.responses import JSONResponse, RedirectResponse
from nicegui import app, ui
from starlette.middleware.base import BaseHTTPMiddleware

_one_at_a_time = asyncio.Lock()


def _is_api(path):
    return path == "/api" or path.startswith("/api/")


def _valid_token(request):
    expected = os.getenv("API_TOKEN", "")
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    return bool(expected) and scheme.lower() == "bearer" and hmac.compare_digest(token.encode(), expected.encode())


class PasswordMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        if path == "/login" or path.startswith("/_nicegui"):
            return await call_next(request)
        if _is_api(path):
            if _valid_token(request) or app.storage.user.get("authenticated"):
                return await call_next(request)
            return JSONResponse(
                {"detail": "Authentification requise"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if app.storage.user.get("authenticated"):
            return await call_next(request)
        return RedirectResponse("/login")


def page():
    password = os.getenv("UI_PASSWORD", "")
    ui.page_title("Connexion · HotelRates")

    async def submit():
        # Une seule tentative à la fois, une seconde par erreur : essayer au hasard devient trop long.
        async with _one_at_a_time:
            right = hmac.compare_digest(field.value.encode(), password.encode())
            if not right:
                await asyncio.sleep(1)
        if right:
            app.storage.user["authenticated"] = True
            ui.navigate.to("/")
        else:
            field.error = "Mot de passe incorrect"

    with ui.column().classes("absolute-center w-[min(360px,90vw)]"), ui.column().classes("card gap-3"):
        ui.label("HotelRates").classes("text-xl font-bold text-primary")
        if not password:
            ui.label("L'accès n'est pas encore protégé, l'interface reste donc fermée.").classes("font-semibold")
            ui.label("Ajouter cette ligne au fichier .env, puis relancer l'interface :")
            ui.code('UI_PASSWORD = "un long mot de passe"', language="ini").classes("w-full")
            return
        field = ui.input("Mot de passe", password=True, password_toggle_button=True).classes("w-full")
        field.props("outlined autofocus autocomplete=current-password").on("keydown.enter", submit)
        ui.button("Se connecter", on_click=submit).props("unelevated no-caps").classes("w-full")
