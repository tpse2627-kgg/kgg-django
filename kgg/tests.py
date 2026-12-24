import tempfile
import threading
import uuid
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pyoxigraph as ox
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase
from kgg_core import Changeset, KnowledgeGraph, Triple
from kgg_core.testing import (
    ALICE,
    ALICE_AGE,
    ALICE_KNOWS_BOB,
    ALICE_NAME,
    ALL,
    NAME,
    GraphStoreContract,
)
from rdflib import RDF, XSD, Literal, URIRef

from kgg.store import OxigraphGraphStore, get_store
from kgg.views import get_graph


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
        threads = 8
        barrier = threading.Barrier(threads)
        results = []

        def run():
            # Every writer has its own changeset, the same id is accepted only once.
            changeset = Changeset.create(added=ALL, author="test")
            barrier.wait()
            results.append(store.apply(changeset))

        workers = [threading.Thread(target=run) for _ in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        self.assertEqual([r.added for r in results if r.added], [ALL])

    def test_core_rejects_terms_pyoxigraph_cannot_store(self):
        # The store relies on this: since kgg-core#36, Triple checks terms with
        # pyoxigraph, so a bad term never reaches the store.
        bad = [
            (ALICE, NAME, Literal("x", lang="a")),
            (ALICE, NAME, Literal("x", lang="en-a")),
            (ALICE, URIRef("http://ex.org/%zz"), Literal("x")),
        ]
        for terms in bad:
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                Triple(*terms)

    def test_typed_literals_come_back_canonical(self):
        store = self.make_store()
        store.add([Triple(ALICE, NAME, Literal("1.50", datatype=XSD.decimal))])

        canonical = Triple(ALICE, NAME, Literal("1.5", datatype=XSD.decimal))
        self.assertEqual(list(store.triples()), [canonical])


def changeset(added=(), removed=(), author="alice", source=None, timestamp=None):
    return Changeset(
        id=uuid.uuid4(),
        added=added,
        removed=removed,
        author=author,
        timestamp=timestamp or datetime(2026, 11, 29, 12, 0, 0, 123456, tzinfo=UTC),
        source=source,
    )


class StoredHistoryTests(SimpleTestCase):
    """The store keeps its history as an LDES graph next to the current graph (#26)."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.path = directory.name
        self.store = OxigraphGraphStore(self.path)

    def restart(self):
        self.store._store = None  # closes the database, like a server restart
        self.store = OxigraphGraphStore(self.path)

    def assert_loads_back(self, *changesets):
        """Apply the changesets and check that the history has them after a restart."""
        for cs in changesets:
            self.assertEqual(self.store.apply(cs), cs)
        self.restart()
        self.assertEqual(self.store.load_history(), list(changesets))

    def test_new_store_has_an_empty_history(self):
        self.assertEqual(self.store.load_history(), [])

    def test_changesets_load_back_equal(self):
        self.assert_loads_back(
            changeset(added=[ALICE_AGE]),
            changeset(added=[ALICE_KNOWS_BOB, ALICE_NAME], removed=[ALICE_AGE], source="a.ttl"),
            changeset(removed=[ALICE_KNOWS_BOB, ALICE_NAME], author="bob"),
        )

    def test_changeset_without_source_loads_back_equal(self):
        self.assert_loads_back(changeset(added=[ALICE_KNOWS_BOB]))
        self.assertIsNone(self.store.load_history()[0].source)

    def test_history_is_loaded_in_apply_order_not_timestamp_order(self):
        late = datetime(2026, 11, 29, tzinfo=UTC)
        self.assert_loads_back(
            changeset(added=[ALICE_KNOWS_BOB], timestamp=late),
            changeset(added=[ALICE_NAME], timestamp=late - timedelta(days=1)),
            changeset(added=[ALICE_AGE], timestamp=late),
        )

    def test_order_continues_over_several_restarts(self):
        changesets = [changeset(added=[Triple(ALICE, NAME, Literal(str(i)))]) for i in range(12)]
        for start in (0, 4, 8):
            for cs in changesets[start : start + 4]:
                self.store.apply(cs)
            self.restart()

        self.assertEqual(self.store.load_history(), changesets)

    def test_only_what_really_changed_is_stored(self):
        self.store.apply(changeset(added=[ALICE_NAME]))
        effective = self.store.apply(
            changeset(added=[ALICE_NAME, ALICE_AGE], removed=[ALICE_KNOWS_BOB])
        )
        self.restart()

        self.assertEqual(effective.added, {ALICE_AGE})
        self.assertEqual(self.store.load_history()[1], effective)

    def test_texts_load_back_equal(self):
        texts = ["line one\nline two", 'she said "hi" \\ bye', "Grüße, 日本語, 🚚", ""]
        texts += ["tab\there\rcr", "\\u0041 stays", '" } ; CLEAR ALL ; INSERT DATA { #']
        # Line separators other than \n must not split anything.
        texts += [f"page{ch}two" for ch in "\x0b\x0c\x1c\x1d\x1e\x85\xa0\u2028\u2029"]
        self.assert_loads_back(
            changeset(added=[Triple(ALICE, NAME, Literal(text)) for text in texts])
        )

    def test_author_and_source_load_back_equal(self):
        self.assert_loads_back(
            changeset(added=[ALICE_NAME], author="a \"b\"\r\nc\\ 'd'", source='x\n"y".ttl'),
            changeset(added=[ALICE_AGE], author="Jörg\u00a0🚚", source=""),
        )

    def test_iris_with_unusual_characters_load_back_equal(self):
        # rdflib cannot read an IRI with U+00A0 back: the API failed after a restart.
        iris = [URIRef(f"http://example.org/{name}") for name in ("a\u00a0b", "Grüße", "日本")]
        self.assert_loads_back(
            changeset(added=[Triple(iri, iri, iri) for iri in iris]),
            changeset(removed=[Triple(iris[0], iris[0], iris[0])]),
        )
        self.assertEqual(len(self.store), 2)

    def test_language_tags_and_typed_literals_load_back_equal(self):
        literals = [
            Literal("Alice"),
            Literal("Alice", lang="en"),
            Literal("Alice", lang="de-AT"),
            Literal("Alice", datatype=URIRef("http://example.org/a\u00a0type")),
        ]
        for text, datatype in [
            ("01", XSD.integer),
            ("1.50", XSD.decimal),
            ("10", XSD.double),
            ("NaN", XSD.double),
            ("true", XSD.boolean),
            ("2026", XSD.gYear),
            ("2026-12-18Z", XSD.date),
            ("2026-12-18T10:00:00.5Z", XSD.dateTime),
        ]:
            literals.append(Literal(text, datatype=datatype, normalize=False))
        triples = {Triple(ALICE, NAME, literal) for literal in literals}

        self.assert_loads_back(changeset(added=triples))
        self.assertEqual(set(self.store.triples()), triples)

    def test_explicit_xsd_string_literal_loads_back_as_the_same_triple(self):
        self.assert_loads_back(
            changeset(added=[Triple(ALICE, NAME, Literal("Alice", datatype=XSD.string))])
        )

    def test_timestamp_in_another_timezone_loads_back_as_the_same_instant(self):
        cest = timezone(timedelta(hours=2))
        self.assert_loads_back(
            changeset(added=[ALICE_NAME], timestamp=datetime(2026, 6, 1, 14, 0, tzinfo=cest))
        )

        self.assertEqual(
            self.store.load_history()[0].timestamp, datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        )

    def test_applying_the_same_changeset_twice_is_rejected(self):
        cs = changeset(added=[ALICE_KNOWS_BOB])
        empty = changeset(added=[ALICE_KNOWS_BOB])
        self.store.apply(cs)
        self.store.apply(empty)
        self.store.apply(changeset(removed=[ALICE_KNOWS_BOB]))
        before = self.store.load_history()

        for again in (cs, empty):
            with self.assertRaises(ValueError):
                self.store.apply(again)
        self.assertEqual(self.store.load_history(), before)
        self.assertEqual(len(self.store), 0)

    def test_empty_changeset_is_stored_but_is_not_part_of_the_stream(self):
        graph = KnowledgeGraph(self.store)
        added = graph.add([ALICE_KNOWS_BOB], author="alice")
        nothing = graph.add([ALICE_KNOWS_BOB], author="bob", source="api")
        second = graph.add([ALICE_NAME], author="alice")
        self.restart()
        restarted = KnowledgeGraph(self.store, self.store.load_history())

        self.assertTrue(nothing.is_empty)
        self.assertCountEqual(self.store.load_history(), [added, nothing, second])
        self.assertEqual(restarted.history, (added, second))

    def test_id_of_a_changeset_that_changed_nothing_survives_a_restart(self):
        graph = KnowledgeGraph(self.store)
        graph.add([ALICE_KNOWS_BOB], author="alice")
        cs = changeset(added=[ALICE_KNOWS_BOB])
        graph.apply(cs)
        graph.delete([ALICE_KNOWS_BOB], author="alice")
        self.restart()
        restarted = KnowledgeGraph(self.store, self.store.load_history())

        with self.assertRaises(ValueError):
            restarted.apply(cs)
        self.assertEqual(len(restarted.store), 0)

    def test_history_does_not_count_as_part_of_the_current_graph(self):
        self.store.apply(changeset(added=[ALICE_NAME, ALICE_AGE]))
        self.store.apply(changeset(removed=[ALICE_NAME]))

        self.assertEqual(len(self.store), 1)
        self.assertEqual(list(self.store.triples()), [ALICE_AGE])
        self.assertEqual(list(self.store.triples(predicate=RDF.type)), [])
        self.assertIn("(1 triples)", repr(self.store))

    def test_history_only_grows(self):
        def history_quads():
            return {quad for quad in self.store._store if quad.graph_name != ox.DefaultGraph()}

        before = history_quads()
        for cs in (
            changeset(added=[ALICE_NAME]),
            changeset(added=[ALICE_AGE], removed=[ALICE_NAME]),
            changeset(added=[ALICE_AGE]),
            changeset(removed=[ALICE_AGE]),
        ):
            self.store.apply(cs)
            after = history_quads()
            self.assertLess(before, after)
            before = after

    def test_failed_write_changes_neither_graph(self):
        graph = KnowledgeGraph(self.store)
        graph.add([ALICE_NAME, ALICE_AGE], author="alice")
        before = set(self.store._store)

        with mock.patch.object(self.store, "_store", FailingStore(self.store._store)):
            with self.assertRaises(OSError):
                graph.update(ALICE_NAME, ALICE_KNOWS_BOB, author="bob")
            with self.assertRaises(OSError):
                graph.add([ALICE_NAME], author="bob")  # an empty changeset

        self.assertEqual(set(self.store._store), before)
        self.assertEqual(len(graph.history), 1)
        # The next write continues as if nothing had happened.
        graph.update(ALICE_NAME, ALICE_KNOWS_BOB, author="bob")
        self.restart()
        self.assertEqual(self.store.load_history(), list(graph.history))

    def test_write_is_one_transaction(self):
        # With a second transaction, a server that is killed in between would leave a
        # current graph and a history that differ.
        with mock.patch.object(self.store, "_store", FailingStore(self.store._store, after=1)):
            self.store.apply(changeset(added=[ALICE_NAME]))
            with self.assertRaises(OSError):
                self.store.apply(changeset(added=[ALICE_AGE], removed=[ALICE_NAME]))

        self.assertEqual(list(self.store.triples()), [ALICE_NAME])
        self.assertEqual([cs.added for cs in self.store.load_history()], [{ALICE_NAME}])


class FailingStore:
    """A pyoxigraph store that allows *after* updates; the next ones fail.

    They fail when all changes are made, just before the commit. ``update`` is the only
    way to write, so no write can slip past it.
    """

    def __init__(self, store, after=0):
        self.store = store
        self.quads_for_pattern = store.quads_for_pattern
        self.after = after

    def __contains__(self, quad):
        return quad in self.store

    def update(self, sparql):
        if self.after == 0:
            sparql += " ; LOAD <file:///does-not-exist>"
        else:
            self.after -= 1
        self.store.update(sparql)


class GetStoreTests(SimpleTestCase):
    def test_missing_parent_folders_are_created(self):
        # data/ is not in git, and pyoxigraph only creates the last folder itself.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        get_store.cache_clear()
        self.addCleanup(get_store.cache_clear)

        with self.settings(KGG_STORE_PATH=Path(directory.name) / "data" / "store"):
            self.assertEqual(len(get_store()), 0)


class DatabaseTests(TestCase):
    def test_no_missing_migrations(self):
        call_command("makemigrations", "--check", "--dry-run", verbosity=0)

    def test_old_history_table_is_gone(self):
        self.assertNotIn("kgg_changesetrecord", connection.introspection.table_names())


class StoreTestCase(TestCase):
    """Gives every test its own empty pyoxigraph store."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings_override = self.settings(KGG_STORE_PATH=directory.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        get_store.cache_clear()
        get_graph.cache_clear()
        self.addCleanup(get_store.cache_clear)
        self.addCleanup(get_graph.cache_clear)


class TriplesApiTests(StoreTestCase):
    def triple(self, obj="Alice", object_type="literal"):
        return {
            "subject": str(ALICE),
            "predicate": str(NAME),
            "object": obj,
            "object_type": object_type,
        }

    def post(self, *triples):
        return self.client.post(
            "/triples",
            {"author": "alice", "triples": list(triples)},
            content_type="application/json",
        )

    def test_added_triple_is_listed_and_stored_as_changeset(self):
        response = self.post(self.triple())

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["added"], [self.triple()])
        self.assertEqual(self.client.get("/triples").json(), [self.triple()])
        self.assertEqual(len(get_store().load_history()), 1)

    def test_adding_an_existing_triple_saves_an_empty_changeset(self):
        self.post(self.triple())

        response = self.post(self.triple())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["added"], [])
        self.assertEqual(len(get_store().load_history()), 2)

    def test_update_replaces_the_triple(self):
        self.post(self.triple())

        response = self.client.patch(
            "/triples",
            {
                "author": "alice",
                "old": self.triple(),
                "new": self.triple("Alice Smith"),
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/triples").json(), [self.triple("Alice Smith")])

    def test_update_of_a_missing_triple_is_404(self):
        response = self.client.patch(
            "/triples",
            {"author": "alice", "old": self.triple(), "new": self.triple("Bob")},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertIn("not in the graph", response.json()["detail"])

    def test_delete_removes_the_triple(self):
        self.post(self.triple())

        response = self.client.delete(
            "/triples",
            {"author": "alice", "triples": [self.triple()]},
            content_type="application/json",
        )

        self.assertEqual(response.json()["removed"], [self.triple()])
        self.assertEqual(self.client.get("/triples").json(), [])

    def test_invalid_iri_is_400(self):
        response = self.post({**self.triple(), "subject": "not an iri"})

        self.assertEqual(response.status_code, 400)

    def test_iri_pyoxigraph_rejects_is_400(self):
        response = self.post({**self.triple(), "subject": "http://example.org/%zz"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/triples").json(), [])


EX = "http://example.org/"
ALICE_NAME_JSON = {
    "subject": EX + "alice", "predicate": EX + "name", "object": "Alice", "object_type": "literal"
}
ALICE_KNOWS_BOB_JSON = {
    "subject": EX + "alice", "predicate": EX + "knows", "object": EX + "bob", "object_type": "iri"
}
BOB_NAME_JSON = {
    "subject": EX + "bob", "predicate": EX + "name", "object": "Bob", "object_type": "literal"
}


class TripleFilterTests(StoreTestCase):
    def setUp(self):
        super().setUp()
        response = self.client.post(
            "/triples",
            {"author": "alice", "triples": [ALICE_NAME_JSON, ALICE_KNOWS_BOB_JSON, BOB_NAME_JSON]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201)

    def assert_found(self, params, expected):
        response = self.client.get("/triples", params)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.json(), expected)

    def test_no_filter_returns_all_triples(self):
        self.assert_found({}, [ALICE_NAME_JSON, ALICE_KNOWS_BOB_JSON, BOB_NAME_JSON])

    def test_filter_by_subject(self):
        self.assert_found({"subject": EX + "alice"}, [ALICE_NAME_JSON, ALICE_KNOWS_BOB_JSON])

    def test_filter_by_predicate(self):
        self.assert_found({"predicate": EX + "name"}, [ALICE_NAME_JSON, BOB_NAME_JSON])

    def test_filter_by_literal_object(self):
        self.assert_found({"object": "Bob", "object_type": "literal"}, [BOB_NAME_JSON])

    def test_filter_by_iri_object(self):
        self.assert_found({"object": EX + "bob", "object_type": "iri"}, [ALICE_KNOWS_BOB_JSON])

    def test_filters_can_be_combined(self):
        self.assert_found({"subject": EX + "alice", "predicate": EX + "name"}, [ALICE_NAME_JSON])

    def test_no_match_returns_empty_list(self):
        self.assert_found({"subject": EX + "carol"}, [])

    def test_invalid_iri_returns_400(self):
        response = self.client.get("/triples", {"subject": "not an iri"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("subject is not a valid absolute IRI", str(response.json()))

    def test_invalid_iri_object_returns_400(self):
        response = self.client.get("/triples", {"object": "not an iri", "object_type": "iri"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("object is not a valid absolute IRI", str(response.json()))

    def test_any_text_is_a_valid_literal_object(self):
        self.assert_found({"object": "not an iri", "object_type": "literal"}, [])

    def test_object_without_object_type_returns_400(self):
        response = self.client.get("/triples", {"object": "Alice"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("object_type is required", str(response.json()))

    def test_object_type_without_object_returns_400(self):
        response = self.client.get("/triples", {"object_type": "literal"})

        self.assertEqual(response.status_code, 400)
        self.assertIn("object is required", str(response.json()))

    def test_empty_parameter_returns_400(self):
        for empty, params in (
            ("subject", {"subject": ""}),
            ("predicate", {"predicate": ""}),
            ("object_type", {"object": "Alice", "object_type": ""}),
        ):
            with self.subTest(empty):
                response = self.client.get("/triples", params)

                self.assertEqual(response.status_code, 400)
                self.assertIn(empty, response.json())

    def test_empty_literal_object_is_a_valid_filter(self):
        self.assert_found({"object": "", "object_type": "literal"}, [])

    def test_iris_with_hash_and_ampersand_are_found_when_url_encoded(self):
        triple = {
            "subject": EX + "a#b",
            "predicate": EX + "link",
            "object": EX + "page?x=1&y=2",
            "object_type": "iri",
        }
        response = self.client.post(
            "/triples", {"author": "alice", "triples": [triple]}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 201)

        # The test client URL-encodes the parameters, as curl --data-urlencode does.
        self.assert_found({"subject": EX + "a#b"}, [triple])
        self.assert_found({"object": EX + "page?x=1&y=2", "object_type": "iri"}, [triple])

    def test_repeated_parameter_returns_400(self):
        response = self.client.get("/triples", {"subject": [EX + "alice", EX + "bob"]})

        self.assertEqual(response.status_code, 400)
        self.assertIn("subject", response.json()["detail"])

    def test_filters_work_with_at(self):
        before_delete = datetime.now(UTC)
        response = self.client.delete(
            "/triples",
            {"author": "alice", "triples": [BOB_NAME_JSON]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)

        self.assert_found({"predicate": EX + "name"}, [ALICE_NAME_JSON])
        self.assert_found(
            {"predicate": EX + "name", "at": before_delete.isoformat()},
            [ALICE_NAME_JSON, BOB_NAME_JSON],
        )


class ApiDocsTests(SimpleTestCase):
    """The OpenAPI schema and the Swagger UI describe the API (issue #6)."""

    def get_schema(self):
        return self.client.get("/schema", {"format": "json"})

    def test_schema_is_an_openapi_document(self):
        response = self.get_schema()

        self.assertEqual(response.status_code, 200)
        self.assertIn("openapi", response.json())
        self.assertIn("paths", response.json())

    def test_swagger_ui_page_loads(self):
        response = self.client.get("/docs")

        self.assertEqual(response.status_code, 200)

    def test_schema_lists_all_triples_methods(self):
        triples = self.get_schema().json()["paths"]["/triples"]

        for method in ["get", "post", "patch", "delete"]:
            with self.subTest(method=method):
                self.assertIn(method, triples)

    def test_schema_documents_the_triple_filters(self):
        get = self.get_schema().json()["paths"]["/triples"]["get"]

        names = {parameter["name"] for parameter in get["parameters"]}
        self.assertEqual(names, {"subject", "predicate", "object", "object_type", "at"})
        self.assertIn("400", get["responses"])
