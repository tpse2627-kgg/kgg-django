"""The Fuseki implementation of kgg-core's GraphStore.

It holds two graphs: the current graph, and the history as an LDES stream that only
grows. See decisions 0002, 0003 and 0004 in kgg-core.
"""

import dataclasses
import http.client
import json
import threading
from collections.abc import Iterable, Iterator
from functools import cache
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from kgg_core import member_triples, read_history
from kgg_core.ldes import CS, LDES, TREE
from kgg_core.model import Changeset, Object, Triple
from kgg_core.ntriples import NTriple, parse_ntriples
from kgg_core.store import GraphStore, as_triples, check_pattern
from rdflib import RDF, BNode, Graph, Literal, URIRef
from rdflib.namespace import SDO
from rest_framework.exceptions import APIException

# Fixed internal IRIs. The public address of the stream is only known from a request.
# HISTORY is the stream and also the named graph it is stored in.
HISTORY = URIRef("urn:kgg:history")
CURRENT = URIRef("urn:kgg:graph")

# Seconds to wait for a connection, and for Fuseki to answer. It writes 100,000 triples
# in about 10 seconds.
CONNECT_TIMEOUT = 5
TIMEOUT = 120


class FusekiError(APIException):
    """Fuseki cannot be reached or did not do what we asked; the API answers 503."""

    status_code = 503
    default_code = "graph_store_unavailable"


class NoConnectionError(FusekiError):
    """There was no connection to Fuseki, so nothing was sent."""


# Every term that goes into a query or an update passes this function. Triple and
# check_pattern() allow no character in an IRI or a language tag that could end it.
def _term(term: URIRef | BNode | Literal) -> str:
    if isinstance(term, URIRef):
        return f"<{term}>"
    if isinstance(term, BNode):
        return f"_:{term}"
    # A JSON string is also a valid string in SPARQL, with the same escapes.
    text = json.dumps(str(term), ensure_ascii=False)
    if term.language:
        return f"{text}@{term.language}"
    return f"{text}^^<{term.datatype}>" if term.datatype else text


def _text(triples: Iterable[Triple | NTriple]) -> str:
    rows = (t.as_tuple() if isinstance(t, Triple) else t for t in triples)
    return "\n".join(f"{_term(s)} {_term(p)} {_term(o)} ." for s, p, o in rows)


def _history_triples(changeset: Changeset, position: int | None) -> Iterator[NTriple]:
    """Yield what the history graph gets for *changeset*; no *position* if it is empty."""
    # The head is the same every time, so only the first write really adds it.
    yield HISTORY, RDF.type, LDES.EventStream
    yield HISTORY, LDES.sequencePath, SDO.position
    if position is not None:
        yield HISTORY, TREE.member, URIRef(f"urn:uuid:{changeset.id}")
    yield from member_triples(changeset, position, CURRENT, with_source=True)


class FusekiGraphStore(GraphStore):
    """A GraphStore on a Fuseki dataset that also keeps the history of its changesets.

    The current graph is the default graph. The history is the named graph
    ``HISTORY``: :meth:`apply` writes every changeset to both in one update, and
    :meth:`load_history` reads it back. :meth:`add` and :meth:`remove` change only the
    current graph, so use them in tests only.

    *url* is the address of the dataset, it takes queries and updates. Every method
    raises :class:`FusekiError` if Fuseki does not answer or reports an error. Writes hold
    a lock, so each check-then-write is atomic between threads.

    If a write fails, it may still have changed the graph, e.g. when only the answer got
    lost. Then :attr:`stale` is true: a history that was loaded before may miss a change.
    So :meth:`apply` writes nothing more. Use a new store and load the history again, as
    ``get_graph()`` does.
    """

    def __init__(self, url: str) -> None:
        self.url = url
        self.stale = False
        self._lock = threading.Lock()
        # Fuseki runs one update after the other. So an update that an earlier store no
        # longer waits for has ended after this one, and we do not miss its change.
        self._update("INSERT DATA {}")
        # The last member and its position. apply() continues there.
        self._last, self._position = None, 0
        members = f"<{HISTORY}> <{TREE.member}> ?member . ?member <{SDO.position}> ?position"
        for row in self._select(
            f"SELECT ?member ?position {{ GRAPH <{HISTORY}> {{ {members} }} }} "
            "ORDER BY DESC(?position) LIMIT 1"
        ):
            self._last, self._position = row["member"]["value"], int(row["position"]["value"])

    def add(self, triples: Iterable[Triple]) -> int:
        triples = set(as_triples(triples))
        with self._lock:
            new = triples - self._existing(triples)
            self._update(f"INSERT DATA {{\n{_text(new)}\n}}")
        return len(new)

    def remove(self, triples: Iterable[Triple]) -> int:
        triples = set(as_triples(triples))
        with self._lock:
            old = self._existing(triples)
            self._update(f"DELETE DATA {{\n{_text(old)}\n}}")
        return len(old)

    def triples(
        self,
        subject: URIRef | None = None,
        predicate: URIRef | None = None,
        object: Object | None = None,
    ) -> Iterator[Triple]:
        terms = check_pattern(subject, predicate, object)
        pattern = " ".join(
            variable if term is None else _term(term)
            for variable, term in zip(("?s", "?p", "?o"), terms, strict=True)
        )
        # Read everything into a list (a snapshot), so callers can change the
        # store while they iterate over the result.
        return iter([Triple(*t) for t in self._construct(pattern, pattern)])

    def __contains__(self, triple: object) -> bool:
        return isinstance(triple, Triple) and self._ask(_text([triple]))

    def __len__(self) -> int:
        [row] = self._select("SELECT (COUNT(*) AS ?count) { ?s ?p ?o }")
        return int(row["count"]["value"])

    def apply(self, changeset: Changeset) -> Changeset:
        """Apply *changeset* and append it to the history, as one SPARQL update.

        One update is one transaction: if it fails, or a process is killed, both
        graphs are as before. An empty changeset is stored too, so its id stays used,
        but it is not a member of the stream.

        Raises:
            ValueError: if a changeset with the same id is already in the history.
            FusekiError: if the changeset could not be written, or if it is not known
                whether it was, see :attr:`stale`.
        """
        member = f"urn:uuid:{changeset.id}"
        stored = f"GRAPH <{HISTORY}> {{ <{member}> a <{CS.ChangeSet}> }}"
        with self._lock:
            if self.stale:  # another thread was waiting here when a write failed
                raise FusekiError("Nothing was saved: an earlier change failed. Try again.")
            if self._ask(stored):
                raise ValueError(f"changeset {changeset.id} is already in the history")
            existing = self._existing(changeset.removed | changeset.added)
            effective = dataclasses.replace(
                changeset, added=changeset.added - existing, removed=changeset.removed & existing
            )
            position = None if effective.is_empty else self._position + 1
            # The update only writes if our last change is still the last one. Another process
            # could have written too, and Fuseki does not lock it out.
            last = f"GRAPH <{HISTORY}> {{ <{self._last}> <{SDO.position}> {self._position} }}"
            following = f"GRAPH <{HISTORY}> {{ ?member <{SDO.position}> {self._position + 1} }}"
            update = (
                f"DELETE {{\n{_text(effective.removed)}\n}}\n"
                f"INSERT {{\n{_text(effective.added)}\n"
                f"GRAPH <{HISTORY}> {{\n{_text(_history_triples(effective, position))}\n}} }}\n"
                f"WHERE {{ {last if self._last else ''} FILTER NOT EXISTS {{ {following} }} }}"
            )
            update.encode()  # ValueError for an author that is not Unicode, nothing is sent yet
            sent = written = False
            try:
                self._update(update)
                sent = True
                written = self._ask(stored)
            except FusekiError as error:
                if isinstance(error, NoConnectionError) and not sent:
                    raise
                raise FusekiError(
                    f"{error.detail} It is not known if the change was saved, see /history."
                ) from error
            finally:
                self.stale = not written
            if not written:
                raise FusekiError(
                    "Nothing was saved: another process has changed the graph. Try again."
                )
            if position is not None:
                self._last, self._position = member, position
        return effective

    def load_history(self) -> list[Changeset]:
        """Return all changesets ever applied, oldest first, then the empty ones.

        Raises:
            ValueError: if the stored history is damaged, see ``read_history``.
        """
        graph = Graph()
        for triple in self._construct("?s ?p ?o", f"GRAPH <{HISTORY}> {{ ?s ?p ?o }}"):
            graph.add(triple)
        return read_history(graph)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.url!r})"

    # --- SPARQL over HTTP ---------------------------------------------------------

    def _existing(self, triples: Iterable[Triple]) -> set[Triple]:
        """Return those of the *triples* that are in the current graph."""
        rows = "\n".join(f"({' '.join(map(_term, t.as_tuple()))})" for t in triples)
        if not rows:
            return set()
        where = f"VALUES (?s ?p ?o) {{\n{rows}\n}} ?s ?p ?o"
        return {Triple(*t) for t in self._construct("?s ?p ?o", where)}

    def _construct(self, template: str, where: str) -> list[NTriple]:
        query = f"CONSTRUCT {{ {template} }} WHERE {{ {where} }}"
        answer = self._send("query", query, "application/n-triples")
        try:
            return list(parse_ntriples(answer))
        except SyntaxError as error:
            raise FusekiError(f"{self.url} did not answer like Fuseki: {error}") from error

    def _select(self, query: str) -> list[dict]:
        return self._json(query, "results", "bindings")

    def _ask(self, where: str) -> bool:
        return self._json(f"ASK {{ {where} }}", "boolean")

    def _json(self, query: str, *keys: str) -> Any:
        """Return the part of the answer under *keys*."""
        answer = self._send("query", query, "application/sparql-results+json")
        try:
            result = json.loads(answer)
            for key in keys:
                result = result[key]
            return result
        except (KeyError, TypeError, ValueError) as error:  # not JSON, or without the keys
            raise FusekiError(f"{self.url} did not answer like Fuseki: {error!r}") from error

    def _update(self, update: str) -> None:
        self._send("update", update, "*/*")

    def _send(self, operation: str, text: str, accept: str) -> bytes:
        """Send a SPARQL query or update and return the answer."""
        body = text.encode()
        headers = {
            "Content-Type": f"application/sparql-{operation}; charset=utf-8",
            "Accept": accept,
        }
        connected = False
        try:
            address = urlsplit(self.url)
            # A query or fragment would not be sent. Then the tests, which add "-test" to the
            # address, would delete the real data.
            if (
                address.scheme != "http"
                or not address.hostname
                or address.query
                or address.fragment
            ):
                raise ValueError("the address must look like http://127.0.0.1:3030/kgg")
            connection = http.client.HTTPConnection(
                address.hostname, address.port, timeout=CONNECT_TIMEOUT
            )
            try:
                connection.connect()
                connected = True
                connection.sock.settimeout(TIMEOUT)
                connection.request("POST", address.path or "/", body, headers)
                response = connection.getresponse()
                answer = response.read()
            finally:
                connection.close()
        except (OSError, http.client.HTTPException, ValueError) as error:
            reason = str(error) or type(error).__name__
            kind = FusekiError if connected else NoConnectionError
            raise kind(f"Cannot reach Fuseki at {self.url}: {reason}.") from error
        if response.status not in (200, 204):
            reason = f"{response.status} {response.reason}"
            if response.headers.get_content_type() == "text/plain":  # not a page in HTML
                reason += ": " + " ".join(answer.decode(errors="replace").split())[:300]
            raise FusekiError(f"Fuseki at {self.url} answered {reason}.")
        return answer


@cache
def get_store() -> FusekiGraphStore:
    """Return the store at ``settings.KGG_FUSEKI_URL``, created once per process."""
    return FusekiGraphStore(settings.KGG_FUSEKI_URL)
