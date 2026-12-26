"""What the settings pages accept, and what they save in the database."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import COMPETITORS, FakeWorksheet, data_folder, night, use_worksheets
from hotelrates import database, history
from hotelrates.adapters import sheets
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
    "jours_suivis": 60.0, "minutes_releve": 15.0, "minutes_prix_manquant": 20.0, "minutes_adultes": 45.0,
    "heure_ce_soir": "02:30", "minutes_calcul": 30.0, "prix_min": 49.5, "prix_max": 500.0,
}


class SettingsPagesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.enterContext(patch.dict(os.environ))
        for name in ("MIN_PRICE", "MAX_PRICE"):
            os.environ.pop(name, None)
        data._sheets.clear()
        self.enterContext(use_worksheets(FakeWorksheet("Feuille1", [
            ["  ", "maj", "Aroma", "Notes", "Ancien", "Vide", *COMPETITORS], [night(0), "", 80, "à voir", 70, "", *range(60, 67)],
        ])))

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
        self.assertNotIn("Bellaudiere", database.competitors())

    def test_my_hotel_is_changed(self):
        mine = {name: value for name, value in BELLAUDIERE.items() if name != "concurrent"}
        settings.save_hotel("panorama", mine | {"name": "Hôtel Panorama", "etoiles": 3, "id_tripadvisor": "g187224-d219923"})
        hotel = self.hotels()["panorama"]
        self.assertEqual((hotel.name, hotel.etoiles, hotel.short, hotel.mon_hotel, hotel.concurrent), ("Hôtel Panorama", 3, "Aroma", True, False))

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
        settings.add_hotel("key", F1)
        hotel = self.hotels()["f1villeneuve"]
        self.assertEqual((hotel.name, hotel.ville, hotel.short, hotel.concurrent, hotel.mon_hotel),
                         ("F1 Villeneuve-Loubet", "Villeneuve-Loubet", "F1Villeneuve", False, False))
        self.assertEqual(database.followed()["F1Villeneuve"], "g187247-d507525")

    def test_the_column_of_a_new_hotel_must_be_free(self):
        for column in ("maj", "aroma", "Libre", "Notes", "Ancien"):
            self.assertIn("short", self.refused(settings.add_hotel, "key", F1 | {"short": column}), column)
        self.assertEqual(self.refused(settings.add_hotel, "key", F1 | {"short": "LAPOSTE"}), {"short": "Déjà pris par un autre hôtel"})
        for column in ("", "Hôtel", "deux mots", "x" * 21):
            self.assertIn("short", self.refused(settings.add_hotel, "key", F1 | {"short": column}), column)
        settings.add_hotel("key", F1 | {"short": "Vide"})

        history.save_competitor_price(night(0), "Ancien", 70, "xotelo")  # a hotel followed in the past
        settings.add_hotel("key", F1 | {"short": "Ancien", "id_tripadvisor": "g1-d1"})
        self.assertEqual(list(database.followed())[-2:], ["Vide", "Ancien"])

    def test_nothing_is_added_when_the_sheet_cannot_be_checked(self):
        with patch.object(sheets, "open_worksheet", side_effect=ConnectionError("coupure")), self.assertRaises(ConnectionError) as error:
            settings.add_hotel("key", F1)
        self.assertEqual(settings.explain(error.exception), "Google est injoignable")
        self.assertNotIn("f1villeneuve", self.hotels())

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
        self.assertEqual(database.read_settings(), Settings(**OTHER))
        self.assertIsInstance(database.read_settings().minutes_calcul, int)
        self.assertIsInstance(database.read_settings().minutes_adultes, int)
        wrong = self.refused(settings.save_settings, OTHER | {
            "minutes_calcul": 4, "minutes_releve": None, "minutes_adultes": 4, "heure_ce_soir": "", "jours_suivis": 400,
        })
        self.assertEqual(set(wrong), {"minutes_calcul", "minutes_releve", "minutes_adultes", "heure_ce_soir", "jours_suivis"})
        self.assertEqual(self.refused(settings.save_settings, OTHER | {"prix_min": 500}), {"prix_max": "Doit dépasser le prix minimum"})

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


if __name__ == "__main__":
    unittest.main()
