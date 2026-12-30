"""What the settings pages accept, and what they save in the database."""
import os
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, FakeWubook, data_folder, night
from hotelrates import database, history, wubook_api
from hotelrates.models import Settings
from hotelrates.ui import data, settings
from hotelrates.ui.formats import NBSP

BELLAUDIERE = {
    "name": "Hotel Bellaudiere", "ville": "Grasse", "etoiles": 2, "chambres": 14.0, "note_booking": 8.3, "note_google": 4.4,
    "id_tripadvisor": "g187224-d219924", "url_expedia": None, "concurrent": True,
}
F1 = {
    "name": " F1 Villeneuve-Loubet ", "ville": " Villeneuve-Loubet ", "short": "F1Villeneuve", "etoiles": None, "chambres": None,
    "note_booking": None, "note_google": None,
    "id_tripadvisor": "https://www.tripadvisor.fr/Hotel_Review-g187247-d507525-Reviews-F1_Villeneuve-Loubet.html", "url_expedia": "",
    "concurrent": False,
}
OTHER = {
    "jours_suivis": 60.0, "jours_vente": 365.0, "minutes_releve": 15.0, "minutes_prix_manquant": 20.0, "minutes_adultes": 45.0,
    "heure_ce_soir": "02:30", "minutes_calcul": 30.0, "prix_min": 49.5, "prix_max": 500.0,
    "strategie": "v1", "strategies_affichees": ["prevision", "v1"],
}


class SettingsPagesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(patch.dict(os.environ))
        for name in ("MIN_PRICE", "MAX_PRICE"):
            os.environ.pop(name, None)
        database.fill_database()

    def hotels(self):
        return {hotel.id: hotel for hotel in database.read_hotels()}

    def refused(self, action, *args):
        """{field: message}, once checked that nothing was saved."""
        before = [hotel.model_dump() for hotel in database.read_hotels()], database.read_settings()
        with self.assertRaises(settings.Refused) as refusal:
            action(*args)
        self.assertEqual(([hotel.model_dump() for hotel in database.read_hotels()], database.read_settings()), before)
        return refusal.exception.fields or str(refusal.exception)

    def test_a_hotel_is_changed(self):
        settings.save_hotel("bellaudiere", BELLAUDIERE | {"ville": "Grasse Centre", "etoiles": 0, "chambres": None, "note_booking": 8.5, "concurrent": False})
        hotel = self.hotels()["bellaudiere"]
        self.assertEqual((hotel.ville, hotel.etoiles, hotel.chambres, hotel.note_booking, hotel.concurrent), ("Grasse Centre", 0, None, 8.5, False))
        self.assertEqual((hotel.short, hotel.name, hotel.url_expedia), ("Bellaudiere", "Hotel Bellaudiere", None))
        self.assertEqual(hotel.direct, "scrape_reservit:233/2381")
        self.assertNotIn("Bellaudiere", database.competitors())

    def test_my_hotel_is_changed(self):
        mine = {name: value for name, value in BELLAUDIERE.items() if name != "concurrent"}
        settings.save_hotel("panorama", mine | {"name": "Hôtel Panorama", "etoiles": 3, "id_tripadvisor": "g187224-d219923"})
        hotel = self.hotels()["panorama"]
        self.assertEqual((hotel.name, hotel.etoiles, hotel.short, hotel.mon_hotel, hotel.concurrent), ("Hôtel Panorama", 3, "Aroma", True, False))

    def test_booking_page_is_normalized_or_refused(self):
        mine = {name: value for name, value in BELLAUDIERE.items() if name != "concurrent"} | {"id_tripadvisor": "g187224-d219923"}
        expected = "https://www.booking.com/hotel/fr/inter-panorama.fr.html"
        for accepted in (
            expected,
            "https://www.booking.com/hotel/fr/inter-panorama.html",
            "https://www.booking.com/hotel/fr/inter-panorama.en-gb.html?checkin=2027-02-12&aid=1#tab",
            " https://www.booking.com/hotel/FR/Inter-Panorama.de.html#top ",
        ):
            settings.save_hotel("panorama", mine | {"url_booking": accepted})
            self.assertEqual(self.hotels()["panorama"].url_booking, expected, accepted)
        settings.save_hotel("panorama", mine | {"url_booking": "  "})
        self.assertIsNone(self.hotels()["panorama"].url_booking)
        for bad in (
            "http://www.booking.com/hotel/fr/inter-panorama.fr.html",
            "https://booking.com/hotel/fr/inter-panorama.fr.html",
            "https://exemple.fr/hotel/fr/inter-panorama.fr.html",
            "https://www.booking.com.exemple.fr/hotel/fr/inter-panorama.fr.html",
            "https://www.booking.com/searchresults.fr.html?ss=Grasse",
        ):
            self.assertEqual(
                self.refused(settings.save_hotel, "panorama", mine | {"url_booking": bad}),
                {"url_booking": "Adresse de la page de l'hôtel sur Booking attendue"},
                bad,
            )

    def test_wrong_values_are_told_field_by_field(self):
        wrong = self.refused(settings.save_hotel, "bellaudiere", BELLAUDIERE | {
            "name": " ", "ville": " ", "etoiles": 6, "chambres": 12.5, "note_booking": 8.35, "note_google": 8.4,
            "id_tripadvisor": "bellaudiere", "url_expedia": "javascript:alert(1)",
        })
        self.assertEqual(set(wrong), {"name", "ville", "etoiles", "chambres", "note_booking", "note_google", "id_tripadvisor", "url_expedia"})
        self.assertEqual(wrong["ville"], "À remplir")
        self.assertEqual(wrong["note_google"], "Nombre entre 0 et 5, une décimale au plus")
        self.assertEqual(wrong["chambres"], f"Nombre entier entre 1 et 2{NBSP}000")
        wrong = self.refused(settings.save_hotel, "bellaudiere", BELLAUDIERE | {"id_tripadvisor": "g1380878-d2184159"})
        self.assertEqual(wrong, {"id_tripadvisor": "C'est la page de Hotel de la Poste, déjà dans la liste"})

    def test_a_hotel_is_added(self):
        settings.add_hotel(F1)
        hotel = self.hotels()["f1villeneuve"]
        self.assertEqual((hotel.name, hotel.ville, hotel.short, hotel.concurrent, hotel.mon_hotel),
                         ("F1 Villeneuve-Loubet", "Villeneuve-Loubet", "F1Villeneuve", False, False))
        self.assertEqual(database.followed()["F1Villeneuve"], "g187247-d507525")

    def test_the_short_name_of_a_new_hotel_must_be_free(self):
        self.assertEqual(self.refused(settings.add_hotel, F1 | {"short": "LAPOSTE"}), {"short": "Déjà pris par un autre hôtel"})
        for column in ("", "Hôtel", "deux mots", "x" * 21):
            self.assertIn("short", self.refused(settings.add_hotel, F1 | {"short": column}), column)
        settings.add_hotel(F1 | {"short": "Vide"})

        history.save_competitor_price(night(0), "Ancien", 70, "xotelo")  # a hotel followed in the past
        settings.add_hotel(F1 | {"short": "Ancien", "id_tripadvisor": "g1-d1"})
        self.assertEqual(list(database.followed())[-2:], ["Vide", "Ancien"])

    def test_a_hotel_is_removed(self):
        settings.remove_hotel("casabella")
        self.assertNotIn("casabella", self.hotels())
        self.assertEqual(self.refused(settings.remove_hotel, "casabella"), "Cet hôtel n'est plus dans la liste")

    def test_one_competitor_always_remains(self):
        *others, last = [hotel.id for hotel in database.read_hotels() if hotel.concurrent]
        for hotel_id in others:
            settings.remove_hotel(hotel_id)
        self.assertIn("au moins un concurrent", self.refused(settings.remove_hotel, last))
        self.assertEqual(last, "bellaudiere")
        self.assertIn("au moins un concurrent", self.refused(settings.save_hotel, last, BELLAUDIERE | {"concurrent": False}))

    def test_other_settings(self):
        settings.save_settings(OTHER)
        expected = OTHER | {"strategies_affichees": "v1,prevision"}
        self.assertEqual(database.read_settings(), Settings(**expected))
        self.assertEqual(database.read_settings().shown_strategies, ["v1", "prevision"])
        self.assertIsInstance(database.read_settings().minutes_calcul, int)
        self.assertIsInstance(database.read_settings().minutes_adultes, int)
        wrong = self.refused(settings.save_settings, OTHER | {
            "minutes_calcul": 4, "minutes_releve": None, "minutes_adultes": 4, "heure_ce_soir": "", "jours_suivis": 701, "jours_vente": 800,
            "strategie": "inconnue", "strategies_affichees": [],
        })
        self.assertEqual(set(wrong), {
            "minutes_calcul", "minutes_releve", "minutes_adultes", "heure_ce_soir", "jours_suivis", "jours_vente",
            "strategie", "strategies_affichees",
        })
        self.assertEqual(wrong["strategie"], "À remplir")
        self.assertEqual(wrong["strategies_affichees"], "En choisir au moins une")
        self.assertEqual(self.refused(settings.save_settings, OTHER | {"prix_min": 500}), {"prix_max": "Doit dépasser le prix minimum"})

    def test_strategy_settings_and_refusal_without_prevision_prices(self):
        # Passage de v1 à prevision refusé sans aucun prix Prévision dans les 30 prochaines nuits.
        refusal = self.refused(settings.save_settings, OTHER | {"strategie": "prevision"})
        self.assertEqual(
            refusal,
            {
                "strategie": (
                    "Aucun prix « Prévision » calculé pour l'instant : "
                    "vérifier PMS_URL et PMS_API_KEY dans le fichier .env, puis attendre le prochain calcul"
                )
            },
        )
        # Même avec des prix Prévision au-delà de 30 jours ou NaN dans les 30 jours : toujours refusé.
        today = pd.Timestamp.now().normalize()
        history.save_strategies(pd.DataFrame([
            {"nuit": today + pd.Timedelta(days=1), "strategie": "prevision", "base": None, "prix": None, "raison": "Pas assez de ventes récentes"},
            {"nuit": today + pd.Timedelta(days=40), "strategie": "prevision", "base": 80.0, "prix": 80.0, "raison": "ok"},
        ]))
        self.assertIn("strategie", self.refused(settings.save_settings, OTHER | {"strategie": "prevision"}))

        # Dès qu'au moins une des 30 prochaines nuits a un prix Prévision : accepté, et les deux réglages sont relus.
        history.save_strategies(pd.DataFrame([
            {"nuit": today + pd.Timedelta(days=2), "strategie": "prevision", "base": 85.0, "prix": 85.0, "raison": "ok"},
        ]))
        settings.save_settings(OTHER | {"strategie": "prevision", "strategies_affichees": ["prevision"]})
        saved = database.read_settings()
        self.assertEqual((saved.strategie, saved.strategies_affichees, saved.shown_strategies), ("prevision", "prevision", ["prevision"]))

    @unittest.skipIf(os.geteuid() == 0, "root writes everywhere")
    def test_a_protected_folder_is_told(self):
        database.fill_database()
        os.chmod(history.db_path(), 0o444)
        with self.assertRaises(Exception) as error:
            settings.save_settings(OTHER)
        self.assertEqual(settings.explain(error.exception), "L'interface n'a pas le droit d'écrire dans le dossier data")

    def test_suggested_column(self):
        names = {"Hôtel des Mimosas": "HotelDesMimosas", "F1 Villeneuve-Loubet": "F1VilleneuveLoubet", None: "", "L'Étoile d'une très longue rue": "LEtoileDUneTresLongu"}
        self.assertEqual({name: settings.column_name(name) for name in names}, names)

    def test_time_between_two_readings_of_a_price(self):
        self.assertEqual(settings.rereading(8, 90, 10), f"tous les 5{NBSP}jours")
        self.assertEqual(settings.rereading(8, 30, 5), f"toutes les 20{NBSP}heures")
        self.assertEqual(settings.rereading(1, 1, 5), f"toutes les 1{NBSP}heure")

    def test_download_rooms_first_and_second_time(self):
        with FakeWubook() as wubook:
            self.assertEqual(settings.download_rooms(), 3)
            rooms = {room.id: room for room in database.read_rooms()}
            self.assertEqual(set(rooms), {329039, 405127, 469743})
            self.assertEqual(
                (rooms[329039].nom, rooms[329039].code, rooms[329039].personnes, rooms[329039].adultes,
                 rooms[329039].enfants, rooms[329039].parent, rooms[329039].prix_lie, rooms[329039].synchro_adulte),
                ("Double économique", "2C", 2, 2, 0, None, None, None),
            )
            self.assertEqual(
                (rooms[405127].parent, rooms[405127].prix_lie, rooms[405127].synchro_adulte),
                (329039, 329039, None),
            )
            self.assertEqual(
                (rooms[469743].personnes, rooms[469743].adultes, rooms[469743].enfants,
                 rooms[469743].parent, rooms[469743].prix_lie),
                (3, 2, 1, None, None),
            )

            settings.save_room_adults(329039, 2)
            settings.save_room_adults(405127, 1)

            wubook.rooms = [
                {
                    "id": 329039, "name": "Double confort", "shortname": "2C",
                    "occupancy": 2, "men": 2, "children": 0, "subroom": 0, "anchorate": 0,
                },
                {
                    "id": 469743, "name": "Familiale", "shortname": "fblc",
                    "occupancy": 4, "men": 2, "children": 2, "subroom": 0,
                },
                {
                    "id": 469744, "name": "Kitchenette", "shortname": "ktch",
                    "occupancy": 2, "subroom": 0,
                },
            ]
            self.assertEqual(settings.download_rooms(), 3)

        rooms = {room.id: room for room in database.read_rooms()}
        self.assertEqual(set(rooms), {329039, 469743, 469744})
        self.assertEqual((rooms[329039].nom, rooms[329039].synchro_adulte), ("Double confort", 2))
        self.assertEqual((rooms[469743].personnes, rooms[469743].enfants, rooms[469743].synchro_adulte), (4, 2, None))
        self.assertEqual(
            (rooms[469744].nom, rooms[469744].adultes, rooms[469744].enfants,
             rooms[469744].parent, rooms[469744].prix_lie, rooms[469744].synchro_adulte),
            ("Kitchenette", 2, 0, None, None, None),
        )

    def test_download_rooms_errors_keep_existing_rooms(self):
        with FakeWubook() as wubook:
            settings.download_rooms()
            settings.save_room_adults(329039, 2)
            before = [room.model_dump() for room in database.read_rooms()]

            for token, lcode in (("", "1"), ("the-token", ""), (None, None)):
                with (
                    patch.multiple(wubook_api, token=token, lcode=lcode),
                    patch.object(wubook_api, "fetch_rooms", side_effect=AssertionError("must not call WuBook")),
                    self.assertRaises(settings.Refused) as err,
                ):
                    settings.download_rooms()
                self.assertIn("Identifiants WuBook absents", str(err.exception))
                self.assertEqual([room.model_dump() for room in database.read_rooms()], before)

            with patch.object(wubook_api, "token", "wrong"), self.assertRaises(settings.Refused) as err:
                settings.download_rooms()
            self.assertIn("WuBook refuse ces identifiants", str(err.exception))
            self.assertEqual([room.model_dump() for room in database.read_rooms()], before)

            wubook.refusals = {"fetch_rooms": [-10, "Too many requests"]}
            with self.assertRaises(settings.Refused) as err:
                settings.download_rooms()
            self.assertEqual(str(err.exception), "WuBook a répondu : Too many requests (code -10)")
            self.assertEqual([room.model_dump() for room in database.read_rooms()], before)

            wubook.refusals = {}
            wubook.rooms = []
            with self.assertRaises(settings.Refused) as err:
                settings.download_rooms()
            self.assertEqual(str(err.exception), "WuBook n'a renvoyé aucun type de chambre : la liste n'a pas changé")
            self.assertEqual([room.model_dump() for room in database.read_rooms()], before)

        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            port = closed.getsockname()[1]
        with (
            patch.multiple(
                wubook_api,
                url=f"http://127.0.0.1:{port}/",
                token="the-token", lcode="1",
                RPC_ATTEMPTS=1, RPC_BACKOFF_SECONDS=0, RPC_TIMEOUT=2,
            ),
            self.assertRaises(settings.Refused) as err,
        ):
            settings.download_rooms()
        self.assertEqual(str(err.exception), "WuBook est injoignable : réessayer dans quelques minutes")
        self.assertEqual([room.model_dump() for room in database.read_rooms()], before)

    def test_save_room_adults(self):
        with FakeWubook():
            settings.download_rooms()
        for value in (1, 4, None):
            settings.save_room_adults(329039, value)
            room = next(r for r in database.read_rooms() if r.id == 329039)
            self.assertEqual(room.synchro_adulte, value)

        settings.save_room_adults(329039, 2)
        for wrong in (0, 5, True, 2.5):
            with self.assertRaises(settings.Refused, msg=wrong):
                settings.save_room_adults(329039, wrong)
        self.assertEqual(next(r for r in database.read_rooms() if r.id == 329039).synchro_adulte, 2)

        with self.assertRaises(settings.Refused) as err:
            settings.save_room_adults(999999, 2)
        self.assertEqual(str(err.exception), "Ce type de chambre n'est plus dans la liste")


if __name__ == "__main__":
    unittest.main()
