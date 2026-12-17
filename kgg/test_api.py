"""API tests for the /triples endpoints (#7).

They add to ``TriplesApiTests`` in tests.py: these cover the remaining
error cases, the changeset of every write and a server restart, with the
history as an LDES graph in the store (#26).
"""

import tempfile

import pyoxigraph as ox
from django.conf import settings
from django.test import override_settings
from kgg_core import graph_from_ldes
from kgg_core.ldes import TREE
from rdflib import URIRef
from rdflib.compare import isomorphic
from rest_framework.test import APITestCase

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
        return len(get_store().load_history())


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

        [stored] = get_store().load_history()
        self.assertEqual(response.json()["id"], str(stored.id))
        self.assertEqual(response.json()["author"], "bob")
        self.assertEqual(stored.author, "bob")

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


class HistoryTests(TriplesApiTestCase):
    """The history in the store fits the current graph, also after a restart."""

    stream = URIRef("http://testserver/ldes")

    def write_something(self):
        """Use every kind of write, also one that changes nothing."""
        nbsp = {**ALICE_KNOWS_BOB, "object": "http://example.org/a\u00a0b"}
        self.add(ALICE_NAME, ALICE_KNOWS_BOB, nbsp)
        self.add(ALICE_NAME)
        update = {"author": 'b "o"\nb', "old": ALICE_NAME, "new": ALICE_NEW_NAME}
        self.client.patch(self.url, update, format="json")
        delete = {"author": "alice", "triples": [ALICE_KNOWS_BOB]}
        self.client.delete(self.url, delete, format="json")

    def page(self, number):
        return get_graph().ldes_page(
            number,
            stream_iri=self.stream,
            graph_iri=URIRef("http://testserver/triples"),
            page_size=2,
        )

    def fetch(self, address):
        number = int(address.removeprefix(f"{self.stream}?page="))
        return self.page(number).serialize(format="nt", encoding="utf-8")

    def test_history_is_the_same_after_a_restart(self):
        self.write_something()
        before = get_graph().history

        self.restart()

        self.assertEqual(len(before), 3)
        self.assertEqual(get_graph().history, before)
        self.assertEqual(self.changesets(), 4)  # with the empty one

    def test_graph_rebuilt_from_the_stream_is_the_current_graph(self):
        self.write_something()
        for when in ("before a restart", "after a restart"):
            with self.subTest(when):
                rebuilt = graph_from_ldes(self.fetch, f"{self.stream}?page=1")

                self.assertEqual(len(rebuilt), 2)
                self.assertEqual(set(rebuilt.triples()), set(get_graph().store.triples()))
            self.restart()

    def test_stream_pages_are_the_same_after_a_restart(self):
        self.write_something()
        before = [self.page(1), self.page(2)]

        self.restart()

        # Not ==, because the blank nodes are new every time.
        for number, page in enumerate(before, start=1):
            self.assertTrue(isomorphic(self.page(number), page), f"page {number}")

    def test_writes_after_a_restart_continue_the_history(self):
        self.write_something()
        self.restart()
        self.add(ALICE_NAME)
        before = get_graph().history

        self.restart()

        self.assertEqual(len(before), 4)
        self.assertEqual(get_graph().history, before)

    def assert_every_request_fails(self, *messages):
        """Check for a 500, not a 400: the request is fine, the data on the server is not."""
        self.restart()
        self.client.raise_request_exception = False
        update = {"author": "alice", "old": ALICE_NAME, "new": ALICE_NEW_NAME}
        write = {"author": "alice", "triples": [ALICE_NAME]}
        for send, body in (
            (self.client.get, None),
            (self.client.post, write),
            (self.client.patch, update),
            (self.client.delete, write),
        ):
            with self.subTest(send.__name__):
                with self.assertLogs("django.request", "ERROR") as logs:
                    response = send(self.url, body, format="json")

                self.assertEqual(response.status_code, 500)
                for message in messages:
                    self.assertIn(message, logs.output[0])

    @override_settings(DEBUG=False)
    def test_triples_without_a_history_are_an_error(self):
        # Data from before #26: the history was in SQLite, so the store has only triples.
        self.add(ALICE_NAME)
        get_store()._store.remove_graph(ox.NamedNode("urn:kgg:history"))

        # The path is configurable, so the message names the folder that is really used.
        self.assert_every_request_fails(
            f"delete the folder {settings.KGG_STORE_PATH} and",
            "copy db.sqlite3 first",
        )
        self.assertEqual(len(get_store()), 1)
        self.assertEqual(self.changesets(), 0)

    @override_settings(DEBUG=False)
    def test_damaged_history_is_an_error(self):
        self.add(ALICE_NAME)
        self.add(ALICE_KNOWS_BOB)
        history = ox.NamedNode("urn:kgg:history")
        first = ox.NamedNode(f"urn:uuid:{get_graph().history[0].id}")
        get_store()._store.remove(ox.Quad(history, ox.NamedNode(TREE.member), first, history))

        self.assert_every_request_fails("position 1 is missing")
