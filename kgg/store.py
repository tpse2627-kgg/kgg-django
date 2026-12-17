"""The pyoxigraph implementation of kgg-core's GraphStore, kept on disk.

It holds two graphs: the current graph, and the history as an LDES stream that only
grows. See decisions 0003 and 0004 in kgg-core.
"""

import dataclasses
import threading
from collections.abc import Iterable, Iterator
from functools import cache
from pathlib import Path

import pyoxigraph as ox
from django.conf import settings
from kgg_core import member_triples, read_history
from kgg_core.ldes import LDES, TREE
from kgg_core.model import Changeset, Object, Triple
from kgg_core.store import GraphStore, as_triples, check_pattern
from rdflib import RDF, BNode, Literal, URIRef
from rdflib.namespace import SDO

_DEFAULT = ox.DefaultGraph()

# Fixed internal IRIs. The public address of the stream is only known from a request.
# HISTORY is the stream and also the named graph it is stored in.
HISTORY = URIRef("urn:kgg:history")
CURRENT = URIRef("urn:kgg:graph")
_HISTORY = ox.NamedNode(HISTORY)


# Triple checks every term with pyoxigraph, so any Triple converts without error.
def _to_ox(term: URIRef | BNode | Literal) -> ox.NamedNode | ox.BlankNode | ox.Literal:
    if isinstance(term, URIRef):
        return ox.NamedNode(str(term))
    if isinstance(term, BNode):
        return ox.BlankNode(str(term))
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
    # into plain literals. normalize=False, or rdflib changes the text of some values,
    # e.g. "2026-12-18Z"^^xsd:date becomes "2026-12-18".
    return Literal(term.value, datatype=URIRef(term.datatype.value), normalize=False)


def _quad(triple: Triple) -> ox.Quad:
    return ox.Quad(*(_to_ox(term) for term in triple.as_tuple()), _DEFAULT)


def _history_triples(changeset: Changeset, position: int | None) -> Iterator[ox.Triple]:
    """Yield what the history graph gets for *changeset*; no *position* if it is empty."""
    # The head is the same every time, so only the first write really adds it.
    triples = [(HISTORY, RDF.type, LDES.EventStream), (HISTORY, LDES.sequencePath, SDO.position)]
    if position is not None:
        triples.append((HISTORY, TREE.member, URIRef(f"urn:uuid:{changeset.id}")))
    triples += member_triples(changeset, position, CURRENT, with_source=True)
    for triple in triples:
        yield ox.Triple(*(_to_ox(term) for term in triple))


class OxigraphGraphStore(GraphStore):
    """A GraphStore on pyoxigraph that also keeps the history of its changesets.

    The current graph is the default graph. The history is the named graph
    ``HISTORY``: :meth:`apply` writes every changeset to both in one transaction, and
    :meth:`load_history` reads it back. :meth:`add` and :meth:`remove` change only the
    current graph, so use them in tests only.

    With a *path* the triples are kept on disk in that directory; without one
    the store lives in memory only. Writes hold a lock, so each check-then-write
    is atomic between threads.

    Typed literals are stored in canonical form (see ``_from_ox``).
    """

    def __init__(self, path: str | None = None) -> None:
        self._store = ox.Store(path)
        self._lock = threading.Lock()
        members = self._store.quads_for_pattern(_HISTORY, _to_ox(TREE.member), None, _HISTORY)
        # Position of the last member, so that apply() does not count them every time.
        self._position = sum(1 for _ in members)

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
        return isinstance(triple, Triple) and _quad(triple) in self._store

    def __len__(self) -> int:
        return sum(1 for _ in self._store.quads_for_pattern(None, None, None, _DEFAULT))

    def apply(self, changeset: Changeset) -> Changeset:
        """Apply *changeset* and append it to the history, as one SPARQL update.

        One update is one transaction: if it fails, or the process is killed, both
        graphs are as before. An empty changeset is stored too, so its id stays used,
        but it is not a member of the stream.

        Raises:
            ValueError: if a changeset with the same id is already in the history.
        """
        quads = {t: _quad(t) for t in changeset.removed | changeset.added}
        with self._lock:
            member = ox.NamedNode(f"urn:uuid:{changeset.id}")
            if any(self._store.quads_for_pattern(member, None, None, _HISTORY)):
                raise ValueError(f"changeset {changeset.id} is already in the history")
            removed = frozenset(t for t in changeset.removed if quads[t] in self._store)
            added = frozenset(t for t in changeset.added if quads[t] not in self._store)
            effective = dataclasses.replace(changeset, added=added, removed=removed)
            position = None if effective.is_empty else self._position + 1
            # pyoxigraph prints a triple in N-Triples syntax, which SPARQL reads.
            # shortcut: the whole changeset is one text in memory, about 1 GB for 100,000
            # triples. Split larger imports, or write them with Store.extend().
            old = " ".join(f"{quads[t].triple} ." for t in removed)
            new = " ".join(f"{quads[t].triple} ." for t in added)
            entry = " ".join(f"{t} ." for t in _history_triples(effective, position))
            self._store.update(
                f"DELETE DATA {{ {old} }} ; INSERT DATA {{ {new} GRAPH {_HISTORY} {{ {entry} }} }}"
            )
            if position is not None:
                self._position = position
        return effective

    def load_history(self) -> list[Changeset]:
        """Return all changesets ever applied, oldest first, then the empty ones.

        Raises:
            ValueError: if the stored history is damaged, see ``read_history``.
        """
        return read_history(ox.Dataset(self._store.quads_for_pattern(None, None, None, _HISTORY)))

    def __repr__(self) -> str:
        return f"{type(self).__name__}({len(self)} triples)"


@cache
def get_store() -> OxigraphGraphStore:
    """Return the store at ``settings.KGG_STORE_PATH``, opened once per process."""
    # pyoxigraph only creates the last folder itself, and data/ is not in git.
    Path(settings.KGG_STORE_PATH).parent.mkdir(parents=True, exist_ok=True)
    return OxigraphGraphStore(str(settings.KGG_STORE_PATH))
