import itertools
import socket
import threading
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta, timezone
from unittest import mock

from django.conf import settings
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

from kgg.store import HISTORY, FusekiError, FusekiGraphStore, get_store
from kgg.testing import empty_store, restart


class HealthTests(TestCase):
    def test_health_returns_ok(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


class FusekiGraphStoreTests(GraphStoreContract, SimpleTestCase):
    def make_store(self):
        return empty_store()

    def test_triples_survive_reopening_the_store(self):
        store = self.make_store()
        store.add(ALL)

        self.assertEqual(set(FusekiGraphStore(store.url).triples()), ALL)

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

    def test_core_rejects_terms_fuseki_cannot_store(self):
        # The store relies on this: Triple checks every term, so a bad one never
        # reaches the store.
        bad = [
            (ALICE, NAME, Literal("x", lang="a")),
            (ALICE, NAME, Literal("x", lang="en-a")),
            (ALICE, URIRef("http://ex.org/%zz"), Literal("x")),
            (ALICE, URIRef("http://ex.org/> ?o } ; DROP ALL #"), Literal("x")),
            (URIRef("http://ex.org/a/../b"), NAME, Literal("x")),
            (ALICE, NAME, Literal("9" * 30, datatype=XSD.integer)),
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
        self.store = empty_store()

    def restart(self):
        self.store = FusekiGraphStore(self.store.url)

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

    def test_history_only_grows(self):
        def history_triples():
            return set(self.store._construct("?s ?p ?o", f"GRAPH <{HISTORY}> {{ ?s ?p ?o }}"))

        before = history_triples()
        for cs in (
            changeset(added=[ALICE_NAME]),
            changeset(added=[ALICE_AGE], removed=[ALICE_NAME]),
            changeset(added=[ALICE_AGE]),
            changeset(removed=[ALICE_AGE]),
        ):
            self.store.apply(cs)
            after = history_triples()
            self.assertLess(before, after)
            before = after

    def test_failed_write_changes_neither_graph(self):
        first = self.store.apply(changeset(added=[ALICE_NAME, ALICE_AGE]))

        for failing in (
            changeset(added=[ALICE_KNOWS_BOB], removed=[ALICE_NAME]),
            changeset(added=[ALICE_NAME]),  # changes nothing
        ):
            graph = KnowledgeGraph(self.store, self.store.load_history())
            with failing_updates(self.store), self.assertRaises(FusekiError):
                graph.apply(failing)

            self.assertEqual(set(self.store.triples()), {ALICE_NAME, ALICE_AGE})
            self.assertEqual(self.store.load_history(), [first])
            self.assertEqual(graph.history, (first,))
            self.restart()
        # The next write continues as if nothing had happened.
        graph = KnowledgeGraph(self.store, self.store.load_history())
        graph.update(ALICE_NAME, ALICE_KNOWS_BOB, author="bob")
        self.restart()
        self.assertEqual(self.store.load_history(), list(graph.history))

    def test_store_writes_nothing_after_a_failed_write(self):
        # The write of another thread can wait for the lock meanwhile. It must not go on,
        # because the history in memory may miss a change.
        with failing_updates(self.store), self.assertRaises(FusekiError):
            self.store.apply(changeset(added=[ALICE_NAME]))

        with self.assertRaisesRegex(FusekiError, "Nothing was saved"):
            self.store.apply(changeset(added=[ALICE_AGE]))
        self.assertTrue(self.store.stale)
        self.assertEqual(self.store.load_history(), [])

    def test_text_that_is_not_unicode_is_rejected_before_anything_is_sent(self):
        with self.assertRaises(ValueError):
            self.store.apply(changeset(added=[ALICE_NAME], source="\ud800.ttl"))

        self.assertFalse(self.store.stale)
        self.assert_loads_back(changeset(added=[ALICE_AGE]))

    def test_new_store_waits_for_a_write_that_an_old_one_gave_up(self):
        update = self.store._update
        # Counts 27 million rows, so the write is still running when we no longer wait for it.
        rows = " ".join(f"VALUES ?{name} {{ {'1 ' * 300} }}" for name in "abc")
        slow = f"WHERE {{ {{ SELECT (COUNT(*) AS ?count) {{ {rows} }} }}"

        def slow_update(text):
            with mock.patch("kgg.store.TIMEOUT", 0.2):
                update(text.replace("WHERE {", slow))

        cs = changeset(added=[ALICE_NAME])
        with (
            mock.patch.object(self.store, "_update", slow_update),
            self.assertRaisesRegex(FusekiError, "timed out.*not known if the change was saved"),
        ):
            self.store.apply(cs)

        self.restart()
        self.assertEqual(self.store.load_history(), [cs])

    def test_write_is_one_transaction(self):
        # With a second transaction, a server that is killed in between would leave a
        # current graph and a history that differ.
        with failing_updates(self.store, after=1):
            self.store.apply(changeset(added=[ALICE_NAME]))
            with self.assertRaises(FusekiError):
                self.store.apply(changeset(added=[ALICE_AGE], removed=[ALICE_NAME]))

        self.assertEqual(list(self.store.triples()), [ALICE_NAME])
        self.assertEqual([cs.added for cs in self.store.load_history()], [{ALICE_NAME}])

    def test_int_and_integer_are_different_in_graph_and_history(self):
        five = Triple(ALICE, NAME, Literal("5", datatype=XSD.int))
        whole_five = Triple(ALICE, NAME, Literal("5", datatype=XSD.integer))
        graph = KnowledgeGraph(self.store)

        graph.add([five], author="alice")
        self.restart()
        self.assertEqual(list(self.store.triples()), [five])

        graph = KnowledgeGraph(self.store, self.store.load_history())
        graph.update(five, whole_five, author="alice")
        self.restart()

        self.assertEqual(list(self.store.triples()), [whole_five])
        first, second = self.store.load_history()
        self.assertEqual(first.added, {five})
        self.assertEqual((second.removed, second.added), ({five}, {whole_five}))

    def test_graph_and_history_agree_on_how_values_are_written(self):
        texts = [("1.50", XSD.decimal), ("1e3", XSD.double), ("1", XSD.boolean), ("+7", XSD.int)]
        triples = [
            Triple(ALICE, NAME, Literal(text, datatype=datatype, normalize=False))
            for text, datatype in texts
        ]
        self.store.apply(changeset(added=triples))
        self.restart()

        # What Fuseki itself says, without the changes that Triple makes.
        statement = f"?x <{RDF.object}> ?value"
        in_graph = self.store._select("SELECT ?value { ?s ?p ?value }")
        in_history = self.store._select(f"SELECT ?value {{ GRAPH <{HISTORY}> {{ {statement} }} }}")
        values = {row["value"]["value"] for row in in_graph}
        self.assertEqual(values, {"1.5", "1000.0e0", "true", "7"})
        self.assertEqual({row["value"]["value"] for row in in_history}, values)

    def test_another_process_does_not_damage_the_history(self):
        other = FusekiGraphStore(self.store.url)
        for name in ("first change", "second change"):
            with self.subTest(name):
                mine = self.store.apply(changeset(added=[Triple(ALICE, NAME, Literal(name))]))
                with self.assertRaisesRegex(FusekiError, "Nothing was saved: another process"):
                    other.apply(changeset(added=[ALICE_NAME]))

                self.assertTrue(other.stale)
                self.assertNotIn(ALICE_NAME, self.store)
                self.assertEqual(self.store.load_history()[-1], mine)
                other = FusekiGraphStore(self.store.url)
                self.store, other = other, self.store

    def test_history_deleted_by_another_process_is_noticed(self):
        self.store.apply(changeset(added=[ALICE_NAME]))
        self.store._update("DROP ALL")

        with self.assertRaisesRegex(FusekiError, "Nothing was saved"):
            self.store.apply(changeset(added=[ALICE_AGE]))
        self.assertEqual(self.store.load_history(), [])


def failing_updates(store, after=0):
    """Allow *after* updates of *store*; the next ones fail.

    They fail when all changes are made, just before the commit. ``_update`` is the only
    way to write, so no write can slip past it.
    """
    update = store._update
    texts = itertools.chain([""] * after, itertools.repeat(" ; LOAD <file:///does-not-exist>"))
    return mock.patch.object(store, "_update", lambda text: update(text + next(texts)))


class UnreachableFusekiTests(SimpleTestCase):
    """The API answers 503 while Fuseki has a problem, and works again afterwards."""

    def setUp(self):
        empty_store()
        self.addCleanup(restart)

    def add(self, name):
        triple = {"subject": str(ALICE), "predicate": str(NAME), "object": name}
        body = {"author": "alice", "triples": [{**triple, "object_type": "literal"}]}
        return self.client.post("/triples", body, content_type="application/json")

    def names(self):
        """Return the names in the graph, and the ones in the history in memory."""
        listed = [triple["object"] for triple in self.client.get("/triples").json()]
        history = [change["added"][0]["object"] for change in self.client.get("/history").json()]
        return sorted(listed), history

    def assert_unavailable(self, response, message):
        self.assertEqual(response.status_code, 503)
        self.assertRegex(response.json()["detail"], message)

    def test_wrong_addresses(self):
        with socket.create_server(("127.0.0.1", 0)) as silent:  # accepts, but never answers
            port = silent.getsockname()[1]
            wrong = {
                "http://127.0.0.1:1/kgg": "Cannot reach Fuseki at http://127.0.0.1:1/kgg: ",
                f"http://127.0.0.1:{port}/kgg": "timed out",
                f"{settings.KGG_FUSEKI_URL}-missing": "answered 40[45]",
                "127.0.0.1:3030/kgg": "must look like",
                f"{settings.KGG_FUSEKI_URL}?x=1": "must look like",
                f"{settings.KGG_FUSEKI_URL}#x": "must look like",
                "http://127.0.0.1:port/kgg": "port",
            }
            for url, message in wrong.items():
                restart()
                with (
                    self.subTest(url=url),
                    self.settings(KGG_FUSEKI_URL=url),
                    mock.patch("kgg.store.TIMEOUT", 0.1),
                ):
                    for path in ("/triples", "/history", "/diff", "/ldes?page=1"):
                        self.assert_unavailable(self.client.get(path), message)
                    self.assert_unavailable(self.add("Alice"), message)
                    self.assertEqual(self.client.get("/health").status_code, 200)

    def test_answers_that_are_not_from_fuseki(self):
        for answer in (b"<html>", b"{}", b"[]", b"1", b'{"results": []}'):
            restart()
            with (
                self.subTest(answer=answer),
                mock.patch.object(FusekiGraphStore, "_send", return_value=answer),
            ):
                self.assert_unavailable(self.client.get("/triples"), "did not answer like Fuseki")
                self.assert_unavailable(self.add("Alice"), "did not answer like Fuseki")

    def test_works_again_when_fuseki_is_back(self):
        self.add("before")
        with mock.patch("http.client.HTTPConnection.connect", side_effect=ConnectionRefusedError):
            self.assert_unavailable(self.client.get("/triples"), "Cannot reach Fuseki")
            self.assert_unavailable(self.add("during"), "Cannot reach Fuseki")
        self.assertEqual(self.add("after").status_code, 201)
        self.assertEqual(self.names(), (["after", "before"], ["before", "after"]))

    def test_failed_write_is_in_neither_graph_nor_history(self):
        self.add("before")
        with failing_updates(get_store()):
            self.assert_unavailable(self.add("during"), "not known if the change was saved")
        self.assertEqual(self.names(), (["before"], ["before"]))
        self.assertEqual(self.add("after").status_code, 201)
        self.assertEqual(self.names(), (["after", "before"], ["before", "after"]))

    def test_message_says_if_the_change_may_be_saved(self):
        refused = mock.patch(
            "http.client.HTTPConnection.connect", side_effect=ConnectionRefusedError("refused")
        )
        send = FusekiGraphStore._send
        updates = []

        def before_the_update(store, operation, *args):
            with refused if operation == "update" else nullcontext():
                return send(store, operation, *args)

        def after_the_update(store, operation, *args):
            with refused if updates else nullcontext():
                answer = send(store, operation, *args)
            updates.extend([operation] if operation == "update" else [])
            return answer

        self.add("before")
        with mock.patch.object(FusekiGraphStore, "_send", before_the_update):
            self.assert_unavailable(self.add("first"), r"refused\.$")
        self.client.get("/triples")  # opens a new store, which sends an update too
        with mock.patch.object(FusekiGraphStore, "_send", after_the_update):
            self.assert_unavailable(self.add("second"), "not known if the change was saved")
        self.assertEqual(self.names(), (["before", "second"], ["before", "second"]))

    def test_write_with_a_lost_answer_is_in_graph_and_history(self):
        self.add("before")
        update = get_store()._update

        def lose_answer(text):
            update(text)
            raise FusekiError("timed out")

        with mock.patch.object(get_store(), "_update", lose_answer):
            self.assert_unavailable(self.add("during"), "not known if the change was saved")
        self.assertEqual(self.names(), (["before", "during"], ["before", "during"]))
        self.assertEqual(self.add("after").status_code, 201)
        self.assertEqual(self.names()[1], ["before", "during", "after"])

    def test_change_by_another_process_is_in_graph_and_history(self):
        self.add("before")
        FusekiGraphStore(settings.KGG_FUSEKI_URL).apply(
            changeset(added=[Triple(ALICE, NAME, Literal("other process"))])
        )
        self.assert_unavailable(self.add("during"), "Nothing was saved")
        self.assertEqual(self.add("after").status_code, 201)
        self.assertEqual(self.names()[1], ["before", "other process", "after"])

    def test_author_that_is_not_unicode_is_400(self):
        body = '{"author": "\\ud800", "triples": [{"subject": "urn:a", "predicate": "urn:b", '
        body += '"object": "c", "object_type": "literal"}]}'
        response = self.client.post("/triples", body, content_type="application/json")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(get_store().stale)


class DatabaseTests(TestCase):
    def test_no_missing_migrations(self):
        call_command("makemigrations", "--check", "--dry-run", verbosity=0)

    def test_old_history_table_is_gone(self):
        self.assertNotIn("kgg_changesetrecord", connection.introspection.table_names())


class TriplesApiTests(TestCase):
    def setUp(self):
        empty_store()
        self.addCleanup(restart)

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

    def test_iri_fuseki_cannot_store_is_400(self):
        response = self.post({**self.triple(), "subject": "http://example.org/%zz"})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/triples").json(), [])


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
