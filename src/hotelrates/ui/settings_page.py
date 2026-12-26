"""Pages Paramètres : mon hôtel, la liste des hôtels, et les réglages de l'automate."""
from nicegui import run, ui

from ..database import followed, read_hotels, read_settings
from ..models import Hotel
from . import data, settings, theme
from .formats import MISSING, number, plural

STARS = {0: "Non classé", 1: "1 étoile"} | {count: f"{count} étoiles" for count in range(2, 6)}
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
    return {
        "name": _styled(ui.input("Nom", value=hotel.name)),
        "ville": _styled(
            ui.input("Ville", value=hotel.ville),
            "" if hotel.mon_hotel else "Avec le nom, sert à le trouver sur Agoda et Trip.com",
        ),
        "etoiles": _styled(ui.select(STARS, label="Étoiles", value=hotel.etoiles, clearable=True)),
        "chambres": _styled(
            ui.number("Chambres", value=hotel.chambres, step=1),
            "Pour mémoire : le calcul des prix lit la colonne Dispo du Sheet" if hotel.mon_hotel else "",
        ),
        "note_booking": _styled(ui.number("Note Booking", value=hotel.note_booking, step=0.1, suffix="/ 10")),
        "note_google": _styled(ui.number("Note Google", value=hotel.note_google, step=0.1, suffix="/ 5")),
        "id_tripadvisor": _styled(
            ui.input("TripAdvisor", value=hotel.id_tripadvisor),
            "Coller l'adresse de sa page" if hotel.mon_hotel else "Coller l'adresse de sa page : elle sert à relever ses prix",
        ),
        "url_expedia": _styled(ui.input("Page Expedia (facultatif)", value=hotel.url_expedia)),
    }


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
        hotel = next(hotel for hotel in read_hotels() if hotel.mon_hotel)

        async def save():
            if await _save(button, fields, settings.save_hotel, hotel.id):
                ui.notify("Hôtel enregistré", type="positive")

        ui.label("Mon hôtel").classes("text-xl font-semibold")
        with ui.column().classes("card gap-4"):
            with ui.element("div").classes(GRID):
                fields = _hotel_fields(hotel)
            ui.label(f"Dans le Google Sheet, ses prix sont dans la colonne {hotel.short}.").classes("muted")
            button = ui.button("Enregistrer", on_click=save).props("unelevated no-caps").classes("self-end")


# --- Liste des hôtels ---

def hotels_page():
    with theme.frame("/parametres/hotels") as (_, sheet_key):
        HotelsView(sheet_key)


class HotelsView:
    def __init__(self, sheet_key):
        self.sheet_key = sheet_key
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
            action = (settings.save_hotel, hotel.id) if hotel.id else (settings.add_hotel, self.sheet_key)
            if await _save(button, fields, *action):
                ui.notify(f"{fields['name'].value} enregistré" if hotel.id else
                          "Hôtel ajouté. Sa colonne apparaîtra dans le Sheet au prochain relevé.", type="positive")
                self.dialog.close()
                self.show()

        def suggest():
            if not fields["short"].value:
                fields["short"].value = settings.column_name(fields["name"].value)

        self.dialog.clear()
        with self.dialog, ui.card().classes("w-full !max-w-[640px] p-5 gap-4"):
            theme.dialog_header(self.dialog, hotel.name or "Ajouter un hôtel", f"Colonne {hotel.short} du Sheet" if hotel.id else "")
            with ui.element("div").classes(GRID):
                fields = _hotel_fields(hotel)
                if not hotel.id:
                    fields["short"] = _styled(ui.input("Titre de sa colonne dans le Sheet"), "Ne pourra plus changer")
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
            ui.label("Ses prix ne seront plus relevés. Son historique et sa colonne du Sheet restent en place.")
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


# --- Autres paramètres ---

def other_settings_page():
    with theme.frame("/parametres/reglages") as (_, sheet_key):
        OtherSettingsView(sheet_key)


class OtherSettingsView:
    def __init__(self, sheet_key):
        self.sheet_key = sheet_key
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
                    "minutes_releve": every("minutes_releve", "Relever un prix toutes les", "Un hôtel et une nuit pris au hasard"),
                    "minutes_prix_manquant": every("minutes_prix_manquant", "Chercher un prix manquant toutes les", "À 30 % près"),
                    "minutes_adultes": every("minutes_adultes", "Relever une nuit pour 1 à 4 adultes toutes les",
                                             "Chez tous les hôtels, le mien compris"),
                    "heure_ce_soir": _styled(ui.input("Relever tous les prix de ce soir à", value=current.heure_ce_soir).props("type=time"),
                                             "Chaque jour"),
                }
            self.rereading = ui.label().classes("muted").mark("rereading")
            self.rereading_adults = ui.label().classes("muted").mark("rereading-adults")
        with ui.column().classes("card gap-3"):
            ui.label("Calcul de mes prix").classes("font-semibold")
            with ui.element("div").classes(GRID.replace("sm:grid-cols-2", "sm:grid-cols-3")):
                self.fields |= {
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
            f"{settings.rereading(self.hotels, nights, minutes)} en moyenne."
        ) if self.hotels and nights and minutes else ""
        self.rereading_adults.text = (
            f"Pour 1 à 4 adultes, chaque nuit est relevée {settings.rereading(1, nights, minutes_adults)}."
        ) if nights and minutes_adults else ""

    async def save(self):
        if not await _save(self.button, self.fields, settings.save_settings):
            return
        stopped = (await run.io_bound(data.current_status, self.sheet_key))[0] == "error"
        ui.notify("Paramètres enregistrés. " + ("L'automate les appliquera quand il refonctionnera." if stopped
                                                else "L'automate les applique dans la minute."),
                  type="warning" if stopped else "positive", multi_line=True)
