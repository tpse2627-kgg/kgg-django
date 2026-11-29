"""Database storage for the changeset history of kgg-core.

kgg-core keeps the history in memory. Save every changeset that a
``KnowledgeGraph`` write returns with :func:`save_changeset`, and pass
:func:`load_history` back in when the graph is created again.
"""

from django.db import models
from kgg_core import Changeset, Triple
from rdflib import Graph


class ChangesetRecord(models.Model):
    """One stored changeset. Triples are kept as N-Triples text, one per line."""

    changeset_id = models.UUIDField(unique=True)
    author = models.TextField()
    timestamp = models.DateTimeField()
    source = models.TextField(null=True, blank=True)
    added = models.TextField(blank=True)
    removed = models.TextField(blank=True)

    class Meta:
        # Save order is history order; timestamps can tie or go backwards.
        ordering = ['pk']

    def __str__(self):
        return f'{self.changeset_id} by {self.author}'

    def to_changeset(self) -> Changeset:
        return Changeset(
            id=self.changeset_id,
            added=_from_ntriples(self.added),
            removed=_from_ntriples(self.removed),
            author=self.author,
            timestamp=self.timestamp,
            source=self.source,
        )


def _to_ntriples(triples) -> str:
    graph = Graph()
    for triple in triples:
        graph.add(triple.as_tuple())
    return '\n'.join(sorted(graph.serialize(format='nt').splitlines()))


def _from_ntriples(text: str) -> list[Triple]:
    return [Triple.from_tuple(t) for t in Graph().parse(data=text, format='nt')]


def save_changeset(changeset: Changeset) -> ChangesetRecord:
    """Append *changeset* to the stored history. Saving the same id twice raises IntegrityError."""
    return ChangesetRecord.objects.create(
        changeset_id=changeset.id,
        author=changeset.author,
        timestamp=changeset.timestamp,
        source=changeset.source,
        added=_to_ntriples(changeset.added),
        removed=_to_ntriples(changeset.removed),
    )


def load_history() -> list[Changeset]:
    """Return all stored changesets, oldest first."""
    return [record.to_changeset() for record in ChangesetRecord.objects.all()]
