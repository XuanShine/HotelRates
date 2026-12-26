"""Hôtels et réglages de l'automate, dans la même base que l'historique des prix.

La base fait foi. first_hotels() et first_settings() ne servent qu'à remplir une table vide :
les modifier ensuite ne change rien à une base déjà remplie.
"""
import os
from contextlib import contextmanager

from dotenv import load_dotenv
from loguru import logger
from sqlalchemy import URL, inspect, text
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, SQLModel, create_engine, select

from .models import Hotel, Settings
from .paths import db_path

load_dotenv()

_last_read = {}  # {(base, table): dernières lignes lues}


def first_settings():
    """Réglages d'une base neuve. Les bornes de prix viennent de .env si elles y sont."""
    return Settings(prix_min=float(os.getenv("MIN_PRICE", "45")), prix_max=float(os.getenv("MAX_PRICE", "600")))


def first_hotels():
    """Hôtels d'une base neuve. Notes lues sur Booking et Google le 26/12/2026.

    Étoiles : liste officielle d'Atout France, sauf Ibis Mouans (site d'Accor). Hotel Panorama
    et Hotel de la Poste n'y sont pas.
    """
    return [
        Hotel(id="panorama", name="Hotel Panorama", short="Aroma", id_tripadvisor="g187224-d219923",
              mon_hotel=True, chambres=32, note_booking=7.2, note_google=3.2),
        Hotel(id="laposte", name="Hotel de la Poste", short="LaPoste", id_tripadvisor="g1380878-d2184159",
              concurrent=True, chambres=13, note_booking=7.2, note_google=3.8),
        # Son site est passé d'Octorate à Reservit : direct="scrape_casabella" ne trouve plus de prix.
        Hotel(id="casabella", name="Hotel Casabella", short="Casabella", id_tripadvisor="g666506-d6869362",
              concurrent=True, etoiles=3, chambres=20, note_booking=8.7, note_google=4.5),
        Hotel(id="bestwestern", name="Best Western Grasse", short="BestWestern", id_tripadvisor="g187224-d248537",
              concurrent=True, etoiles=4, chambres=64, note_booking=8.2, note_google=4.1),
        Hotel(id="bnbmouans", name="BnB Hotel Mouans Sartoux", short="BnBMouans", id_tripadvisor="g666506-d1071475",
              concurrent=True, etoiles=2, chambres=92, note_booking=7.7, note_google=3.4),
        Hotel(id="ibisbudgetcannes", name="Ibis Budget Cannes Centre", short="IbisCannes", id_tripadvisor="g187221-d584620",
              concurrent=True, etoiles=2, chambres=102, note_booking=7.3, note_google=3.7),
        Hotel(id="ibismouans", name="Ibis Mouans Sartoux", short="IbisMouans", id_tripadvisor="g666506-d1200941",
              concurrent=True, etoiles=3, chambres=70, note_booking=7.9, note_google=4.1),
        Hotel(id="bellaudiere", name="Hotel Bellaudiere", short="Bellaudiere", id_tripadvisor="g187224-d219924",
              concurrent=True, etoiles=2, chambres=14, note_booking=8.3, note_google=4.4),
        Hotel(id="espritdazur", name="Hotel Esprit d'Azur Nice", short="EspritDAzur", id_tripadvisor="g187234-d197206",
              concurrent=False, etoiles=3, chambres=37, note_booking=8.9, note_google=4.5),
    ]


@contextmanager
def open_session():
    """Session SQLModel pour modifier la base, enregistrée à la sortie du `with` s'il n'y a pas d'erreur."""
    db_path().parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(db_path())), connect_args={"timeout": 30})
    try:
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            if session.exec(select(Hotel)).first() is None:
                session.add_all(first_hotels())
            if session.exec(select(Settings)).first() is None:
                session.add(first_settings())
            session.commit()
            yield session
            session.commit()
    finally:
        engine.dispose()


@logger.catch(message="Hôtels et réglages non enregistrés dans la base")
def fill_database():
    """Crée les tables et les remplit, si ce n'est pas déjà fait."""
    with open_session():
        pass


def _read(model, first_rows):
    """Lignes d'une table, dans l'ordre d'ajout.

    Les valeurs de départ tant qu'elle n'est pas remplie. Une base illisible n'arrête pas les prix :
    ce sont alors les dernières lignes lues.
    """
    rows = []
    if db_path().exists():
        address = URL.create("sqlite", database=db_path().absolute().as_uri(), query={"mode": "ro", "uri": "true"})
        engine = create_engine(address, connect_args={"timeout": 30})
        try:
            if inspect(engine).has_table(model.__tablename__):
                with Session(engine) as session:
                    rows = _last_read[db_path(), model] = session.exec(select(model).order_by(text("rowid"))).all()
        except DBAPIError as e:
            logger.error(f"Table {model.__tablename__} illisible, dernières valeurs connues gardées: {e.orig}")
            rows = _last_read.get((db_path(), model))
        finally:
            engine.dispose()
    return rows or first_rows()


def read_settings():
    return _read(Settings, lambda: [first_settings()])[0]


def read_hotels():
    """Le mien, mes concurrents, et ceux que je suis seulement."""
    return _read(Hotel, first_hotels)


def competitors():
    """Colonnes du Sheet qui comptent dans le calcul de mes prix."""
    return [hotel.short for hotel in read_hotels() if hotel.concurrent]


def followed():
    """{colonne du Sheet: identifiant TripAdvisor} des hôtels dont les prix sont relevés."""
    return {hotel.short: hotel.id_tripadvisor for hotel in read_hotels() if not hotel.mon_hotel}


def direct_scraper(short):
    """Module qui lit le site de cet hôtel, None s'il n'y en a pas."""
    return next((hotel.direct for hotel in read_hotels() if hotel.short == short), None)
