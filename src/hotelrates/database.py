"""Hôtels, réglages et événements de l'automate, dans la même base que l'historique des prix.

La base fait foi. first_hotels(), first_settings() et first_events() ne servent qu'à remplir une table vide :
les modifier ensuite ne change rien à une base déjà remplie.
"""
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime

from dotenv import load_dotenv
from loguru import logger
from sqlalchemy import URL, event, inspect, text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, SQLModel, create_engine, select

from .events import public_holidays
from .first_events import first_events
from .models import Evenement, Hotel, Settings, TypeChambre, WUBOOK
from .paths import db_path

load_dotenv()

_last_read = {}  # {(base, table): dernières lignes lues}
_OLD_TABLES = ("prix_concurrents", "prix_par_adultes", "mes_prix")


def first_settings():
    """Réglages d'une base neuve. Les bornes de prix viennent de .env si elles y sont."""
    return Settings(prix_min=float(os.getenv("MIN_PRICE", "45")), prix_max=float(os.getenv("MAX_PRICE", "600")))


def first_hotels():
    """Hôtels d'une base neuve. Notes lues sur Booking et Google le 26/12/2026.

    Étoiles : liste officielle d'Atout France, sauf Ibis Mouans (site d'Accor). Hotel Panorama
    et Hotel de la Poste n'y sont pas.
    """
    return [
        Hotel(id="panorama", name="Hotel Panorama", ville="Grasse", short="Aroma", id_tripadvisor="g187224-d219923",
              mon_hotel=True, chambres=32, note_booking=7.2, note_google=3.2),
        Hotel(id="laposte", name="Hotel de la Poste", ville="Peymeinade", short="LaPoste", id_tripadvisor="g1380878-d2184159",
              concurrent=True, chambres=13, note_booking=7.2, note_google=3.8),
        # Son site est passé d'Octorate à Reservit : direct="scrape_casabella" ne trouve plus de prix.
        Hotel(id="casabella", name="Hotel Casabella", ville="Mouans-Sartoux", short="Casabella", id_tripadvisor="g666506-d6869362",
              concurrent=True, etoiles=3, chambres=20, note_booking=8.7, note_google=4.5),
        Hotel(id="bestwestern", name="Best Western Grasse", ville="Grasse", short="BestWestern", id_tripadvisor="g187224-d248537",
              concurrent=True, etoiles=4, chambres=64, note_booking=8.2, note_google=4.1),
        Hotel(id="bnbmouans", name="BnB Hotel Mouans Sartoux", ville="Mouans-Sartoux", short="BnBMouans", id_tripadvisor="g666506-d1071475",
              concurrent=True, etoiles=2, chambres=92, note_booking=7.7, note_google=3.4),
        Hotel(id="ibisbudgetcannes", name="Ibis Budget Cannes Centre", ville="Cannes", short="IbisCannes", id_tripadvisor="g187221-d584620",
              concurrent=True, etoiles=2, chambres=102, note_booking=7.3, note_google=3.7),
        Hotel(id="ibismouans", name="Ibis Mouans Sartoux", ville="Mouans-Sartoux", short="IbisMouans", id_tripadvisor="g666506-d1200941",
              concurrent=True, etoiles=3, chambres=70, note_booking=7.9, note_google=4.1),
        Hotel(id="bellaudiere", name="Hotel Bellaudiere", ville="Grasse", short="Bellaudiere", id_tripadvisor="g187224-d219924",
              concurrent=True, etoiles=2, chambres=14, note_booking=8.3, note_google=4.4),
        Hotel(id="espritdazur", name="Hotel Esprit d'Azur Nice", ville="Nice", short="EspritDAzur", id_tripadvisor="g187234-d197206",
              concurrent=False, etoiles=3, chambres=37, note_booking=8.9, note_google=4.5),
    ]


def _add_events(session):
    """Ajoute les événements de départ s'il n'y en a aucun, puis les jours fériés des années qui manquent."""
    rows = []
    if session.exec(select(Evenement).where(Evenement.type != "ferie")).first() is None:
        rows.extend(first_events())
    this_year = datetime.now().year
    last = session.exec(
        select(Evenement.premiere_nuit).where(Evenement.type == "ferie").order_by(Evenement.premiere_nuit.desc())
    ).first()
    first_year = int(last[:4]) + 1 if last else this_year - 1
    for year in range(first_year, this_year + 3):
        rows.extend(public_holidays(year))
    if rows:
        session.connection().execute(
            insert(Evenement).on_conflict_do_nothing(),
            [row.model_dump(exclude={"id"}) for row in rows],
        )


def _read_url():
    return URL.create("sqlite", database=db_path().absolute().as_uri(), query={"mode": "ro", "uri": "true"})


def _open_to_write():
    """La base, ouverte en écriture. Chaque transaction la réserve dès son début : l'automate et l'interface,
    qui démarrent ensemble, passent l'un après l'autre.
    """
    engine = create_engine(URL.create("sqlite", database=str(db_path())), connect_args={"timeout": 30})
    # sqlite3 n'ouvre pas de transaction avant CREATE ou ALTER TABLE : c'est SQLAlchemy qui s'en charge.
    event.listen(engine, "connect", lambda connection, _: setattr(connection, "isolation_level", None))
    event.listen(engine, "begin", lambda connection: connection.exec_driver_sql("BEGIN IMMEDIATE"))
    return engine


def _upgrade(connection):
    """Ajoute à une base plus ancienne les colonnes que create_all n'ajoute pas."""
    def lacks(table, column):
        return column not in {found["name"] for found in inspect(connection).get_columns(table)}

    if lacks("hotel", "ville"):
        connection.execute(text("ALTER TABLE hotel ADD COLUMN ville VARCHAR"))
        connection.execute(
            text("UPDATE hotel SET ville = :ville WHERE id_tripadvisor = :id_tripadvisor"),
            [{"ville": hotel.ville, "id_tripadvisor": hotel.id_tripadvisor} for hotel in first_hotels()],
        )
    if lacks("reglages", "minutes_adultes"):
        connection.execute(text("ALTER TABLE reglages ADD COLUMN minutes_adultes INTEGER NOT NULL DEFAULT 30"))


def _copy_database(reason):
    """Copie de sauvegarde à côté de la base, avant de modifier ses prix. Renvoie son chemin."""
    copy_path = db_path().with_name(f"hotelrates-avant-{reason}-{datetime.now():%Y-%m-%d-%H%M%S}.db")
    existed = copy_path.exists()
    try:
        with (
            closing(sqlite3.connect(f"{db_path().absolute().as_uri()}?mode=ro", uri=True, timeout=30)) as source,
            closing(sqlite3.connect(copy_path)) as destination,
        ):
            source.backup(destination)
    except Exception:
        if not existed and copy_path.is_file():
            copy_path.unlink(missing_ok=True)
        raise
    return copy_path


def _merge_old_tables(connection):
    """Fusionne les anciennes tables de prix dans prixhotel et etatnuit, après une copie de sauvegarde.

    Renvoie True si elle a fusionné, False sinon.
    """
    existing = set(inspect(connection).get_table_names())
    present = [table for table in _OLD_TABLES if table in existing]
    if not present:
        return False

    copy_path = _copy_database("fusion")

    copied = 0
    if "prix_concurrents" in existing:
        copied += connection.execute(text(
            "INSERT OR REPLACE INTO prixhotel (releve_le, nuit, hotel, prix, source, adulte) "
            "SELECT releve_le, nuit, hotel, prix, source, 2 FROM prix_concurrents ORDER BY rowid"
        )).rowcount
    if "prix_par_adultes" in existing:
        copied += connection.execute(text(
            "INSERT OR REPLACE INTO prixhotel (releve_le, nuit, hotel, prix, source, adulte) "
            "SELECT releve_le, nuit, hotel, prix, source, adultes FROM prix_par_adultes ORDER BY rowid"
        )).rowcount
    if "mes_prix" in existing:
        copied += connection.execute(text(
            "INSERT OR REPLACE INTO prixhotel (releve_le, nuit, hotel, prix, source, adulte) "
            "SELECT releve_le, nuit, hotel, prix, :source, 2 FROM mes_prix "
            "WHERE prix IS NOT NULL ORDER BY rowid"
        ), {"source": WUBOOK}).rowcount
        connection.execute(text(
            "INSERT OR REPLACE INTO etatnuit (releve_le, nuit, hotel, libre, dispo, maj, evenement) "
            "SELECT releve_le, nuit, hotel, libre, dispo, maj, evenement FROM mes_prix ORDER BY rowid"
        ))
    for table in present:
        connection.execute(text(f"DROP TABLE {table}"))
    logger.info(f"Anciennes tables fusionnées : {copied} prix repris (copie : {copy_path.name})")
    return True


def _add_vat_to_old_prices(connection, copied):
    """Ajoute une seule fois la TVA (10 %) aux prix relevés hors taxes sur Xotelo jusqu'au 27/12/2026.

    Les prix « sheet » en font partie : l'automate les avait lus sur Xotelo avant de les écrire dans le Sheet.
    `user_version`, un nombre libre gardé par SQLite dans la base, vaut 1 une fois l'ajout fait.
    `copied` : la base vient déjà d'être copiée par _merge_old_tables.
    """
    if connection.exec_driver_sql("PRAGMA user_version").scalar():
        return
    old_prices = "source IN ('xotelo', 'sheet') AND prix IS NOT NULL"
    if connection.execute(text(f"SELECT 1 FROM prixhotel WHERE {old_prices} LIMIT 1")).first():
        copy = "" if copied else f" (copie : {_copy_database('tva').name})"
        count = connection.execute(text(f"UPDATE prixhotel SET prix = ROUND(ROUND(prix * 1.1, 2)) WHERE {old_prices}")).rowcount
        logger.info(f"TVA ajoutée à {count} anciens prix{copy}")
    connection.exec_driver_sql("PRAGMA user_version = 1")


@contextmanager
def open_session():
    """Session SQLModel pour modifier la base, enregistrée à la sortie du `with` s'il n'y a pas d'erreur."""
    db_path().parent.mkdir(parents=True, exist_ok=True)
    engine = _open_to_write()
    try:
        with engine.begin() as connection:
            SQLModel.metadata.create_all(connection)
            _upgrade(connection)
            merged = _merge_old_tables(connection)
            _add_vat_to_old_prices(connection, copied=merged)
        with Session(engine) as session:
            if session.exec(select(Hotel)).first() is None:
                session.add_all(first_hotels())
            if session.exec(select(Settings)).first() is None:
                session.add(first_settings())
            _add_events(session)
            session.commit()
            yield session
            session.commit()
    finally:
        engine.dispose()


@contextmanager
def open_to_read():
    """Connexion SQLAlchemy en lecture seule, ou base en mémoire vide tant que la base n'existe pas."""
    if db_path().exists() and db_path().stat().st_size:
        engine = create_engine(_read_url(), connect_args={"timeout": 30})
    else:
        engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            yield connection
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
        engine = create_engine(_read_url(), connect_args={"timeout": 30})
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


def my_hotel():
    """Mon hôtel."""
    return next(hotel for hotel in read_hotels() if hotel.mon_hotel)


def competitors():
    """Colonnes du Sheet qui comptent dans le calcul de mes prix."""
    return [hotel.short for hotel in read_hotels() if hotel.concurrent]


def followed():
    """{colonne du Sheet: identifiant TripAdvisor} des hôtels dont les prix sont relevés."""
    return {hotel.short: hotel.id_tripadvisor for hotel in read_hotels() if not hotel.mon_hotel}


def find_hotel(short):
    """L'hôtel de cette colonne du Sheet, None s'il n'est pas dans la base."""
    return next((hotel for hotel in read_hotels() if hotel.short == short), None)


def read_rooms():
    """Types de chambres WuBook : chaque chambre réelle par nom, suivie de ses chambres virtuelles."""
    rooms = _read(TypeChambre, list)
    by_id = {room.id: room for room in rooms}

    def order(room):
        parent = by_id.get(room.parent)
        if parent is None:
            return (room.parent is not None, room.nom.casefold(), room.id, 0, "", 0)
        return (False, parent.nom.casefold(), parent.id, 1, room.nom.casefold(), room.id)

    return sorted(rooms, key=order)


def read_events():
    """Événements, jours fériés et vacances par première nuit, puis par nom."""
    return sorted(_read(Evenement, list), key=lambda event: (event.premiere_nuit, event.nom))
