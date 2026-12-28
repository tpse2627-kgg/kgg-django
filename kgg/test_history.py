"""API tests for /history, /diff, /triples?at= and /ldes (#14)."""

import itertools
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest import mock

from django.test import SimpleTestCase
from kgg_core import Changeset
from kgg_core.ldes import CS, TREE
from rdflib import Graph, URIRef

from kgg.test_api import ALICE_KNOWS_BOB, ALICE_NAME, ALICE_NEW_NAME, TriplesApiTestCase

BOB_NAME = {**ALICE_NAME, "subject": "http://example.org/bob", "object": "Bob"}


class HistoryApiTestCase(TriplesApiTestCase):
    def setUp(self):
        super().setUp()
        # Two quick writes can get the same time from the real clock, so count minutes instead.
        create = Changeset.create
        start = datetime(2026, 12, 6, 20, tzinfo=UTC)
        times = (start + timedelta(minutes=n) for n in itertools.count())
        patcher = mock.patch.object(
            Changeset, "create", lambda **kwargs: replace(create(**kwargs), timestamp=next(times))
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self):
        """Add Alice's name and Bob's name, then rename Alice: three changesets."""
        first = self.add(ALICE_NAME, ALICE_KNOWS_BOB).json()
        second = self.add(BOB_NAME).json()
        third = self.client.patch(
            self.url,
            {"author": "bob", "old": ALICE_NAME, "new": ALICE_NEW_NAME},
            format="json",
        ).json()
        return first, second, third


class HistoryTests(HistoryApiTestCase):
    def test_without_filter_lists_all_changesets(self):
        changesets = self.write()

        response = self.client.get("/history")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), list(changesets))

    def test_subject_lists_the_changesets_that_touched_it(self):
        first, _, third = self.write()

        response = self.client.get("/history", {"subject": ALICE_NAME["subject"]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [first, third])

    def test_triple_lists_the_changesets_that_touched_it(self):
        first, _, third = self.write()

        response = self.client.get("/history", {"triple": json.dumps(ALICE_NAME)})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [first, third])

    def test_empty_history_is_an_empty_list(self):
        self.assertEqual(self.client.get("/history").json(), [])

    def test_invalid_filter_returns_400(self):
        cases = {
            "subject and triple": {"subject": ALICE_NAME["subject"], "triple": "{}"},
            "relative subject": {"subject": "alice"},
            "triple not JSON": {"triple": "alice"},
            "triple without object": {
                "triple": json.dumps({k: v for k, v in ALICE_NAME.items() if k != "object"})
            },
        }
        for name, params in cases.items():
            with self.subTest(name):
                response = self.client.get("/history", params)

                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json(), "error message expected")


class DiffTests(HistoryApiTestCase):
    def test_between_two_changesets(self):
        first, _, third = self.write()

        response = self.client.get("/diff", {"from": first["id"], "to": third["id"]})

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.json()["added"], [BOB_NAME, ALICE_NEW_NAME])
        self.assertEqual(response.json()["removed"], [ALICE_NAME])

    def test_without_points_is_the_whole_graph(self):
        self.write()

        response = self.client.get("/diff")

        self.assertCountEqual(response.json()["added"], self.listed())
        self.assertEqual(response.json()["removed"], [])

    def test_from_a_timestamp(self):
        _, second, _ = self.write()

        response = self.client.get("/diff", {"from": second["timestamp"]})

        self.assertEqual(response.json(), {"added": [ALICE_NEW_NAME], "removed": [ALICE_NAME]})

    def test_unknown_changeset_returns_404(self):
        self.write()

        response = self.client.get("/diff", {"from": str(uuid.uuid4())})

        self.assertEqual(response.status_code, 404)
        self.assertIn("detail", response.json())

    def test_invalid_points_return_400(self):
        first, _, third = self.write()
        cases = {
            "not a point": {"from": "yesterday"},
            "no timezone": {"to": "2026-12-06T20:00:00"},
            "from after to": {"from": third["id"], "to": first["id"]},
        }
        for name, params in cases.items():
            with self.subTest(name):
                response = self.client.get("/diff", params)

                self.assertEqual(response.status_code, 400)
                self.assertIn("detail", response.json())


class TriplesAtTests(HistoryApiTestCase):
    def test_triples_at_the_time_of_a_changeset(self):
        first, second, _ = self.write()

        response = self.client.get(self.url, {"at": second["timestamp"]})

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.json(), [ALICE_NAME, ALICE_KNOWS_BOB, BOB_NAME])
        before = datetime.fromisoformat(first["timestamp"]) - timedelta(seconds=1)
        self.assertEqual(self.client.get(self.url, {"at": before.isoformat()}).json(), [])

    def test_filters_work_with_at(self):
        _, second, _ = self.write()
        names = {"predicate": ALICE_NAME["predicate"]}

        now = self.client.get(self.url, names)
        then = self.client.get(self.url, {**names, "at": second["timestamp"]})

        self.assertCountEqual(now.json(), [ALICE_NEW_NAME, BOB_NAME])
        self.assertCountEqual(then.json(), [ALICE_NAME, BOB_NAME])

    def test_invalid_timestamp_returns_400(self):
        for at in ["yesterday", "2026-12-06T20:00:00"]:
            with self.subTest(at):
                response = self.client.get(self.url, {"at": at})

                self.assertEqual(response.status_code, 400)
                self.assertIn("detail", response.json())


class LdesTests(HistoryApiTestCase):
    def page(self, number):
        return self.client.get("/ldes", {"page": number})

    def test_without_page_redirects_to_page_1(self):
        response = self.client.get("/ldes")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/ldes?page=1")

    def test_page_is_n_triples_with_iris_from_the_request(self):
        changesets = self.write()

        response = self.client.get("/ldes", {"page": 1}, HTTP_ACCEPT="application/n-triples")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/n-triples")
        graph = Graph().parse(data=response.content, format="nt")
        members = graph.objects(URIRef("http://testserver/ldes"), TREE.member)
        self.assertCountEqual(members, [URIRef(f"urn:uuid:{cs['id']}") for cs in changesets])
        self.assertIn((None, CS.subjectOfChange, URIRef("http://testserver/triples")), graph)

    def test_iris_keep_the_url_prefix(self):
        self.write()

        response = self.client.get("/ldes", {"page": 1}, SCRIPT_NAME="/api")

        graph = Graph().parse(data=response.content, format="nt")
        self.assertIn((URIRef("http://testserver/api/ldes"), None, None), graph)
        self.assertIn((None, CS.subjectOfChange, URIRef("http://testserver/api/triples")), graph)

    def test_invalid_page_returns_400(self):
        for page in ["abc", "0", "01", " 1", "1" * 5000]:
            with self.subTest(page[:10]):
                response = self.page(page)

                self.assertEqual(response.status_code, 400)
                self.assertIn("detail", response.json())

    def test_page_past_the_last_returns_404(self):
        response = self.page(2)

        self.assertEqual(response.status_code, 404)
        self.assertIn("detail", response.json())


class HistoryDocsTests(SimpleTestCase):
    def test_schema_lists_the_new_endpoints(self):
        paths = self.client.get("/schema", {"format": "json"}).json()["paths"]

        for path in ["/history", "/diff", "/ldes"]:
            with self.subTest(path):
                self.assertIn("get", paths[path])
        at = [p["name"] for p in paths["/triples"]["get"]["parameters"]]
        self.assertIn("at", at)
