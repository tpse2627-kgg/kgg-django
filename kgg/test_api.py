"""API tests for the /triples endpoints (#7).

They add to ``TriplesApiTests`` in tests.py: these cover the remaining
error cases, the changeset of every write and a server restart.
"""

import tempfile

from rest_framework.test import APITestCase

from kgg.models import ChangesetRecord
from kgg.store import get_store
from kgg.views import get_graph

ALICE_NAME = {
    "subject": "http://example.org/alice",
    "predicate": "http://xmlns.com/foaf/0.1/name",
    "object": "Alice",
    "object_type": "literal",
}
ALICE_KNOWS_BOB = {
    "subject": "http://example.org/alice",
    "predicate": "http://xmlns.com/foaf/0.1/knows",
    "object": "http://example.org/bob",
    "object_type": "iri",
}
ALICE_NEW_NAME = {**ALICE_NAME, "object": "Alice Smith"}


class TriplesApiTestCase(APITestCase):
    url = "/triples"

    def setUp(self):
        # Every test gets its own empty store on disk.
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        override = self.settings(KGG_STORE_PATH=directory.name)
        override.enable()
        self.addCleanup(override.disable)
        self.restart()
        self.addCleanup(self.restart)

    def restart(self):
        """Forget the cached store and graph, as after a server restart."""
        get_graph.cache_clear()
        get_store.cache_clear()

    def add(self, *triples):
        return self.client.post(
            self.url, {"author": "alice", "triples": list(triples)}, format="json"
        )

    def listed(self):
        return self.client.get(self.url).json()

    def changesets(self):
        return ChangesetRecord.objects.count()


class GetTriplesTests(TriplesApiTestCase):
    def test_empty_graph_returns_empty_list(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_triples_survive_a_restart(self):
        self.add(ALICE_NAME, ALICE_KNOWS_BOB)

        self.restart()

        self.assertCountEqual(self.listed(), [ALICE_NAME, ALICE_KNOWS_BOB])


class PostTriplesTests(TriplesApiTestCase):
    def test_response_is_the_stored_changeset(self):
        response = self.client.post(
            self.url, {"author": "bob", "triples": [ALICE_NAME]}, format="json"
        )

        record = ChangesetRecord.objects.get()
        self.assertEqual(response.json()["id"], str(record.changeset_id))
        self.assertEqual(response.json()["author"], "bob")
        self.assertEqual(record.author, "bob")

    def test_invalid_input_returns_400(self):
        cases = {
            "missing author": {"triples": [ALICE_NAME]},
            "empty triple list": {"author": "alice", "triples": []},
            "unknown object type": {
                "author": "alice",
                "triples": [{**ALICE_NAME, "object_type": "number"}],
            },
            "missing predicate": {
                "author": "alice",
                "triples": [{k: v for k, v in ALICE_NAME.items() if k != "predicate"}],
            },
        }
        for name, payload in cases.items():
            with self.subTest(name):
                response = self.client.post(self.url, payload, format="json")

                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json(), "error message expected")
        self.assertEqual(self.changesets(), 0)

    def test_malformed_json_returns_400(self):
        response = self.client.post(
            self.url, '{"author": "alice", "triples": [', content_type="application/json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.changesets(), 0)


class PatchTriplesTests(TriplesApiTestCase):
    def update(self, old, new):
        return self.client.patch(
            self.url, {"author": "alice", "old": old, "new": new}, format="json"
        )

    def test_update_stores_one_changeset_with_old_and_new_triple(self):
        self.add(ALICE_NAME)

        response = self.update(ALICE_NAME, ALICE_NEW_NAME)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["removed"], [ALICE_NAME])
        self.assertEqual(response.json()["added"], [ALICE_NEW_NAME])
        self.assertEqual(self.listed(), [ALICE_NEW_NAME])
        self.assertEqual(self.changesets(), 2)

    def test_update_to_the_same_triple_changes_nothing(self):
        self.add(ALICE_NAME)

        response = self.update(ALICE_NAME, ALICE_NAME)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["added"], [])
        self.assertEqual(response.json()["removed"], [])
        self.assertEqual(self.listed(), [ALICE_NAME])
        self.assertEqual(self.changesets(), 2)  # empty changesets are stored too

    def test_invalid_input_returns_400(self):
        self.add(ALICE_NAME)
        cases = {
            "missing new triple": {"author": "alice", "old": ALICE_NAME},
            "new subject is not an IRI": {
                "author": "alice",
                "old": ALICE_NAME,
                "new": {**ALICE_NEW_NAME, "subject": "not an iri"},
            },
        }
        for name, payload in cases.items():
            with self.subTest(name):
                response = self.client.patch(self.url, payload, format="json")

                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.listed(), [ALICE_NAME])
        self.assertEqual(self.changesets(), 1)

    def test_missing_triple_stores_no_changeset(self):
        response = self.update(ALICE_NAME, ALICE_NEW_NAME)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.changesets(), 0)


class DeleteTriplesTests(TriplesApiTestCase):
    def delete(self, *triples):
        return self.client.delete(
            self.url, {"author": "alice", "triples": list(triples)}, format="json"
        )

    def test_delete_stores_one_changeset(self):
        self.add(ALICE_NAME, ALICE_KNOWS_BOB)

        response = self.delete(ALICE_KNOWS_BOB)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["removed"], [ALICE_KNOWS_BOB])
        self.assertEqual(response.json()["added"], [])
        self.assertEqual(self.listed(), [ALICE_NAME])
        self.assertEqual(self.changesets(), 2)

    def test_deleting_a_missing_triple_changes_nothing(self):
        self.add(ALICE_NAME)

        response = self.delete(ALICE_KNOWS_BOB)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["removed"], [])
        self.assertEqual(self.listed(), [ALICE_NAME])
        self.assertEqual(self.changesets(), 2)  # empty changesets are stored too

    def test_invalid_input_returns_400(self):
        response = self.client.delete(self.url, {"author": "alice"}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.changesets(), 0)
