import tempfile
import threading
import uuid
from datetime import UTC, datetime, timedelta, timezone

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from kgg_core import Changeset, InMemoryGraphStore, KnowledgeGraph, Triple
from kgg_core.testing import (
    ALICE,
    ALICE_AGE,
    ALICE_KNOWS_BOB,
    ALICE_KNOWS_CAROL,
    ALICE_NAME,
    ALL,
    BOB_KNOWS_CAROL,
    NAME,
    GraphStoreContract,
)
from rdflib import XSD, Literal, URIRef

from kgg.models import ChangesetRecord, load_history, save_changeset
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


def changeset(added=(), removed=(), author="alice", source=None, timestamp=None):
    return Changeset(
        id=uuid.uuid4(),
        added=added,
        removed=removed,
        author=author,
        timestamp=timestamp or datetime(2026, 11, 29, 12, 0, 0, 123456, tzinfo=UTC),
        source=source,
    )


class ChangesetStorageTests(TestCase):
    def test_saved_changeset_loads_back_equal(self):
        cs = changeset(
            added=[ALICE_KNOWS_BOB, ALICE_NAME], removed=[ALICE_AGE], source="test.ttl"
        )
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_empty_database_has_empty_history(self):
        self.assertEqual(load_history(), [])

    def test_changeset_without_source_loads_back_equal(self):
        cs = changeset(added=[ALICE_KNOWS_BOB])
        save_changeset(cs)

        self.assertIsNone(load_history()[0].source)
        self.assertEqual(load_history(), [cs])

    def test_changeset_with_only_removed_triples_loads_back_equal(self):
        cs = changeset(removed=[ALICE_KNOWS_BOB, BOB_KNOWS_CAROL])
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_history_is_loaded_in_save_order_not_timestamp_order(self):
        late = datetime(2026, 11, 29, tzinfo=UTC)
        first = changeset(added=[ALICE_KNOWS_BOB], timestamp=late)
        second = changeset(added=[ALICE_NAME], timestamp=late - timedelta(days=1))
        third = changeset(added=[ALICE_AGE], timestamp=late)
        for cs in (first, second, third):
            save_changeset(cs)

        self.assertEqual(
            [cs.id for cs in load_history()], [first.id, second.id, third.id]
        )

    def test_tricky_literals_load_back_equal(self):
        literals = [
            Literal("line one\nline two"),
            Literal('she said "hi" \\ bye'),
            Literal("Grüße, 日本語, 🚚"),
            Literal("Alice", lang="en"),
            Literal(""),
        ]
        cs = changeset(added=[Triple(ALICE, NAME, lit) for lit in literals])
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_saving_the_same_changeset_twice_is_rejected(self):
        cs = changeset(added=[ALICE_KNOWS_BOB])
        save_changeset(cs)

        with self.assertRaises(IntegrityError):
            save_changeset(cs)

    def test_knowledge_graph_continues_a_stored_history(self):
        graph = KnowledgeGraph(InMemoryGraphStore())
        save_changeset(graph.add([ALICE_KNOWS_BOB], author="alice", source="api"))
        save_changeset(graph.update(ALICE_KNOWS_BOB, ALICE_KNOWS_CAROL, author="bob"))

        restarted = KnowledgeGraph(
            InMemoryGraphStore(graph.store.triples()), load_history()
        )

        self.assertEqual(restarted.history, graph.history)

    def test_id_of_a_changeset_that_changed_nothing_survives_a_restart(self):
        graph = KnowledgeGraph(InMemoryGraphStore([ALICE_KNOWS_BOB]))
        cs = changeset(added=[ALICE_KNOWS_BOB])
        save_changeset(graph.apply(cs))

        restarted = KnowledgeGraph(InMemoryGraphStore(), load_history())

        self.assertEqual(restarted.history, ())
        with self.assertRaises(ValueError):
            restarted.apply(cs)
        self.assertEqual(len(restarted.store), 0)

    def test_no_missing_migrations(self):
        call_command("makemigrations", "--check", "--dry-run", verbosity=0)

    def test_unicode_iris_and_control_characters_load_back_equal(self):
        cs = changeset(
            added=[
                Triple(
                    URIRef("http://example.org/Grüße"), NAME, Literal("tab\there\rcr")
                ),
                Triple(ALICE, NAME, Literal("01", datatype=XSD.integer)),
            ]
        )
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_explicit_xsd_string_literal_loads_back_as_the_same_triple(self):
        cs = changeset(
            added=[Triple(ALICE, NAME, Literal("Alice", datatype=XSD.string))]
        )
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_timestamp_in_another_timezone_loads_back_as_the_same_instant(self):
        cest = timezone(timedelta(hours=2))
        cs = changeset(
            added=[ALICE_KNOWS_BOB], timestamp=datetime(2026, 6, 1, 14, 0, tzinfo=cest)
        )
        save_changeset(cs)

        self.assertEqual(
            load_history()[0].timestamp, datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        )

    def test_line_separator_characters_in_literals_load_back_equal(self):
        separators = [
            "\x0b",
            "\x0c",
            "\x1c",
            "\x1d",
            "\x1e",
            "\x85",
            "\u2028",
            "\u2029",
        ]
        cs = changeset(
            added=[Triple(ALICE, NAME, Literal(f"page{ch}two")) for ch in separators]
            + [ALICE_KNOWS_BOB]
        )
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])


class ChangesetAdminTests(TestCase):
    def setUp(self):
        admin = User.objects.create_superuser("admin", "admin@example.org", "unused")
        self.client.force_login(admin)

    def test_changesets_are_listed_in_the_admin(self):
        save_changeset(changeset(added=[ALICE_KNOWS_BOB], author="alice"))
        response = self.client.get(reverse("admin:kgg_changesetrecord_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "alice")

    def test_changeset_detail_page_shows_the_triples(self):
        cs = changeset(added=[ALICE_KNOWS_BOB])
        save_changeset(cs)
        record = ChangesetRecord.objects.get()
        response = self.client.get(
            reverse("admin:kgg_changesetrecord_change", args=[record.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(ALICE_KNOWS_BOB.object))

    def test_changesets_cannot_be_added_in_the_admin(self):
        response = self.client.get(reverse("admin:kgg_changesetrecord_add"))
        self.assertEqual(response.status_code, 403)

    def test_changesets_cannot_be_deleted_in_the_admin(self):
        record = save_changeset(changeset(added=[ALICE_KNOWS_BOB]))
        response = self.client.post(
            reverse("admin:kgg_changesetrecord_delete", args=[record.pk]),
            {"post": "yes"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(ChangesetRecord.objects.count(), 1)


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
        self.assertEqual(ChangesetRecord.objects.count(), 1)

    def test_adding_an_existing_triple_saves_an_empty_changeset(self):
        self.post(self.triple())

        response = self.post(self.triple())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["added"], [])
        self.assertEqual(ChangesetRecord.objects.count(), 2)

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
        self.assertEqual(
            self.client.get("/triples").json(), [self.triple("Alice Smith")]
        )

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
        self.client.post(
            "/triples", {"author": "alice", "triples": [triple]}, content_type="application/json"
        )

        # The test client URL-encodes the parameters, as curl --data-urlencode does.
        self.assert_found({"subject": EX + "a#b"}, [triple])
        self.assert_found({"object": EX + "page?x=1&y=2", "object_type": "iri"}, [triple])
