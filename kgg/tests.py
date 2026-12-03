import tempfile

from django.test import SimpleTestCase, TestCase
from kgg_core.model import Changeset, Triple
from kgg_core.testing import ALICE, ALL, NAME, GraphStoreContract
from rdflib import XSD, Literal

from kgg.store import OxigraphGraphStore


class HealthTests(TestCase):
    def test_health_returns_ok(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


class OxigraphGraphStoreTests(GraphStoreContract, SimpleTestCase):
    def make_store(self):
        return OxigraphGraphStore(self.temp_dir())

    def temp_dir(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name

    def test_triples_survive_reopening_the_store(self):
        path = self.temp_dir()
        store = OxigraphGraphStore(path)
        store.add(ALL)
        del store  # closes the database, like a server restart

        self.assertEqual(set(OxigraphGraphStore(path).triples()), ALL)

    def test_plain_and_xsd_string_literals_are_the_same(self):
        store = self.make_store()
        plain = Triple(ALICE, NAME, Literal("Alice"))
        store.add([Triple(ALICE, NAME, Literal("Alice", datatype=XSD.string))])

        self.assertIn(plain, store)
        self.assertEqual(list(store.triples()), [plain])
        self.assertEqual(list(store.triples(object=Literal("Alice"))), [plain])

    def test_apply_escapes_literals(self):
        store = self.make_store()
        odd = {
            Triple(ALICE, NAME, Literal('say "hi" \\ back\nnext line')),
            Triple(ALICE, NAME, Literal("l'\"\\\n", lang="en")),
        }
        store.apply(Changeset.create(added=odd, author="test"))
        self.assertEqual(set(store.triples()), odd)

        store.apply(Changeset.create(removed=odd, author="test"))
        self.assertEqual(len(store), 0)
