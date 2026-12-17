"""Tests for ``manage.py import_rdf`` (#24)."""

import hashlib
import tempfile
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

import pyoxigraph as ox
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase
from kgg_core import Triple
from kgg_core.replay import replay
from rdflib import RDF, XSD, Literal, URIRef

from kgg.store import OxigraphGraphStore, get_store
from kgg.views import get_graph

DBLP_SAMPLE = Path(__file__).parent / "testdata" / "dblp.nt"
DBLP = "https://dblp.org/rdf/schema#"
A = URIRef("http://example.org/a")
P = URIRef("http://example.org/p")


class ImportRdfTests(SimpleTestCase):
    def setUp(self):
        self.directory = self.temp_dir()
        self.store_path = self.temp_dir()
        override = self.settings(KGG_STORE_PATH=self.store_path)
        override.enable()
        self.addCleanup(override.disable)
        self.restart()
        self.addCleanup(self.restart)

    def temp_dir(self):
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def restart(self):
        """Forget the cached store and graph: every import is a process of its own."""
        get_graph.cache_clear()
        get_store.cache_clear()

    def file(self, name, text):
        path = self.directory / name
        path.write_bytes(text.encode())
        return path

    def run_import(self, *paths, author="alice"):
        self.restart()
        out = StringIO()
        call_command("import_rdf", *map(str, paths), author=author, stdout=out)
        return out.getvalue()

    def history(self):
        return get_store().load_history()

    def stored(self):
        return set(get_store().triples())

    def assert_nothing_imported(self):
        self.assertEqual(self.stored(), set())
        self.assertEqual(self.history(), [])

    def bnode(self, path, number):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return URIRef(f"urn:kgg:bnode:{digest}:{number}")

    def test_dblp_sample_is_imported(self):
        self.run_import(DBLP_SAMPLE)

        paper = URIRef("https://dblp.org/rec/journals/ncn/DivyaA26")
        title = (
            "Optimized iterative neural network-based notch fractal metasurface "
            "antenna for 5th generation midband applications."
        )
        expected = {
            Triple(paper, RDF.type, URIRef(DBLP + "Article")),
            Triple(paper, RDF.type, URIRef(DBLP + "Publication")),
            Triple(paper, URIRef(DBLP + "title"), Literal(title)),
            Triple(paper, URIRef(DBLP + "numberOfCreators"), Literal("2", datatype=XSD.integer)),
            Triple(paper, URIRef(DBLP + "yearOfPublication"), Literal("2026", datatype=XSD.gYear)),
        }
        authors = [("S. Divya", "93/9993"), ("S. Anila", "46/8012")]
        for number, (name, pid) in enumerate(authors, start=1):
            signature = self.bnode(DBLP_SAMPLE, number)
            expected |= {
                Triple(paper, URIRef(DBLP + "hasSignature"), signature),
                Triple(signature, URIRef(DBLP + "signatureDblpName"), Literal(name)),
                Triple(
                    signature,
                    URIRef(DBLP + "signatureCreator"),
                    URIRef(f"https://dblp.org/pid/{pid}"),
                ),
                Triple(
                    signature,
                    URIRef(DBLP + "signatureOrdinal"),
                    Literal(str(number), datatype=XSD.integer),
                ),
                Triple(signature, URIRef(DBLP + "signaturePublication"), paper),
            }
        self.assertEqual(self.stored(), expected)

    def test_one_call_is_one_changeset_with_the_file_names_as_source(self):
        first = self.file("first.nt", f"<{A}> <{P}> <http://example.org/b> .\n")
        second = self.file("second.ttl", f'<{A}> <{P}> "b" .\n')

        output = self.run_import(first, second, author="bob")

        (changeset,) = self.history()
        self.assertEqual(changeset.author, "bob")
        self.assertEqual(changeset.source, "first.nt, second.ttl")
        self.assertEqual(
            changeset.added,
            {Triple(A, P, URIRef("http://example.org/b")), Triple(A, P, Literal("b"))},
        )
        self.assertIn("2", output)

    def test_graph_rebuilt_from_the_history_equals_the_store(self):
        self.run_import(DBLP_SAMPLE)

        rebuilt = replay(self.history(), datetime.now(UTC))

        self.assertEqual(set(rebuilt.triples()), self.stored())

    def test_importing_the_same_ntriples_file_twice_changes_nothing(self):
        self.assert_second_import_changes_nothing(DBLP_SAMPLE)

    def test_importing_the_same_turtle_file_twice_changes_nothing(self):
        path = self.file(
            "nested.ttl", f"<{A}> <{P}> [ <{P}> [ <{P}> 1 ] ], (1 2) .\n_:x <{P}> [] .\n"
        )
        self.assert_second_import_changes_nothing(path)

    def assert_second_import_changes_nothing(self, path):
        self.run_import(path)
        before = self.stored()
        history = get_graph().history
        self.assertTrue(before)

        self.run_import(path)

        self.assertEqual(self.stored(), before)
        self.restart()
        self.assertEqual(get_graph().history, history)

    def test_blank_nodes_are_numbered_in_the_order_of_the_file(self):
        path = self.file("order.nt", f"_:z <{P}> _:b .\n<{A}> <{P}> _:a .\n_:b <{P}> _:z .\n")

        self.run_import(path)

        z, b, a = (self.bnode(path, number) for number in (1, 2, 3))
        self.assertEqual(self.stored(), {Triple(z, P, b), Triple(A, P, a), Triple(b, P, z)})

    def test_same_blank_node_name_in_two_files_stays_separate(self):
        first = self.file("first.nt", f'_:x <{P}> "first" .\n')
        second = self.file("second.nt", f'_:x <{P}> "second" .\n')

        self.run_import(first, second)

        self.assertEqual(
            self.stored(),
            {
                Triple(self.bnode(first, 1), P, Literal("first")),
                Triple(self.bnode(second, 1), P, Literal("second")),
            },
        )

    def test_datatype_and_language_are_kept(self):
        path = self.file(
            "literals.ttl",
            f'<{A}> <{P}> "Hallo"@de, "Hallo", "2026"^^<{XSD.gYear}>, 2026, '
            f'"x"^^<http://example.org/type> .\n',
        )

        self.run_import(path)

        self.assertEqual(
            {triple.object for triple in self.stored()},
            {
                Literal("Hallo", lang="de"),
                Literal("Hallo"),
                Literal("2026", datatype=XSD.gYear),
                Literal("2026", datatype=XSD.integer),
                Literal("x", datatype=URIRef("http://example.org/type")),
            },
        )

    def test_invalid_file_imports_nothing_and_names_file_and_line(self):
        good = self.file("good.nt", f'<{A}> <{P}> "good" .\n')
        for name in ("bad.nt", "bad.ttl"):
            bad = self.file(name, f'<{A}> <{P}> "ok" .\n<{A}> <{P}> "ok 2" .\n<{A}> oops .\n')
            with self.subTest(name=name):
                with self.assertRaisesRegex(CommandError, rf"{name}.*line 3"):
                    self.run_import(good, bad)
                self.assert_nothing_imported()

    def test_rdf_1_2_terms_the_graph_cannot_hold_are_rejected(self):
        # RDF 1.2: pyoxigraph reads these terms, but Triple has no form for them.
        for term in (f"<<( <{A}> <{P}> <{A}> )>>", '"x"@en--ltr'):
            path = self.file("new.nt", f'<{A}> <{P}> "ok" .\n<{A}> <{P}> {term} .\n')
            with self.subTest(term=term):
                with self.assertRaisesRegex(CommandError, r"new\.nt.*not supported"):
                    self.run_import(path)
                self.assert_nothing_imported()

    def test_missing_file_is_an_error_and_imports_nothing(self):
        with self.assertRaisesRegex(CommandError, "missing.nt"):
            self.run_import(DBLP_SAMPLE, self.directory / "missing.nt")
        self.assert_nothing_imported()

    def test_other_file_types_are_an_error(self):
        path = self.file("data.rdf", "<rdf/>")
        with self.assertRaisesRegex(CommandError, r"data\.rdf.*\.nt.*\.ttl"):
            self.run_import(path)
        self.assert_nothing_imported()

    def test_empty_author_is_an_error(self):
        with self.assertRaisesRegex(CommandError, "author"):
            self.run_import(DBLP_SAMPLE, author=" ")
        self.assert_nothing_imported()

    def test_store_without_a_history_says_what_to_do_and_is_not_changed(self):
        old = Triple(A, P, Literal("from before #26"))
        get_store().add([old])

        with self.assertRaisesRegex(CommandError, "delete the folder"):
            self.run_import(DBLP_SAMPLE)

        self.assertEqual(self.stored(), {old})
        self.assertEqual(self.history(), [])

    def test_damaged_history_is_an_error_and_imports_nothing(self):
        path = self.file("first.nt", f'<{A}> <{P}> "first" .\n')
        self.run_import(path)
        before = self.stored()
        history = ox.NamedNode("urn:kgg:history")
        for quad in get_store()._store.quads_for_pattern(history, None, None, history):
            get_store()._store.remove(quad)  # the changeset stays, but is in no stream

        with self.assertRaisesRegex(CommandError, "cannot read the history.*not a member"):
            self.run_import(DBLP_SAMPLE)

        self.assertEqual(self.stored(), before)

    def test_store_opened_by_a_running_server_asks_to_stop_it(self):
        server = OxigraphGraphStore(str(self.store_path))

        with self.assertRaisesRegex(CommandError, "[Ss]top the server"):
            self.run_import(DBLP_SAMPLE)

        self.assertEqual(len(server), 0)
        self.assertEqual(server.load_history(), [])
