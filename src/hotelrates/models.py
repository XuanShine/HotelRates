"""Tables de `data/hotelrates.db` : SQLModel pour les hôtels et les réglages, SQL pour les prix.

Attention : ajouter un champ à un modèle ne l'ajoute pas à une table déjà créée, il faut aussi un ALTER TABLE
(voir _upgrade dans database.py).
"""
from sqlmodel import CheckConstraint, Field, SQLModel

ADULTS = (1, 2, 3, 4)  # nombres d'adultes relevés, une page de l'interface chacun

# Tables des prix, écrites sans SQLModel par history.py.
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS prix_concurrents (
    releve_le TEXT NOT NULL,  -- 2026-12-26 15:30:00
    nuit      TEXT NOT NULL,  -- 2027-05-12
    hotel     TEXT NOT NULL,  -- colonne du Sheet : LaPoste, IbisCannes...
    prix      REAL NOT NULL,  -- euros
    source    TEXT NOT NULL   -- direct, xotelo, agoda, trip, ou sheet (repris du Google Sheet)
);
CREATE INDEX IF NOT EXISTS prix_concurrents_par_nuit ON prix_concurrents (nuit, hotel, releve_le);
CREATE TABLE IF NOT EXISTS mes_prix (
    releve_le TEXT NOT NULL,
    nuit      TEXT NOT NULL,
    hotel     TEXT NOT NULL,  -- nom dans clients.yml
    prix      REAL,           -- prix envoyé à WuBook, en euros
    libre     INTEGER,        -- chambres libres
    dispo     INTEGER,        -- chambres en tout
    maj       TEXT,           -- colonne maj du Sheet
    evenement TEXT            -- colonne Evenement du Sheet
);
CREATE INDEX IF NOT EXISTS mes_prix_par_nuit ON mes_prix (nuit, hotel, releve_le);
CREATE TABLE IF NOT EXISTS prix_par_adultes (
    releve_le TEXT NOT NULL,
    nuit      TEXT NOT NULL,
    hotel     TEXT NOT NULL,     -- colonne du Sheet, la mienne comprise
    adultes   INTEGER NOT NULL,  -- 1 à 4. Pour 2, seulement le mien : les autres sont dans prix_concurrents
    prix      REAL,              -- euros. NULL : aucune offre trouvée à ce relevé
    source    TEXT NOT NULL      -- xotelo
);
CREATE INDEX IF NOT EXISTS prix_par_adultes_par_nuit ON prix_par_adultes (nuit, adultes, hotel, releve_le);
COMMIT;
"""


class Hotel(SQLModel, table=True):
    """Mon hôtel, un concurrent, ou un hôtel que je suis seulement."""

    __table_args__ = (
        CheckConstraint("NOT (mon_hotel AND concurrent)", name="mon_hotel_n_est_pas_un_concurrent"),
        CheckConstraint("etoiles BETWEEN 0 AND 5", name="etoiles_de_0_a_5"),
        CheckConstraint("chambres > 0", name="chambres_positives"),
        CheckConstraint("note_booking BETWEEN 0 AND 10", name="note_booking_sur_10"),
        CheckConstraint("note_google BETWEEN 0 AND 5", name="note_google_sur_5"),
    )

    id: str = Field(primary_key=True)
    name: str
    ville: str | None = None  # avec le nom, sert à trouver l'hôtel sur Agoda et Trip.com. None : inconnue
    short: str = Field(unique=True)  # colonne du Sheet, et nom de l'hôtel dans l'historique des prix
    id_tripadvisor: str = Field(unique=True)  # sert à relever les prix sur Xotelo
    url_expedia: str | None = None
    direct: str | None = None  # module de scraper/ qui lit le site de l'hôtel, par exemple « scrape_casabella »

    mon_hotel: bool = False
    concurrent: bool = False  # vrai : compte dans le calcul de mes prix. Faux : prix relevés, sans effet sur les miens

    etoiles: int | None = None  # 0 : non classé. None : inconnu
    chambres: int | None = None
    note_booking: float | None = None  # sur 10
    note_google: float | None = None  # sur 5


class Settings(SQLModel, table=True):
    """Réglages de l'automate, qui les reprend sans redémarrer. Une seule ligne."""

    __tablename__ = "reglages"
    __table_args__ = (
        CheckConstraint("id = 1", name="une_seule_ligne"),
        CheckConstraint("jours_suivis > 0", name="jours_positifs"),
        CheckConstraint("minutes_releve > 0 AND minutes_prix_manquant > 0 AND minutes_adultes > 0 AND minutes_calcul > 0", name="minutes_positives"),
        CheckConstraint("heure_ce_soir GLOB '[01][0-9]:[0-5][0-9]' OR heure_ce_soir GLOB '2[0-3]:[0-5][0-9]'", name="heure_valide"),
        CheckConstraint("prix_min > 0 AND prix_min < prix_max", name="prix_min_sous_prix_max"),
    )

    id: int = Field(default=1, primary_key=True)
    jours_suivis: int = 90  # nuits à venir dont les prix sont relevés au hasard
    minutes_releve: int = 10  # entre deux de ces relevés
    minutes_prix_manquant: int = 10  # entre deux relevés d'un prix manquant, à 30 % près
    minutes_adultes: int = 30  # entre deux nuits relevées pour 1 à 4 adultes
    heure_ce_soir: str = "01:10"  # relevé de tous les prix de ce soir
    minutes_calcul: int = 10  # entre deux calculs de mes prix, envoyés à WuBook
    prix_min: float = 45  # ce qui part vers WuBook est toujours entre ces deux prix, en euros
    prix_max: float = 600
