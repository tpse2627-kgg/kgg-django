"""Tests for ``manage.py import_rdf`` (#24)."""

import hashlib
import tempfile
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase
from kgg_core import Changeset, Triple
from kgg_core.replay import replay
from rdflib import RDF, XSD, Literal, URIRef

from kgg.store import HISTORY, FusekiError, FusekiGraphStore, get_store
from kgg.testing import empty_store, restart
from kgg.views import get_graph

DBLP_SAMPLE = Path(__file__).parent / "testdata" / "dblp.nt"
DBLP = "https://dblp.org/rdf/schema#"
A = URIRef("http://example.org/a")
P = URIRef("http://example.org/p")


class ImportRdfTests(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        empty_store()
        self.addCleanup(restart)

    def file(self, name, text):
        path = self.directory / name
        path.write_bytes(text.encode())
        return path

    def run_import(self, *paths, author="alice"):
        restart()  # every import is a process of its own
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
        restart()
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
        # Triple has no form for these terms.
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

        with self.assertRaisesRegex(CommandError, "Start with empty data"):
            self.run_import(DBLP_SAMPLE)

        self.assertEqual(self.stored(), {old})
        self.assertEqual(self.history(), [])

    def test_damaged_history_is_an_error_and_imports_nothing(self):
        path = self.file("first.nt", f'<{A}> <{P}> "first" .\n')
        self.run_import(path)
        before = self.stored()
        # The changeset stays, but is in no stream.
        get_store()._update(f"DELETE WHERE {{ GRAPH <{HISTORY}> {{ <{HISTORY}> ?p ?o }} }}")

        with self.assertRaisesRegex(CommandError, "cannot read the history.*not a member"):
            self.run_import(DBLP_SAMPLE)

        self.assertEqual(self.stored(), before)

    def test_running_server_cannot_damage_the_imported_history(self):
        # Fuseki does not lock out a second process, so an import works while the server
        # runs. The server then has an old history and must not write before it loads the
        # new one.
        server = FusekiGraphStore(settings.KGG_FUSEKI_URL)
        self.run_import(DBLP_SAMPLE)
        imported = self.history()

        change = Changeset.create(added=[Triple(A, P, Literal("server"))], author="alice")
        with self.assertRaises(FusekiError):
            server.apply(change)

        self.assertEqual(self.history(), imported)
        self.assertTrue(server.stale)

    def test_fuseki_that_is_not_running_is_an_error(self):
        with (
            self.settings(KGG_FUSEKI_URL="http://127.0.0.1:1/kgg"),
            self.assertRaisesRegex(CommandError, "http://127.0.0.1:1/kgg.*Is Fuseki running"),
        ):
            self.run_import(DBLP_SAMPLE)

    def test_iris_with_a_non_breaking_space_are_imported(self):
        iri = "http://example.org/a\xa0b"
        for name in ("nbsp.nt", "nbsp.ttl"):
            with self.subTest(name=name):
                empty_store()
                self.run_import(self.file(name, f"<{iri}> <{iri}> <{iri}> .\n"))
                self.assertEqual(self.stored(), {Triple(*[URIRef(iri)] * 3)})

    def test_literals_keep_what_rdflib_would_change(self):
        for name in ("date.nt", "date.ttl"):
            with self.subTest(name=name):
                empty_store()
                self.run_import(self.file(name, f'<{A}> <{P}> "2026-12-18Z"^^<{XSD.date}> .\n'))
                [triple] = self.stored()
                self.assertEqual(str(triple.object), "2026-12-18Z")

    def test_numbers_without_quotes_are_the_same_as_in_ntriples(self):
        numbers = {
            "0.00000001": XSD.decimal,
            "-0.0000001": XSD.decimal,
            "0.0000000": XSD.decimal,
            "1e-8": XSD.double,
            "1E400": XSD.double,
            "007": XSD.integer,
        }
        turtle = self.file("numbers.ttl", f"<{A}> <{P}> {', '.join(numbers)} .\n")
        rows = [f'<{A}> <{P}> "{text}"^^<{type_}> .\n' for text, type_ in numbers.items()]

        self.run_import(turtle)
        self.assertIn(
            Literal("0.00000001", datatype=XSD.decimal, normalize=False),
            {triple.object for triple in self.stored()},
        )
        self.assertEqual(len(self.stored()), len(numbers))
        output = self.run_import(self.file("numbers.nt", "".join(rows)))
        self.assertIn("0 of 6", output)

    def test_literals_with_quotes_are_the_same_as_in_ntriples(self):
        texts = ["1E-8", "1E9", "HELLO", "a\r\nb"]  # not valid as numbers, but RDF
        row = f'<{A}> <{P}> """{{}}"""^^<{XSD.decimal}> .\n'
        self.run_import(self.file("texts.ttl", "".join(map(row.format, texts))))
        self.assertEqual({str(triple.object) for triple in self.stored()}, set(texts))

    def test_turtle_that_is_not_valid_is_an_error(self):
        texts = {
            "relative": "<a> <http://example.org/p> 1 .",
            "ends too early": f"<{A}> <{P}> [ <{P}> 1",
            "open text": f'<{A}> <{P}> """abc',
            "no dot": f"<{A}> <{P}> 1",
            "literal as subject": f'"a" <{P}> 1 .',
            "blank node as predicate": f"<{A}> _:b 1 .",
            "variable": f"?x <{P}> 1 .",
            "IRI": f"<{A}> <{P}> <http://example.org/%zz> .",
            "number": f"<{A}> <{P}> {'9' * 30} .",
        }
        for name, text in texts.items():
            with self.subTest(name), self.assertRaisesRegex(CommandError, r"bad\.ttl: "):
                self.run_import(self.file("bad.ttl", text))
        self.assert_nothing_imported()
