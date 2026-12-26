"""HTTP API contract and behavior, tested directly against the FastAPI sub-application."""
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).parent)]

from fakes import data_folder
from hotelrates import api, database, history, wubook_api
from hotelrates.limits import MAX_COMPETITOR_PRICE
from hotelrates.ui import settings


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(data_folder())
        self.client = TestClient(api.api)

    def test_openapi_contract(self):
        spec = self.client.get("/openapi.json").json()
        self.assertEqual(set(spec["paths"]), {"/prix", "/prix/derniers", "/hotels", "/chambres"})
        self.assertEqual(set(spec["paths"]["/prix"]), {"get", "post"})
        self.assertEqual(
            (spec["paths"]["/prix"]["get"]["summary"], spec["paths"]["/prix"]["get"]["tags"]),
            ("Relevés de prix", ["Prix"]),
        )
        self.assertEqual(
            (spec["paths"]["/prix/derniers"]["get"]["summary"], spec["paths"]["/prix/derniers"]["get"]["tags"]),
            ("Derniers relevés", ["Prix"]),
        )
        self.assertEqual(
            (spec["paths"]["/prix"]["post"]["summary"], spec["paths"]["/prix"]["post"]["tags"]),
            ("Ajouter des relevés", ["Prix"]),
        )
        self.assertEqual(
            (spec["paths"]["/hotels"]["get"]["summary"], spec["paths"]["/hotels"]["get"]["tags"]),
            ("Hôtels", ["Hôtels"]),
        )
        self.assertEqual(
            (spec["paths"]["/chambres"]["get"]["summary"], spec["paths"]["/chambres"]["get"]["tags"]),
            ("Types de chambres", ["Chambres"]),
        )
        prix_schema = spec["components"]["schemas"]["PrixHotel"]
        self.assertEqual(set(prix_schema["properties"]), {"releve_le", "nuit", "hotel", "prix", "source", "adulte"})
        room_schema = spec["components"]["schemas"]["TypeChambre"]
        self.assertEqual(
            set(room_schema["properties"]),
            {"id", "nom", "code", "personnes", "adultes", "enfants", "parent", "prix_lie", "synchro_adulte", "telecharge_le"},
        )

    def test_list_hotels(self):
        response = self.client.get("/hotels")
        self.assertEqual(response.status_code, 200)
        hotels = response.json()
        self.assertEqual(len(hotels), len(database.first_hotels()))
        self.assertEqual(hotels[0]["short"], "Aroma")
        self.assertTrue(hotels[0]["mon_hotel"])

    def test_list_rooms(self):
        from fakes import FakeWubook

        with patch.object(wubook_api, "fetch_rooms", side_effect=AssertionError("must not call WuBook")):
            response = self.client.get("/chambres")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

        with FakeWubook():
            settings.download_rooms()
            settings.save_room_adults(329039, 2)

        with patch.object(wubook_api, "fetch_rooms", side_effect=AssertionError("must not call WuBook")):
            response = self.client.get("/chambres")
        self.assertEqual(response.status_code, 200)
        rooms = response.json()
        self.assertEqual([room["id"] for room in rooms], [329039, 405127, 469743])
        self.assertEqual(rooms[0]["synchro_adulte"], 2)
        self.assertEqual((rooms[1]["parent"], rooms[1]["prix_lie"]), (329039, 329039))
        self.assertIsNone(rooms[2]["prix_lie"])

    def test_get_prices_filters_and_pagination(self):
        today = date.today()
        tomorrow = today + timedelta(days=1)
        with patch.object(history, "_now", return_value="2026-12-20 08:00:00"):
            history.save_competitor_price(today, "LaPoste", 75, "xotelo")
            history.save_competitor_price(tomorrow, "LaPoste", None, "xotelo")
        with patch.object(history, "_now", return_value="2026-12-21 10:00:00"):
            history.save_competitor_price(today, "IbisCannes", 90, "agoda")
            history.save_prices_by_adults(today, [("LaPoste", 3, 120)])

        self.assertEqual(len(self.client.get("/prix").json()), 4)
        self.assertEqual(len(self.client.get("/prix", params={"hotel": "LaPoste"}).json()), 3)
        self.assertEqual(len(self.client.get("/prix", params={"adulte": 3}).json()), 1)
        self.assertEqual(len(self.client.get("/prix", params={"source": "agoda"}).json()), 1)
        self.assertEqual(len(self.client.get("/prix", params={"nuit_min": tomorrow.isoformat()}).json()), 1)
        self.assertEqual(len(self.client.get("/prix", params={"nuit_max": today.isoformat()}).json()), 3)
        self.assertEqual(len(self.client.get("/prix", params={"releve_min": "2026-12-21T00:00:00"}).json()), 2)

        # offre filter
        with_offer = self.client.get("/prix", params={"offre": "true"}).json()
        no_offer = self.client.get("/prix", params={"offre": "false"}).json()
        self.assertEqual(len(with_offer), 3)
        self.assertEqual(len(no_offer), 1)
        self.assertIsNone(no_offer[0]["prix"])

        # pagination
        page1 = self.client.get("/prix", params={"limite": 2, "decalage": 0}).json()
        page2 = self.client.get("/prix", params={"limite": 2, "decalage": 2}).json()
        self.assertEqual((len(page1), len(page2)), (2, 2))
        self.assertEqual(page1 + page2, self.client.get("/prix").json())

        # invalid query params
        self.assertEqual(self.client.get("/prix", params={"adulte": 5}).status_code, 422)
        self.assertEqual(self.client.get("/prix", params={"limite": 0}).status_code, 422)
        self.assertEqual(self.client.get("/prix", params={"decalage": -1}).status_code, 422)

    def test_latest_prices_defaults_to_today_and_filters_offer_after_latest(self):
        yesterday = date.today() - timedelta(days=1)
        today = date.today()
        with patch.object(history, "_now", return_value="2026-12-20 08:00:00"):
            history.save_competitor_price(yesterday, "LaPoste", 60, "xotelo")
            history.save_competitor_price(today, "LaPoste", 75, "xotelo")
            history.save_competitor_price(today, "IbisCannes", None, "xotelo")
        with patch.object(history, "_now", return_value="2026-12-20 12:00:00"):
            history.save_competitor_price(today, "LaPoste", None, "xotelo")  # sold out now
            history.save_competitor_price(today, "IbisCannes", 92, "agoda")  # available now
            history.save_prices_by_adults(today, [("Aroma", 2, 95)])
        with patch.object(history, "_now", return_value="2026-12-20 12:05:00"):
            history.save_my_prices(history.pd.DataFrame({"Aroma": [84], "Libre": [10], "Dispo": [32]}, index=[history.pd.Timestamp(today)]))

        # Default nuit_min is today (yesterday excluded); Aroma has both wubook and public readings.
        latest = self.client.get("/prix/derniers").json()
        self.assertTrue(all(row["nuit"] >= today.isoformat() for row in latest))
        aroma = {row["source"]: row["prix"] for row in latest if row["hotel"] == "Aroma"}
        self.assertEqual(aroma, {"wubook": 84.0, "xotelo": 95.0})

        # offre=true excludes LaPoste (its latest reading is null, not 75); offre=false returns only LaPoste.
        with_offer = self.client.get("/prix/derniers", params={"offre": "true"}).json()
        self.assertNotIn("LaPoste", [row["hotel"] for row in with_offer])
        self.assertIn("IbisCannes", [row["hotel"] for row in with_offer])

        without_offer = self.client.get("/prix/derniers", params={"offre": "false"}).json()
        self.assertEqual([(row["hotel"], row["prix"]) for row in without_offer], [("LaPoste", None)])

    def test_post_prices_adds_valid_rows_including_null_and_timezone(self):
        aware = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        expected_local = aware.astimezone().replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
        payload = [
            {"nuit": "2027-05-12", "hotel": "LaPoste", "prix": 89.5, "source": "mon-script", "releve_le": aware.isoformat()},
            {"nuit": "2027-05-13", "hotel": "LaPoste", "prix": None, "source": "xotelo", "adulte": 3},
        ]
        response = self.client.post("/prix", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        saved = response.json()
        self.assertEqual(len(saved), 2)
        self.assertEqual((saved[0]["adulte"], saved[0]["prix"], saved[0]["releve_le"]), (2, 89.5, expected_local))
        self.assertEqual((saved[1]["adulte"], saved[1]["prix"]), (3, None))
        self.assertEqual(len(self.client.get("/prix").json()), 2)

    def test_post_prices_refuses_invalid_payloads_and_duplicates(self):
        valid = {"nuit": "2027-05-12", "hotel": "LaPoste", "prix": 80, "source": "manuel", "releve_le": "2026-12-20T10:00:00"}
        future = (datetime.now() + timedelta(hours=2)).isoformat()

        # Empty list and > 1000 items
        self.assertEqual(self.client.post("/prix", json=[]).status_code, 422)
        self.assertEqual(self.client.post("/prix", json=[valid] * 1001).status_code, 422)

        # Missing required `prix` field -> 422 (null is allowed, omitting is not)
        without_prix = {k: v for k, v in valid.items() if k != "prix"}
        self.assertEqual(self.client.post("/prix", json=[without_prix]).status_code, 422)

        # Invalid field values (including absurd dates on nuit and releve_le)
        for bad in (
            valid | {"prix": 0},
            valid | {"prix": -10},
            valid | {"prix": MAX_COMPETITOR_PRICE + 1},
            valid | {"source": "A"},
            valid | {"source": "Source_MAJ"},
            valid | {"source": "wubook"},
            valid | {"source": "wubook-lu"},
            valid | {"adulte": 0},
            valid | {"adulte": 5},
            valid | {"nuit": "0001-01-01"},
            valid | {"nuit": "2019-12-31"},
            valid | {"nuit": "2207-05-12"},
            valid | {"nuit": "9999-01-01"},
            valid | {"releve_le": "0001-01-01T00:00:00Z"},
            valid | {"releve_le": "2019-12-31T23:59:59"},
            valid | {"releve_le": "2020-01-01T00:00:00+05:00"},
            valid | {"releve_le": "9999-12-31T23:59:59Z"},
            valid | {"releve_le": future},
            valid | {"hotel": "Inconnu"},
        ):
            response = self.client.post("/prix", json=[bad])
            self.assertEqual(response.status_code, 422, bad)
        self.assertEqual(self.client.get("/prix").json(), [])

        # French error messages for business rules
        self.assertIn("wubook", str(self.client.post("/prix", json=[valid | {"source": "wubook"}]).json()["detail"]))
        self.assertIn("wubook-lu", str(self.client.post("/prix", json=[valid | {"source": "wubook-lu"}]).json()["detail"]))
        self.assertIn("futur", str(self.client.post("/prix", json=[valid | {"releve_le": future}]).json()["detail"]))
        self.assertIn("2020", str(self.client.post("/prix", json=[valid | {"nuit": "2207-05-12"}]).json()["detail"]))
        self.assertIn("2020", str(self.client.post("/prix", json=[valid | {"releve_le": "0001-01-01T00:00:00Z"}]).json()["detail"]))
        self.assertIn("Inconnu", str(self.client.post("/prix", json=[valid | {"hotel": "Inconnu"}]).json()["detail"]))

        # Duplicate in same batch -> 409, nothing saved
        self.assertEqual(self.client.post("/prix", json=[valid, valid]).status_code, 409)
        self.assertEqual(self.client.get("/prix").json(), [])

        # Duplicate against database -> 409, nothing from the second batch saved
        self.assertEqual(self.client.post("/prix", json=[valid]).status_code, 201)
        other = valid | {"nuit": "2027-05-13"}
        self.assertEqual(self.client.post("/prix", json=[other, valid]).status_code, 409)
        self.assertEqual(len(self.client.get("/prix").json()), 1)


if __name__ == "__main__":
    unittest.main()
