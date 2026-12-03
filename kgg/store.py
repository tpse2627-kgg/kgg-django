"""The pyoxigraph implementation of kgg-core's GraphStore, kept on disk."""

import dataclasses
from collections.abc import Iterable, Iterator
from functools import cache

import pyoxigraph as ox
from django.conf import settings
from kgg_core.model import Changeset, Object, Triple
from kgg_core.store import GraphStore, as_triples, check_pattern
from rdflib import Literal, URIRef

_DEFAULT = ox.DefaultGraph()


def _to_ox(term: URIRef | Literal) -> ox.NamedNode | ox.Literal:
    if isinstance(term, URIRef):
        return ox.NamedNode(str(term))
    if term.language:
        return ox.Literal(str(term), language=term.language)
    if term.datatype:
        return ox.Literal(str(term), datatype=ox.NamedNode(str(term.datatype)))
    return ox.Literal(str(term))


def _from_ox(term: ox.NamedNode | ox.Literal) -> Object:
    if isinstance(term, ox.NamedNode):
        return URIRef(term.value)
    if term.language:
        return Literal(term.value, lang=term.language)
    # pyoxigraph reports plain literals as xsd:string; Triple turns those back
    # into plain literals.
    return Literal(term.value, datatype=URIRef(term.datatype.value))


def _quad(triple: Triple) -> ox.Quad:
    return ox.Quad(*(_to_ox(term) for term in triple.as_tuple()), _DEFAULT)


class OxigraphGraphStore(GraphStore):
    """A GraphStore on pyoxigraph, using its default graph.

    With a *path* the triples are kept on disk in that directory; without one
    the store lives in memory only.
    """

    def __init__(self, path: str | None = None) -> None:
        self._store = ox.Store(path)

    def add(self, triples: Iterable[Triple]) -> int:
        new = [_quad(t) for t in set(as_triples(triples)) if t not in self]
        self._store.extend(new)
        return len(new)

    def remove(self, triples: Iterable[Triple]) -> int:
        removed = 0
        for triple in set(as_triples(triples)):
            if triple in self:
                self._store.remove(_quad(triple))
                removed += 1
        return removed

    def triples(
        self,
        subject: URIRef | None = None,
        predicate: URIRef | None = None,
        object: Object | None = None,
    ) -> Iterator[Triple]:
        pattern = [
            None if term is None else _to_ox(term)
            for term in check_pattern(subject, predicate, object)
        ]
        # Read everything into a list (a snapshot), so callers can change the
        # store while they iterate over the result.
        quads = list(self._store.quads_for_pattern(*pattern, _DEFAULT))
        return iter([Triple(*(_from_ox(t) for t in q.triple)) for q in quads])

    def __contains__(self, triple: object) -> bool:
        return isinstance(triple, Triple) and _quad(triple) in self._store

    def __len__(self) -> int:
        return len(self._store)

    def apply(self, changeset: Changeset) -> Changeset:
        """Apply *changeset* atomically, as one SPARQL update (one transaction)."""
        removed = frozenset(t for t in changeset.removed if t in self)
        added = frozenset(t for t in changeset.added if t not in self)
        if removed or added:
            # pyoxigraph prints a triple in N-Triples syntax, which SPARQL reads.
            def data(triples):
                return " ".join(f"{_quad(t).triple} ." for t in triples)

            self._store.update(
                f"DELETE DATA {{ {data(removed)} }} ; INSERT DATA {{ {data(added)} }}"
            )
        return dataclasses.replace(changeset, added=added, removed=removed)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({len(self)} triples)"


@cache
def get_store() -> OxigraphGraphStore:
    """Return the store at ``settings.KGG_STORE_PATH``, opened once per process."""
    return OxigraphGraphStore(str(settings.KGG_STORE_PATH))
