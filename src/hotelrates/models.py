"""Tables de `data/hotelrates.db` (SQLModel).

Attention : ajouter un champ à un modèle ne l'ajoute pas à une table déjà créée, il faut aussi un ALTER TABLE
(voir _upgrade dans database.py).
"""
from sqlmodel import CheckConstraint, Field, PrimaryKeyConstraint, SQLModel, UniqueConstraint

ADULTS = (1, 2, 3, 4)  # nombres d'adultes relevés, un onglet du Dashboard chacun
WUBOOK = "wubook"  # source de mon prix envoyé à WuBook, pour 2 adultes
WUBOOK_READ = "wubook-lu"  # source de mon prix lu dans WuBook, pour 1 à 4 adultes, dans les types de chambres choisis page « Synchro WuBook »
BOOKING = "booking"  # source de mon prix public lu sur la page Booking de mon hôtel, pour 1 à 4 adultes
MY_SOURCES = (WUBOOK, WUBOOK_READ)  # les autres sources donnent des prix publics
STRATEGIES = {"v1": "V1", "prevision": "Prévision"}


class PrixHotel(SQLModel, table=True):
    """Un prix relevé chez un hôtel, pour une nuit et X adultes."""

    # Rangée par nuit, sans rowid : 4 fois moins de place, et les pages lisent toujours par nuit.
    __table_args__ = (PrimaryKeyConstraint("nuit", "hotel", "adulte", "releve_le"), {"sqlite_with_rowid": False})

    releve_le: str = Field(primary_key=True)  # 2026-12-26 15:30:00, heure de Paris
    nuit: str = Field(primary_key=True)  # 2027-05-12
    hotel: str = Field(primary_key=True)  # Hotel.short
    prix: float | None = None  # euros, TVA comprise, sans la taxe de séjour. Vide : aucune offre à ce relevé, hôtel complet ou fermé
    source: str  # wubook, wubook-lu, booking, direct, xotelo, agoda, trip, ou sheet (repris de l'ancien Google Sheet)
    adulte: int = Field(primary_key=True)


class EtatNuit(SQLModel, table=True):
    """Chambres libres, règle et événement d'une de mes nuits : une ligne quand l'un d'eux change."""

    __table_args__ = (PrimaryKeyConstraint("nuit", "hotel", "releve_le"), {"sqlite_with_rowid": False})

    releve_le: str = Field(primary_key=True)  # 2026-12-26 15:30:00, heure de Paris
    nuit: str = Field(primary_key=True)  # 2027-05-12
    hotel: str = Field(primary_key=True)  # Hotel.short
    libre: int | None = None  # chambres libres
    dispo: int | None = None  # chambres en tout
    maj: str | None = None  # règle de prix utilisée ce jour-là
    evenement: str | None = None  # libellé affiché ce jour-là


class ChoixNuit(SQLModel, table=True):
    """Règle et note d'une nuit, choisies dans l'interface.

    Table à part d'`EtatNuit` : l'automate réécrit `etatnuit` après son calcul et effacerait
    un choix fait pendant ce temps.
    """

    __tablename__ = "choixnuit"

    nuit: str = Field(primary_key=True)  # 2027-05-12
    maj: str | None = None  # règle de prix
    note: str | None = None  # texte libre
    modifie_le: str  # 2026-12-26 15:30:00, heure de Paris


class Demande(SQLModel, table=True):
    """Une mise à jour demandée avec le bouton."""

    __tablename__ = "demande"

    demandee_le: str = Field(primary_key=True)  # 2026-12-26 15:30:00, heure de Paris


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
    short: str = Field(unique=True)  # nom court, et nom de l'hôtel dans l'historique des prix
    id_tripadvisor: str = Field(unique=True)  # sert à relever les prix sur Xotelo
    url_expedia: str | None = None
    url_booking: str | None = None  # page de mon hôtel sur Booking, où mes prix sont lus
    direct: str | None = None  # module de scraper/ et identifiant de l'hôtel sur son site, par exemple « scrape_reservit:233/477513 »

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
        CheckConstraint("jours_vente > 0", name="jours_vente_positifs"),
        CheckConstraint("minutes_releve > 0 AND minutes_prix_manquant > 0 AND minutes_adultes > 0 AND minutes_calcul > 0", name="minutes_positives"),
        CheckConstraint("heure_ce_soir GLOB '[01][0-9]:[0-5][0-9]' OR heure_ce_soir GLOB '2[0-3]:[0-5][0-9]'", name="heure_valide"),
        CheckConstraint("prix_min > 0 AND prix_min < prix_max", name="prix_min_sous_prix_max"),
        CheckConstraint("strategie IN ('v1', 'prevision')", name="strategie_connue"),
    )

    id: int = Field(default=1, primary_key=True)
    jours_suivis: int = 90  # nuits à venir dont les prix sont relevés
    jours_vente: int = 365  # nuits à venir dont le prix est calculé et envoyé
    minutes_releve: int = 10  # entre deux relevés du prix le plus ancien
    minutes_prix_manquant: int = 10  # entre deux relevés d'un prix manquant, à 30 % près
    minutes_adultes: int = 30  # entre deux nuits relevées pour 1 à 4 adultes
    heure_ce_soir: str = "01:10"  # relevé de tous les prix de ce soir
    minutes_calcul: int = 10  # entre deux calculs de mes prix, envoyés à WuBook
    prix_min: float = 45  # ce qui part vers WuBook est toujours entre ces deux prix, en euros
    prix_max: float = 600
    strategie: str = "v1"  # stratégie appliquée : ses prix partent vers WuBook
    strategies_affichees: str = "v1,prevision"  # stratégies comparées sur la page Stratégies

    @property
    def shown_strategies(self):
        """Clés des stratégies affichées, dans l'ordre de STRATEGIES."""
        chosen = {key.strip() for key in (self.strategies_affichees or "").split(",")}
        return [key for key in STRATEGIES if key in chosen]


class TypeChambre(SQLModel, table=True):
    """Un type de chambre de WuBook, téléchargé depuis la page « Synchro WuBook »."""

    __table_args__ = (
        CheckConstraint("synchro_adulte BETWEEN 1 AND 4", name="synchro_de_1_a_4_adultes"),
    )

    id: int = Field(primary_key=True)  # identifiant WuBook
    nom: str
    code: str  # nom court dans WuBook
    personnes: int  # enfants compris
    adultes: int
    enfants: int = 0
    parent: int | None = None  # chambre dont elle partage les disponibilités ; vide : chambre réelle
    prix_lie: int | None = None  # chambre dont elle suit le prix : WuBook ignore les prix qu'on lui envoie
    synchro_adulte: int | None = None  # 1 à 4 : mon prix pour ce nombre d'adultes est lu dans cette chambre ; vide : pas choisi. Rien n'y est envoyé
    telecharge_le: str  # 2026-12-26 15:30:00


class Evenement(SQLModel, table=True):
    """Un événement, un jour férié ou des vacances scolaires : une ligne par édition."""

    __table_args__ = (
        UniqueConstraint("nom", "premiere_nuit", name="une_ligne_par_edition"),
        CheckConstraint("premiere_nuit <= derniere_nuit", name="nuits_dans_l_ordre"),
        CheckConstraint("importance BETWEEN 1 AND 3", name="importance_de_1_a_3"),
        CheckConstraint("type IN ('evenement', 'ferie', 'vacances')", name="type_connu"),
    )

    id: int | None = Field(default=None, primary_key=True)
    type: str = "evenement"  # evenement, ferie (ajouté chaque année par l'automate) ou vacances (scolaires)
    nom: str  # « MIPIM », sans l'année : le même nom relie les éditions entre elles. La zone des vacances en fait partie quand elle compte (« Vacances d'hiver zone B »)
    ville: str | None = None  # Cannes, Grasse… Vide : partout, comme un jour férié
    premiere_nuit: str  # 2027-03-14. Des nuits, pas des jours : on dort la veille d'un salon
    derniere_nuit: str  # 2027-03-18
    importance: int = 2  # 1 faible, 2 moyenne, 3 forte : l'effet sur mon hôtel, pas la taille de l'événement
    confirme: bool = False  # faux : dates estimées d'après une autre année
    regle: str | None = None  # règle de prix proposée, au format de `maj` : [250, 500]. Jamais appliquée seule
    source: str | None = None  # page où vérifier les dates
    note: str | None = None


class SejourPms(SQLModel, table=True):
    """Une chambre réservée, lue dans le PMS, sans aucun nom de client."""

    __tablename__ = "sejourpms"
    __table_args__ = (PrimaryKeyConstraint("source", "reservation", "rang"), {"sqlite_with_rowid": False})

    source: str = Field(primary_key=True)  # pms, ou wubook : annulations d'avant le PMS, importées une fois
    reservation: int = Field(primary_key=True)
    rang: int = Field(primary_key=True)  # 0, 1, 2… dans la réservation
    chambre: str | None = None
    chambre_2c: bool = False  # chambre du type vendu par l'automate (2C)
    arrivee: str  # 2027-05-12
    depart: str
    reserve_le: str  # 2026-12-26 15:30:00, heure de Paris
    annule_le: str | None = None
    montant: float | None = None  # euros, pour tout le séjour


class PrixStrategie(SQLModel, table=True):
    """Prix calculé par chaque stratégie pour une nuit, au dernier calcul de chaque jour."""

    __tablename__ = "prixstrategie"
    __table_args__ = (PrimaryKeyConstraint("nuit", "strategie", "jour"), {"sqlite_with_rowid": False})

    nuit: str = Field(primary_key=True)  # 2027-05-12
    strategie: str = Field(primary_key=True)  # v1, prevision
    jour: str = Field(primary_key=True)  # 2026-12-26
    calcule_le: str  # 2026-12-26 15:30:00, heure de Paris
    base: float | None = None  # prix avant la règle de la nuit ; vide pour la V1
    prix: float | None = None
    raison: str
