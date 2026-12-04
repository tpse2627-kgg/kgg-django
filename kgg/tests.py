import uuid
from datetime import UTC, datetime, timedelta, timezone

from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from kgg_core import Changeset, InMemoryGraphStore, KnowledgeGraph, Triple
from kgg_core.testing import (
    ALICE,
    ALICE_AGE,
    ALICE_KNOWS_BOB,
    ALICE_KNOWS_CAROL,
    ALICE_NAME,
    BOB_KNOWS_CAROL,
    NAME,
)
from rdflib import XSD, Literal, URIRef

from kgg import views
from kgg.models import ChangesetRecord, load_history, save_changeset


class HealthTests(TestCase):
    def test_health_returns_ok(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


def changeset(added=(), removed=(), author='alice', source=None, timestamp=None):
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
            added=[ALICE_KNOWS_BOB, ALICE_NAME], removed=[ALICE_AGE], source='test.ttl'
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

        self.assertEqual([cs.id for cs in load_history()], [first.id, second.id, third.id])

    def test_tricky_literals_load_back_equal(self):
        literals = [
            Literal('line one\nline two'),
            Literal('she said "hi" \\ bye'),
            Literal('Grüße, 日本語, 🚚'),
            Literal('Alice', lang='en'),
            Literal(''),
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
        save_changeset(graph.add([ALICE_KNOWS_BOB], author='alice', source='api'))
        save_changeset(graph.update(ALICE_KNOWS_BOB, ALICE_KNOWS_CAROL, author='bob'))

        restarted = KnowledgeGraph(InMemoryGraphStore(graph.store.triples()), load_history())

        self.assertEqual(restarted.history, graph.history)

    def test_no_missing_migrations(self):
        call_command('makemigrations', '--check', '--dry-run', verbosity=0)

    def test_unicode_iris_and_control_characters_load_back_equal(self):
        cs = changeset(
            added=[
                Triple(URIRef('http://example.org/Grüße'), NAME, Literal('tab\there\rcr')),
                Triple(ALICE, NAME, Literal('01', datatype=XSD.integer)),
            ]
        )
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_explicit_xsd_string_literal_loads_back_as_the_same_triple(self):
        cs = changeset(added=[Triple(ALICE, NAME, Literal('Alice', datatype=XSD.string))])
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_timestamp_in_another_timezone_loads_back_as_the_same_instant(self):
        cest = timezone(timedelta(hours=2))
        cs = changeset(added=[ALICE_KNOWS_BOB], timestamp=datetime(2026, 6, 1, 14, 0, tzinfo=cest))
        save_changeset(cs)

        self.assertEqual(load_history()[0].timestamp, datetime(2026, 6, 1, 12, 0, tzinfo=UTC))

    def test_line_separator_characters_in_literals_load_back_equal(self):
        separators = ['\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\x85', '\u2028', '\u2029']
        cs = changeset(
            added=[Triple(ALICE, NAME, Literal(f'page{ch}two')) for ch in separators]
            + [ALICE_KNOWS_BOB]
        )
        save_changeset(cs)

        self.assertEqual(load_history(), [cs])

    def test_empty_changeset_is_not_saved(self):
        with self.assertRaises(ValueError):
            save_changeset(changeset())

        self.assertEqual(ChangesetRecord.objects.count(), 0)


class ChangesetAdminTests(TestCase):
    def setUp(self):
        admin = User.objects.create_superuser('admin', 'admin@example.org', 'unused')
        self.client.force_login(admin)

    def test_changesets_are_listed_in_the_admin(self):
        save_changeset(changeset(added=[ALICE_KNOWS_BOB], author='alice'))
        response = self.client.get(reverse('admin:kgg_changesetrecord_changelist'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'alice')

    def test_changeset_detail_page_shows_the_triples(self):
        cs = changeset(added=[ALICE_KNOWS_BOB])
        save_changeset(cs)
        record = ChangesetRecord.objects.get()
        response = self.client.get(reverse('admin:kgg_changesetrecord_change', args=[record.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(ALICE_KNOWS_BOB.object))

    def test_changesets_cannot_be_added_in_the_admin(self):
        response = self.client.get(reverse('admin:kgg_changesetrecord_add'))
        self.assertEqual(response.status_code, 403)

    def test_changesets_cannot_be_deleted_in_the_admin(self):
        record = save_changeset(changeset(added=[ALICE_KNOWS_BOB]))
        response = self.client.post(
            reverse('admin:kgg_changesetrecord_delete', args=[record.pk]), {'post': 'yes'}
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(ChangesetRecord.objects.count(), 1)


EX = 'http://example.org/'
ALICE_NAME_JSON = {
    'subject': EX + 'alice', 'predicate': EX + 'name', 'object': 'Alice', 'object_type': 'literal'
}
ALICE_KNOWS_BOB_JSON = {
    'subject': EX + 'alice', 'predicate': EX + 'knows', 'object': EX + 'bob', 'object_type': 'iri'
}
BOB_NAME_JSON = {
    'subject': EX + 'bob', 'predicate': EX + 'name', 'object': 'Bob', 'object_type': 'literal'
}


class TripleFilterTests(TestCase):
    def setUp(self):
        # The graph is kept between requests; every test starts with a new one.
        views._graph = None
        self.addCleanup(setattr, views, '_graph', None)
        response = self.client.post(
            '/triples',
            {'author': 'alice', 'triples': [ALICE_NAME_JSON, ALICE_KNOWS_BOB_JSON, BOB_NAME_JSON]},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)

    def assert_found(self, params, expected):
        response = self.client.get('/triples', params)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.json(), expected)

    def test_no_filter_returns_all_triples(self):
        self.assert_found({}, [ALICE_NAME_JSON, ALICE_KNOWS_BOB_JSON, BOB_NAME_JSON])

    def test_filter_by_subject(self):
        self.assert_found({'subject': EX + 'alice'}, [ALICE_NAME_JSON, ALICE_KNOWS_BOB_JSON])

    def test_filter_by_predicate(self):
        self.assert_found({'predicate': EX + 'name'}, [ALICE_NAME_JSON, BOB_NAME_JSON])

    def test_filter_by_literal_object(self):
        self.assert_found({'object': 'Bob', 'object_type': 'literal'}, [BOB_NAME_JSON])

    def test_filter_by_iri_object(self):
        self.assert_found({'object': EX + 'bob', 'object_type': 'iri'}, [ALICE_KNOWS_BOB_JSON])

    def test_filters_can_be_combined(self):
        self.assert_found({'subject': EX + 'alice', 'predicate': EX + 'name'}, [ALICE_NAME_JSON])

    def test_no_match_returns_empty_list(self):
        self.assert_found({'subject': EX + 'carol'}, [])

    def test_invalid_iri_returns_400(self):
        response = self.client.get('/triples', {'subject': 'not an iri'})

        self.assertEqual(response.status_code, 400)
        self.assertIn('subject is not a valid absolute IRI', str(response.json()))

    def test_invalid_iri_object_returns_400(self):
        response = self.client.get('/triples', {'object': 'not an iri', 'object_type': 'iri'})

        self.assertEqual(response.status_code, 400)
        self.assertIn('object is not a valid absolute IRI', str(response.json()))

    def test_any_text_is_a_valid_literal_object(self):
        self.assert_found({'object': 'not an iri', 'object_type': 'literal'}, [])

    def test_object_without_object_type_returns_400(self):
        response = self.client.get('/triples', {'object': 'Alice'})

        self.assertEqual(response.status_code, 400)
        self.assertIn('object_type is required', str(response.json()))
