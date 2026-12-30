"""Pages Paramètres : mon hôtel, la liste des hôtels, la synchro WuBook, et les réglages de l'automate."""
from datetime import datetime

from nicegui import run, ui

from ..database import followed, my_hotel, read_hotels, read_rooms, read_settings
from ..models import ADULTS, STRATEGIES, Hotel
from ..strategies import DETAILS
from . import data, settings, theme
from .formats import MISSING, number, plural

STARS = {0: "Non classé", 1: "1 étoile"} | {count: f"{count} étoiles" for count in range(2, 6)}
ADULT_CHOICES = {count: f"{count} adulte{'s' if count > 1 else ''}" for count in ADULTS}
ROLES = {  # texte, fond et couleur
    "mine": ("Mon hôtel", "#e4eef1", "#1f4e5f"),
    "competitor": ("Concurrent", *theme.LEVELS["ok"][:2]),
    "followed": ("Suivi seulement", *theme.LEVELS["unknown"][:2]),
}
GRID = "w-full grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-3"
NAME = """
<q-td :props="props" class="cursor-pointer">
    <div class="font-medium">{{ props.value }}</div>
    <div class="text-xs muted">{{ props.row.short }}</div>
</q-td>"""
ROLE = """
<q-td :props="props" class="cursor-pointer">
    <span class="pill" :style="{background: props.value[1], color: props.value[2]}">{{ props.value[0] }}</span>
</q-td>"""


def _styled(field, hint=""):
    field.props("outlined dense").classes("w-full")
    if hint:
        field.props["hint"] = hint
    return field


def _hotel_fields(hotel):
    """{champ de models.Hotel: élément}"""
    fields = {
        "name": _styled(ui.input("Nom", value=hotel.name)),
        "ville": _styled(
            ui.input("Ville", value=hotel.ville),
            "" if hotel.mon_hotel else "Avec le nom, sert à le trouver sur Agoda et Trip.com",
        ),
        "etoiles": _styled(ui.select(STARS, label="Étoiles", value=hotel.etoiles, clearable=True)),
        "chambres": _styled(
            ui.number("Chambres", value=hotel.chambres, step=1),
            "Sert à calculer le taux d'occupation, donc mes prix" if hotel.mon_hotel else "",
        ),
        "note_booking": _styled(ui.number("Note Booking", value=hotel.note_booking, step=0.1, suffix="/ 10")),
        "note_google": _styled(ui.number("Note Google", value=hotel.note_google, step=0.1, suffix="/ 5")),
        "id_tripadvisor": _styled(
            ui.input("TripAdvisor", value=hotel.id_tripadvisor),
            "Coller l'adresse de sa page" if hotel.mon_hotel else "Coller l'adresse de sa page : elle sert à relever ses prix",
        ),
        "url_expedia": _styled(ui.input("Page Expedia (facultatif)", value=hotel.url_expedia)),
    }
    if hotel.mon_hotel:
        fields["url_booking"] = _styled(
            ui.input("Page Booking", value=hotel.url_booking),
            "Coller l'adresse de sa page : mes prix y sont lus",
        )
    return fields


async def _save(button, fields, action, *args):
    """Enregistre le formulaire. Faux si c'est refusé, avec la raison sous chaque champ."""
    for field in fields.values():
        field.error = None
    button.props("loading")
    try:
        await run.io_bound(action, *args, {name: field.value for name, field in fields.items()})
    except Exception as error:
        for name, message in getattr(error, "fields", {}).items():
            fields[name].error = message
        ui.notify(f"Non enregistré. {settings.explain(error)}.", type="negative", multi_line=True)
        return False
    finally:
        button.props(remove="loading")
    return True


# --- Mon hôtel ---

def my_hotel_page():
    with theme.frame("/parametres/hotel"):
        hotel = my_hotel()

        async def save():
            if await _save(button, fields, settings.save_hotel, hotel.id):
                ui.notify("Hôtel enregistré", type="positive")

        ui.label("Mon hôtel").classes("text-xl font-semibold")
        with ui.column().classes("card gap-4"):
            with ui.element("div").classes(GRID):
                fields = _hotel_fields(hotel)
            button = ui.button("Enregistrer", on_click=save).props("unelevated no-caps").classes("self-end")


# --- Liste des hôtels ---

def hotels_page():
    with theme.frame("/parametres/hotels"):
        HotelsView()


class HotelsView:
    def __init__(self):
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label("Liste des hôtels").classes("text-xl font-semibold")
            self.count = ui.label().classes("muted")
            ui.space()
            ui.button("Ajouter un hôtel", icon="add", on_click=lambda: self.open(Hotel())).props("unelevated dense no-caps").classes("px-3")
        with ui.column().classes("card gap-2"):
            ui.label("Cliquer sur un hôtel pour le modifier. Seuls les concurrents comptent dans le calcul de mes prix.").classes("muted")
            left, narrow = {"align": "left"}, {"classes": "max-sm:hidden", "headerClasses": "max-sm:hidden"}
            self.table = ui.table(rows=[], row_key="id", columns=[
                {"name": name, "label": label, "field": name} | options for name, label, options in (
                    ("name", "Hôtel", left), ("ville", "Ville", left | narrow), ("role", "Rôle", left), ("stars", "Étoiles", {}),
                    ("rooms", "Chambres", narrow), ("booking", "Booking / 10", {}), ("google", "Google / 5", {}),
                )
            ]).props("dense flat").classes("w-full first-column-fixed")
            self.table.add_slot("body-cell-name", NAME)
            self.table.add_slot("body-cell-role", ROLE)
            self.table.on("rowClick", lambda event: self.choose(event.args[1]["id"]), [[], ["id"], None])
        self.dialog = ui.dialog()
        self.show()

    def show(self):
        hotels = read_hotels()
        self.count.text = f"{plural(sum(hotel.concurrent for hotel in hotels), 'concurrent')} sur {plural(len(followed()), 'hôtel suivi', 'hôtels suivis')}"
        self.table.update_rows([{
            "id": hotel.id, "name": hotel.name, "ville": hotel.ville or MISSING, "short": hotel.short,
            "role": ROLES["mine" if hotel.mon_hotel else "competitor" if hotel.concurrent else "followed"],
            "stars": f"{hotel.etoiles} ★" if hotel.etoiles else MISSING if hotel.etoiles is None else STARS[0],
            "rooms": number(hotel.chambres),
            "booking": number(hotel.note_booking, 1), "google": number(hotel.note_google, 1),
        } for hotel in hotels])

    def choose(self, hotel_id):
        hotel = next((hotel for hotel in read_hotels() if hotel.id == hotel_id), None)
        if hotel is None:  # retiré depuis une autre page
            self.show()
        elif hotel.mon_hotel:
            ui.navigate.to("/parametres/hotel")
        else:
            self.open(hotel)

    def open(self, hotel):
        """Fiche d'un hôtel. Sans identifiant, c'est un ajout."""
        async def save():
            action = (settings.save_hotel, hotel.id) if hotel.id else (settings.add_hotel,)
            if await _save(button, fields, *action):
                ui.notify(f"{fields['name'].value} enregistré" if hotel.id else
                          "Hôtel ajouté. Ses prix seront relevés au prochain passage.", type="positive")
                self.dialog.close()
                self.show()

        def suggest():
            if not fields["short"].value:
                fields["short"].value = settings.column_name(fields["name"].value)

        self.dialog.clear()
        with self.dialog, ui.card().classes("w-full !max-w-[640px] p-5 gap-4"):
            theme.dialog_header(self.dialog, hotel.name or "Ajouter un hôtel", f"Nom court {hotel.short}" if hotel.id else "")
            with ui.element("div").classes(GRID):
                fields = _hotel_fields(hotel)
                if not hotel.id:
                    fields["short"] = _styled(ui.input("Nom court"), "Ne pourra plus changer")
                    fields["name"].on("blur", suggest)
            with ui.column().classes("w-full gap-0"):
                fields["concurrent"] = ui.checkbox("C'est un concurrent", value=bool(hotel.concurrent))
                ui.label("Ses prix comptent dans le calcul des miens. Sinon, ils sont seulement relevés.").classes("muted text-xs pl-10")
            with ui.row().classes("w-full items-center"):
                if hotel.id:
                    ui.button("Retirer", icon="delete", on_click=lambda: self.remove(hotel)).props("flat no-caps color=negative").mark("remove")
                ui.space()
                button = ui.button("Enregistrer", on_click=save).props("unelevated no-caps").mark("save")
        self.dialog.open()

    async def remove(self, hotel):
        with ui.dialog() as question, ui.card().classes("p-5 gap-3"):
            ui.label(f"Retirer {hotel.name} ?").classes("text-lg font-semibold")
            ui.label("Ses prix ne seront plus relevés. Son historique reste en place.")
            with ui.row().classes("w-full justify-end"):
                ui.button("Annuler", on_click=question.close).props("flat no-caps")
                ui.button("Retirer de la liste", on_click=lambda: question.submit(True)).props("unelevated no-caps color=negative")
        confirmed = await question
        question.delete()
        if not confirmed:
            return
        try:
            await run.io_bound(settings.remove_hotel, hotel.id)
        except Exception as error:
            ui.notify(f"Non retiré. {settings.explain(error)}.", type="negative", multi_line=True)
            return
        ui.notify(f"{hotel.name} retiré", type="positive")
        self.dialog.close()
        self.show()


# --- Synchro WuBook ---

def wubook_page():
    with theme.frame("/parametres/wubook"):
        WubookView()


def _room_detail(room, names):
    people = f"{room.personnes} personne{'s' if room.personnes > 1 else ''}"
    if room.enfants:
        people += f", dont {room.enfants} enfant{'s' if room.enfants > 1 else ''}"
    parts = [part for part in (room.code, people) if part]
    if room.parent is not None:
        parts.append(f"virtuelle, liée à {names.get(room.parent, f'n° {room.parent}')}")
    if room.prix_lie is not None:
        parts.append(f"suit le prix de {names.get(room.prix_lie, f'n° {room.prix_lie}')}")
    return " · ".join(parts)


class WubookView:
    def __init__(self):
        self._downloading = False
        self._saved = {}
        with ui.row().classes("w-full items-center gap-x-4 gap-y-2"):
            ui.label("Synchro WuBook").classes("text-xl font-semibold")
            self.count = ui.label().classes("muted")
            ui.space()
            self.download_button = ui.button(
                "Télécharger les types de chambres", icon="cloud_download", on_click=self.download,
            ).props("unelevated dense no-caps").classes("px-3")
        self.body = ui.column().classes("w-full")
        self.show()

    def show(self):
        rooms = read_rooms()
        self._saved = {room.id: room.synchro_adulte for room in rooms}
        self.body.clear()
        if not rooms:
            self.count.text = ""
            with self.body:
                theme.notice(
                    "unknown",
                    "Aucun type de chambre pour l'instant",
                    "Le bouton « Télécharger les types de chambres » les lit dans WuBook. Il n'y change rien.",
                )
            return

        downloaded = datetime.strptime(max(room.telecharge_le for room in rooms), "%Y-%m-%d %H:%M:%S")
        self.count.text = (
            f"{plural(len(rooms), 'type de chambre', 'types de chambres')}, "
            f"téléchargé{'s' if len(rooms) > 1 else ''} le {downloaded:%d/%m/%Y à %H:%M}"
        )
        names = {room.id: room.nom for room in rooms}
        with self.body, ui.column().classes("card gap-3"):
            ui.label(
                "Synchro adulte : le nombre d'adultes dont le prix est lu dans ce type de chambre, "
                "pour la colonne « Prix actuel » du Dashboard. Si plusieurs types ont le même nombre, "
                "le moins cher est affiché. Ce choix n'envoie rien à WuBook."
            ).classes("muted")
            with ui.column().classes("w-full gap-0 divide-y divide-slate-200"):
                for room in rooms:
                    with ui.element("div").classes("w-full grid grid-cols-[minmax(0,1fr)_172px] sm:grid-cols-[minmax(0,1fr)_200px] items-center gap-x-3 py-2"):
                        with ui.column().classes("gap-0.5 min-w-0" + (" pl-4" if room.parent is not None else "")):
                            ui.label(room.nom).classes("font-medium break-words")
                            ui.label(_room_detail(room, names)).classes("muted text-xs break-words")
                        field = ui.select(
                            ADULT_CHOICES, label="Synchro adulte", value=room.synchro_adulte, clearable=True,
                        ).props("outlined dense").classes("w-full").mark(f"synchro-{room.id}")
                        field.on_value_change(
                            lambda event, room=room, field=field: self.save_room(room, field, event.value)
                        )

    async def download(self):
        if self._downloading:
            return
        self._downloading = True
        self.download_button.props("loading")
        try:
            count = await run.io_bound(settings.download_rooms)
        except Exception as error:
            ui.notify(f"Non téléchargé. {settings.explain(error)}.", type="negative", multi_line=True)
            return
        finally:
            self._downloading = False
            self.download_button.props(remove="loading")
        ui.notify(
            f"{plural(count, 'type de chambre', 'types de chambres')} téléchargé{'s' if count > 1 else ''}",
            type="positive",
        )
        self.show()

    async def save_room(self, room, field, value):
        previous = self._saved.get(room.id)
        if value == previous:
            return
        try:
            await run.io_bound(settings.save_room_adults, room.id, value)
        except Exception as error:
            ui.notify(f"Non enregistré. {settings.explain(error)}.", type="negative", multi_line=True)
            field.value = previous
            return
        self._saved[room.id] = value
        ui.notify(f"{room.nom} : {ADULT_CHOICES.get(value, 'aucun')}", type="positive")


# --- Autres paramètres ---

def other_settings_page():
    with theme.frame("/parametres/reglages"):
        OtherSettingsView()


class OtherSettingsView:
    def __init__(self):
        self.hotels = len(followed())
        current = read_settings()

        def every(name, label, hint=""):
            return _styled(ui.number(label, value=getattr(current, name), step=5, suffix="min", on_change=self.preview), hint)

        def price(name, label):
            return _styled(ui.number(label, value=getattr(current, name), step=5, suffix="€"))

        self.fields = {}
        ui.label("Autres paramètres").classes("text-xl font-semibold")
        with ui.column().classes("card gap-3"):
            ui.label("Relevé des prix des autres hôtels").classes("font-semibold")
            with ui.element("div").classes(GRID):
                self.fields |= {
                    "jours_suivis": _styled(ui.number("Nuits suivies", value=current.jours_suivis, step=10, suffix="nuits",
                                                      on_change=self.preview), "À partir de ce soir"),
                    "minutes_releve": every("minutes_releve", "Relever un prix toutes les", "Le couple nuit-hôtel le plus ancien"),
                    "minutes_prix_manquant": every("minutes_prix_manquant", "Chercher un prix manquant toutes les", "À 30 % près"),
                    "minutes_adultes": every("minutes_adultes", "Relever une nuit pour 1 à 4 adultes toutes les",
                                             "Chez tous les hôtels, le mien compris"),
                    "heure_ce_soir": _styled(ui.input("Relever tous les prix de ce soir à", value=current.heure_ce_soir).props("type=time"),
                                             "Chaque jour"),
                }
            self.rereading = ui.label().classes("muted").mark("rereading")
            self.rereading_adults = ui.label().classes("muted").mark("rereading-adults")
        with ui.column().classes("card gap-3"):
            ui.label("Stratégies de prix").classes("font-semibold")
            with ui.element("div").classes(GRID):
                self.fields |= {
                    "strategie": _styled(
                        ui.select(STRATEGIES, label="Stratégie appliquée", value=current.strategie),
                        "Ses prix partent vers WuBook au prochain calcul",
                    ).mark("strategie"),
                    "strategies_affichees": _styled(
                        ui.select(
                            STRATEGIES, multiple=True, label="Stratégies affichées", value=current.shown_strategies,
                        ).props("use-chips"),
                        "Comparées sur la page Stratégies, sans rien envoyer",
                    ).mark("strategies-affichees"),
                }
            with ui.column().classes("w-full gap-1"):
                for key, label in STRATEGIES.items():
                    with ui.column().classes("gap-0"):
                        ui.label(label).classes("font-semibold text-sm")
                        ui.label(DETAILS[key]).classes("muted text-xs")
        with ui.column().classes("card gap-3"):
            ui.label("Calcul de mes prix").classes("font-semibold")
            with ui.element("div").classes(GRID.replace("sm:grid-cols-2", "sm:grid-cols-3")):
                self.fields |= {
                    "jours_vente": _styled(ui.number("Nuits à vendre", value=current.jours_vente, step=10, suffix="nuits"),
                                           "Prix calculé et envoyé, à partir de ce soir"),
                    "minutes_calcul": every("minutes_calcul", "Calculer et envoyer à WuBook toutes les"),
                    "prix_min": price("prix_min", "Prix minimum"),
                    "prix_max": price("prix_max", "Prix maximum"),
                }
            ui.label("Un prix calculé en dehors de ces limites est ramené à la plus proche avant de partir vers WuBook.").classes("muted")
        self.button = ui.button("Enregistrer", on_click=self.save).props("unelevated no-caps").classes("self-end")
        self.preview()

    def preview(self):
        if not hasattr(self, "rereading_adults"):
            return
        nights = self.fields["jours_suivis"].value
        minutes = self.fields["minutes_releve"].value
        minutes_adults = self.fields["minutes_adultes"].value
        self.rereading.text = (
            f"Avec {plural(self.hotels, 'hôtel suivi', 'hôtels suivis')}, un même prix est relevé "
            f"{settings.rereading(self.hotels, nights, minutes)}."
        ) if self.hotels and nights and minutes else ""
        self.rereading_adults.text = (
            f"Pour 1 à 4 adultes, chaque nuit est relevée {settings.rereading(1, nights, minutes_adults)}."
        ) if nights and minutes_adults else ""

    async def save(self):
        if not await _save(self.button, self.fields, settings.save_settings):
            return
        stopped = (await run.io_bound(data.current_status))[0] == "error"
        ui.notify("Paramètres enregistrés. " + ("L'automate les appliquera quand il refonctionnera." if stopped
                                                else "L'automate les applique dans la minute."),
                  type="warning" if stopped else "positive", multi_line=True)
