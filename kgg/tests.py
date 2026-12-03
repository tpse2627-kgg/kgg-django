import tempfile
import threading

from django.test import SimpleTestCase, TestCase
from kgg_core.model import Changeset, Triple
from kgg_core.testing import ALICE, ALL, NAME, GraphStoreContract
from rdflib import XSD, Literal, URIRef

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

    def test_concurrent_apply_adds_each_triple_once(self):
        store = self.make_store()
        changeset = Changeset.create(added=ALL, author="test")
        threads = 8
        barrier = threading.Barrier(threads)
        results = []

        def run():
            barrier.wait()
            results.append(store.apply(changeset))

        workers = [threading.Thread(target=run) for _ in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        self.assertEqual([r.added for r in results if r.added], [ALL])

    def test_unsupported_terms_fail_before_writing(self):
        bad = [
            Triple(ALICE, NAME, Literal("x", lang="a")),
            Triple(ALICE, NAME, Literal("x", lang="en-a")),
            Triple(ALICE, URIRef("http://ex.org/%zz"), Literal("x")),
        ]
        for triple in bad:
            with self.subTest(triple=triple):
                store = self.make_store()
                self.assertNotIn(triple, store)
                with self.assertRaisesRegex(ValueError, "pyoxigraph cannot store"):
                    store.add([*ALL, triple])
                with self.assertRaisesRegex(ValueError, "pyoxigraph cannot store"):
                    store.apply(Changeset.create(added={*ALL, triple}, author="t"))
                self.assertEqual(len(store), 0)

    def test_typed_literals_come_back_canonical(self):
        store = self.make_store()
        store.add([Triple(ALICE, NAME, Literal("1.50", datatype=XSD.decimal))])

        canonical = Triple(ALICE, NAME, Literal("1.5", datatype=XSD.decimal))
        self.assertEqual(list(store.triples()), [canonical])
