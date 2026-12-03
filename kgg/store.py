"""The pyoxigraph implementation of kgg-core's GraphStore, kept on disk."""

import dataclasses
import threading
from collections.abc import Iterable, Iterator
from functools import cache

import pyoxigraph as ox
from django.conf import settings
from kgg_core.model import Changeset, Object, Triple
from kgg_core.store import GraphStore, as_triples, check_pattern
from rdflib import Literal, URIRef

_DEFAULT = ox.DefaultGraph()


def _to_ox(term: URIRef | Literal) -> ox.NamedNode | ox.Literal:
    try:
        return _convert(term)
    except ValueError as error:
        # kgg-core accepts some terms pyoxigraph rejects (odd language tags,
        # IRIs with bad percent encoding).
        raise ValueError(f"pyoxigraph cannot store {term!r}: {error}") from error


def _convert(term: URIRef | Literal) -> ox.NamedNode | ox.Literal:
    if isinstance(term, URIRef):
        return ox.NamedNode(str(term))
    if term.language:
        return ox.Literal(str(term), language=term.language)
    if term.datatype:
        return ox.Literal(str(term), datatype=ox.NamedNode(str(term.datatype)))
    return ox.Literal(str(term))


# pyoxigraph stores typed literals in canonical form, so "1.50"^^xsd:decimal
# comes back as "1.5". Such literals do not keep their lexical form.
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
    the store lives in memory only. Writes hold a lock, so each check-then-write
    is atomic between threads.

    Typed literals are stored in canonical form (see ``_from_ox``). A triple
    with a term pyoxigraph rejects raises ValueError before anything is written.
    """

    def __init__(self, path: str | None = None) -> None:
        self._store = ox.Store(path)
        self._lock = threading.Lock()

    def add(self, triples: Iterable[Triple]) -> int:
        quads = {_quad(t) for t in as_triples(triples)}
        with self._lock:
            new = [q for q in quads if q not in self._store]
            self._store.extend(new)
        return len(new)

    def remove(self, triples: Iterable[Triple]) -> int:
        quads = {_quad(t) for t in as_triples(triples)}
        with self._lock:
            old = [q for q in quads if q in self._store]
            for quad in old:
                self._store.remove(quad)
        return len(old)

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
        if not isinstance(triple, Triple):
            return False
        try:
            return _quad(triple) in self._store
        except ValueError:
            return False  # pyoxigraph cannot hold it, so it is not here

    def __len__(self) -> int:
        return len(self._store)

    def apply(self, changeset: Changeset) -> Changeset:
        """Apply *changeset* atomically, as one SPARQL update (one transaction)."""
        # Convert first, so an unsupported term fails before anything is written.
        quads = {t: _quad(t) for t in changeset.removed | changeset.added}
        with self._lock:
            removed = frozenset(t for t in changeset.removed if quads[t] in self._store)
            added = frozenset(t for t in changeset.added if quads[t] not in self._store)
            if removed or added:
                # pyoxigraph prints a triple in N-Triples syntax, which SPARQL reads.
                def data(triples):
                    return " ".join(f"{quads[t].triple} ." for t in triples)

                self._store.update(
                    f"DELETE DATA {{ {data(removed)} }} ; "
                    f"INSERT DATA {{ {data(added)} }}"
                )
        return dataclasses.replace(changeset, added=added, removed=removed)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({len(self)} triples)"


@cache
def get_store() -> OxigraphGraphStore:
    """Return the store at ``settings.KGG_STORE_PATH``, opened once per process."""
    return OxigraphGraphStore(str(settings.KGG_STORE_PATH))
