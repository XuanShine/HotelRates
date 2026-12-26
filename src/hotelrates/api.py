"""API HTTP (FastAPI), montée sous `/api` dans l'interface web.

Lit et ajoute des relevés dans `PrixHotel` via les mêmes requêtes que les pages.
"""
from datetime import date, datetime
from typing import Annotated

from fastapi import Body, Depends, FastAPI, HTTPException, Query
from fastapi.security import HTTPBearer
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError

from . import history
from .database import read_hotels, read_rooms
from .limits import MAX_COMPETITOR_PRICE
from .models import Hotel, MY_SOURCES, PrixHotel, TypeChambre

FIRST_DATE = date(2020, 1, 1)

api = FastAPI(
    title="HotelRates",
    description=(
        "Accès aux relevés de prix (`PrixHotel`) et à la liste des hôtels. "
        "Un `prix` null signifie qu'aucune offre n'était disponible à ce relevé (hôtel complet ou fermé). "
        "L'accès demande la session de l'interface ou un jeton `Authorization: Bearer <API_TOKEN>`."
    ),
    docs_url="/docs",
    redoc_url=None,
    dependencies=[Depends(HTTPBearer(auto_error=False))],
)


def _local_time(moment: datetime) -> datetime:
    """Convertit une date avec fuseau en heure locale, sans fuseau."""
    if moment.tzinfo is not None:
        return moment.astimezone().replace(tzinfo=None)
    return moment


def _max_night() -> date:
    today = date.today()
    try:
        return today.replace(year=today.year + 3)
    except ValueError:
        return today.replace(year=today.year + 3, day=28)


class NouveauPrix(BaseModel):
    """Un relevé de prix à ajouter dans l'historique."""

    nuit: date = Field(..., description="Date de la nuit (AAAA-MM-JJ), entre le 01/01/2020 et 3 ans après aujourd'hui")
    hotel: str = Field(..., description="Nom court de l'hôtel (`Hotel.short`)")
    prix: float | None = Field(
        ...,
        gt=0,
        le=MAX_COMPETITOR_PRICE,
        description="Prix en euros, ou null si aucune offre n'était disponible (hôtel complet ou fermé)",
    )
    source: str = Field(
        ...,
        pattern=r"^[a-z0-9-]{2,20}$",
        description="Origine du relevé (2 à 20 lettres minuscules, chiffres ou tirets ; « wubook » et « wubook-lu » sont réservées à l'automate)",
    )
    adulte: int = Field(default=2, ge=1, le=4, description="Nombre d'adultes (1 à 4, 2 par défaut)")
    releve_le: datetime | None = Field(
        default=None,
        description="Date et heure du relevé (à partir de 2020, pas dans le futur ; maintenant par défaut, convertie en heure locale si un fuseau est fourni)",
    )

    @field_validator("nuit")
    @classmethod
    def check_nuit(cls, value: date) -> date:
        latest = _max_night()
        if value < FIRST_DATE or value > latest:
            raise ValueError(f"La nuit doit être comprise entre le 01/01/2020 et le {latest:%d/%m/%Y}")
        return value

    @field_validator("source")
    @classmethod
    def refuse_wubook(cls, value: str) -> str:
        if value in MY_SOURCES:
            raise ValueError(f"La source « {value} » est réservée à l'automate")
        return value

    @field_validator("releve_le")
    @classmethod
    def check_releve_le(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        now = datetime.now()
        # L'année est vérifiée avant la conversion de fuseau, qui peut déborder sur 0001 ou 9999.
        if value.year < FIRST_DATE.year:
            raise ValueError("La date de relevé doit être à partir de 2020")
        if value.year > now.year + 1:
            raise ValueError("La date de relevé ne peut pas être dans le futur")
        local = _local_time(value)
        if local < datetime(FIRST_DATE.year, 1, 1):
            raise ValueError("La date de relevé doit être à partir de 2020")
        if local > now:
            raise ValueError("La date de relevé ne peut pas être dans le futur")
        return local


@api.get("/prix", response_model=list[PrixHotel], summary="Relevés de prix", tags=["Prix"])
def list_prices(
    nuit_min: date | None = Query(default=None, description="Première nuit comprise (AAAA-MM-JJ)"),
    nuit_max: date | None = Query(default=None, description="Dernière nuit comprise (AAAA-MM-JJ)"),
    hotel: str | None = Query(default=None, description="Nom court de l'hôtel (`Hotel.short`)"),
    adulte: int | None = Query(default=None, ge=1, le=4, description="Nombre d'adultes (1 à 4)"),
    source: str | None = Query(default=None, description="Origine du relevé (`wubook`, `wubook-lu`, `xotelo`, `agoda`, …)"),
    releve_min: datetime | None = Query(default=None, description="Relevés à partir de cette date/heure"),
    offre: bool | None = Query(
        default=None,
        description="true : seulement les relevés avec un prix ; false : seulement ceux sans offre ; absent : les deux",
    ),
    limite: int = Query(default=1000, ge=1, le=10000, description="Nombre maximal de lignes renvoyées"),
    decalage: int = Query(default=0, ge=0, description="Nombre de lignes sautées pour la pagination"),
):
    """Relevés de prix enregistrés, du plus ancien au plus récent."""
    since = _local_time(releve_min) if releve_min is not None else None
    return history.find_prices(
        first=nuit_min, last=nuit_max, hotel=hotel, adults=adulte, source=source, since=since, offer=offre,
        limit=limite, offset=decalage,
    )


@api.get("/prix/derniers", response_model=list[PrixHotel], summary="Derniers relevés", tags=["Prix"])
def latest_prices(
    nuit_min: date | None = Query(default=None, description="Première nuit comprise (aujourd'hui par défaut)"),
    nuit_max: date | None = Query(default=None, description="Dernière nuit comprise (AAAA-MM-JJ)"),
    hotel: str | None = Query(default=None, description="Nom court de l'hôtel (`Hotel.short`)"),
    adulte: int | None = Query(default=None, ge=1, le=4, description="Nombre d'adultes (1 à 4)"),
    source: str | None = Query(default=None, description="Origine du relevé (`wubook`, `wubook-lu`, `xotelo`, `agoda`, …)"),
    offre: bool | None = Query(
        default=None,
        description="true : seulement les hôtels avec un prix au dernier relevé ; false : seulement ceux sans offre ; absent : les deux",
    ),
):
    """Dernier relevé connu pour chaque nuit, hôtel et nombre d'adultes (mon prix envoyé, mon prix lu dans WuBook et mon prix public à part)."""
    return history.find_prices(
        first=nuit_min or date.today(), last=nuit_max, hotel=hotel, adults=adulte, source=source,
        offer=offre, latest=True,
    )


@api.post("/prix", status_code=201, response_model=list[PrixHotel], summary="Ajouter des relevés", tags=["Prix"])
def add_prices(
    prices: Annotated[list[NouveauPrix], Body(min_length=1, max_length=1000)],
):
    """Ajoute de 1 à 1 000 relevés de prix dans l'historique.

    Le prix ajouté entre dans l'historique et dans les pages de l'interface, mais pas dans le calcul de mes prix
    (qui lit toujours le Google Sheet). Un prix `null` enregistre une absence d'offre (hôtel complet ou fermé).
    """
    known = {hotel.short for hotel in read_hotels()}
    unknown = sorted({item.hotel for item in prices if item.hotel not in known})
    if unknown:
        raise HTTPException(422, f"Hôtel absent de la liste : {', '.join(unknown)}")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = [
        {
            "releve_le": item.releve_le.strftime("%Y-%m-%d %H:%M:%S") if item.releve_le else now,
            "nuit": item.nuit.isoformat(),
            "hotel": item.hotel,
            "prix": None if item.prix is None else float(item.prix),
            "source": item.source,
            "adulte": item.adulte,
        }
        for item in prices
    ]
    try:
        history.add_prices(rows)
    except IntegrityError:
        raise HTTPException(
            409,
            "Doublon : un prix est déjà enregistré pour cette nuit, cet hôtel, ce nombre d'adultes et cette date de relevé",
        )
    return rows


@api.get("/hotels", response_model=list[Hotel], summary="Hôtels", tags=["Hôtels"])
def list_hotels():
    """Liste des hôtels configurés (mon hôtel, concurrents et hôtels seulement suivis)."""
    return read_hotels()


@api.get("/chambres", response_model=list[TypeChambre], summary="Types de chambres", tags=["Chambres"])
def list_rooms():
    """Types de chambres WuBook du dernier téléchargement, sans appeler WuBook."""
    return read_rooms()
