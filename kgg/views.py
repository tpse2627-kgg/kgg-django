import json
import threading
import uuid
from datetime import datetime
from functools import cache

import kgg_core
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_GET
from kgg_core import (
    ChangesetNotFoundError,
    KnowledgeGraph,
    PageNotFoundError,
    RevertConflictError,
    TripleNotFoundError,
)
from rdflib import URIRef
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .schema import (
    add_triples_schema,
    delete_triples_schema,
    diff_schema,
    history_schema,
    ldes_schema,
    list_triples_schema,
    replace_triple_schema,
    revert_schema,
    rollback_schema,
)
from .serializers import (
    ChangesetSerializer,
    GraphDiffSerializer,
    RevertSerializer,
    RollbackSerializer,
    TripleSerializer,
    TriplesWriteSerializer,
    TripleUpdateSerializer,
)
from .store import get_store

_load_lock = threading.Lock()


@cache
def _load_graph() -> KnowledgeGraph:
    store = get_store()
    graph = KnowledgeGraph(store, store.load_history())
    if not graph.history and any(store.triples()):
        # Not a ValueError: the views answer 400 for those.
        raise RuntimeError(
            "The graph store has triples but no history. It was probably written by an older "
            "version, which kept the history in SQLite. Old data is not converted: stop the "
            f"server, delete the folder {settings.KGG_STORE_PATH} and run 'python manage.py "
            "migrate'. With Docker, run 'docker compose down -v'. To keep the old history, copy "
            "db.sqlite3 first."
        )
    return graph


def get_graph() -> KnowledgeGraph:
    """Return the knowledge graph on the pyoxigraph store, created once per process."""
    # cache alone does not lock: parallel first requests would all open the store.
    with _load_lock:
        return _load_graph()


get_graph.cache_clear = _load_graph.cache_clear


def _bad_request(error):
    """Answer 400 for terms kgg-core accepts but the pyoxigraph store rejects."""
    return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)


def _not_found(error):
    return Response({"detail": str(error)}, status=status.HTTP_404_NOT_FOUND)


def _point(value):
    """Parse a point in the history for /diff: a changeset id, a timestamp or None."""
    if value is None:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return datetime.fromisoformat(value)


def _written(changeset, status_code=status.HTTP_200_OK):
    """Answer with the changeset; the store has already written it to the history."""
    return Response(ChangesetSerializer(changeset).data, status=status_code)


@require_GET
def health(request):
    return JsonResponse({"status": kgg_core.health()})


class TriplesView(APIView):
    @list_triples_schema
    def get(self, request):
        """List all triples, or with ?at= the triples at that time."""
        graph = get_graph()
        if "at" not in request.query_params:
            triples = graph.store.triples()
        else:
            try:
                triples = graph.replay(datetime.fromisoformat(request.query_params["at"])).triples()
            except ValueError as error:
                return _bad_request(error)
        return Response(TripleSerializer(triples, many=True).data)

    @add_triples_schema
    def post(self, request):
        """Add triples and return the changeset of what was really added."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        graph = get_graph()
        try:
            changeset = graph.add(
                body.validated_data["triples"], author=body.validated_data["author"]
            )
        except ValueError as error:
            return _bad_request(error)
        return _written(
            changeset, status.HTTP_200_OK if changeset.is_empty else status.HTTP_201_CREATED
        )

    @replace_triple_schema
    def patch(self, request):
        """Replace one triple by another in a single changeset."""
        body = TripleUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        graph = get_graph()
        try:
            changeset = graph.update(
                body.validated_data["old"],
                body.validated_data["new"],
                author=body.validated_data["author"],
            )
        except TripleNotFoundError as error:
            return _not_found(error)
        except ValueError as error:
            return _bad_request(error)
        return _written(changeset)

    @delete_triples_schema
    def delete(self, request):
        """Delete triples and return the changeset of what was really removed."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        graph = get_graph()
        try:
            changeset = graph.delete(
                body.validated_data["triples"], author=body.validated_data["author"]
            )
        except ValueError as error:
            return _bad_request(error)
        return _written(changeset)


class HistoryView(APIView):
    @history_schema
    def get(self, request):
        """List the changesets, all or those that touched a subject or a triple."""
        subject = request.query_params.get("subject")
        triple = request.query_params.get("triple")
        history = get_graph().history
        if subject is None and triple is None:
            return Response(ChangesetSerializer(history, many=True).data)
        if subject is not None and triple is not None:
            return _bad_request("give subject or triple, not both")
        try:
            if subject is not None:
                target = URIRef(subject)
            else:
                body = TripleSerializer(data=json.loads(triple))
                body.is_valid(raise_exception=True)
                target = body.validated_data
            entries = kgg_core.changes_of(history, target)
        except ValueError as error:
            return _bad_request(error)
        # changes_of() returns no triples, so answer with the changesets themselves.
        by_id = {changeset.id: changeset for changeset in history}
        changesets = [by_id[entry.changeset_id] for entry in entries]
        return Response(ChangesetSerializer(changesets, many=True).data)


class DiffView(APIView):
    @diff_schema
    def get(self, request):
        """Return the net change between two points in the history."""
        try:
            start = _point(request.query_params.get("from"))
            end = _point(request.query_params.get("to"))
            graph_diff = get_graph().diff(start, end)
        except ChangesetNotFoundError as error:
            return _not_found(error)
        except ValueError as error:
            return _bad_request(error)
        return Response(GraphDiffSerializer(graph_diff).data)


class RevertView(APIView):
    @revert_schema
    def post(self, request):
        """Undo one changeset with a new changeset that does the opposite."""
        body = RevertSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            changeset = get_graph().revert(
                body.validated_data["changeset"], author=body.validated_data["author"]
            )
        except ChangesetNotFoundError as error:
            return _not_found(error)
        except RevertConflictError as error:
            triples = sorted(error.triples, key=lambda triple: triple.n3())
            return Response(
                {"detail": str(error), "triples": TripleSerializer(triples, many=True).data},
                status=status.HTTP_409_CONFLICT,
            )
        except ValueError as error:
            return _bad_request(error)
        return _written(changeset, status.HTTP_201_CREATED)


class RollbackView(APIView):
    @rollback_schema
    def post(self, request):
        """Bring the graph back to an earlier state with one new changeset."""
        body = RollbackSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            changeset = get_graph().rollback(
                _point(body.validated_data["to"]), author=body.validated_data["author"]
            )
        except ChangesetNotFoundError as error:
            return _not_found(error)
        except ValueError as error:
            return _bad_request(error)
        return _written(
            changeset, status.HTTP_200_OK if changeset.is_empty else status.HTTP_201_CREATED
        )


class LdesView(APIView):
    def perform_content_negotiation(self, request, force=False):
        # Ignore Accept, so LDES clients asking for N-Triples get no 406.
        return super().perform_content_negotiation(request, force=True)

    @ldes_schema
    def get(self, request):
        """Return one page of the history as an LDES stream in N-Triples."""
        if "page" not in request.query_params:
            return redirect(f"{request.path}?page=1")
        raw = request.query_params["page"]
        # ASCII digits, no leading zero: the page IRI says ?page=<n>, "01" would not match.
        # No int() here: a very long number raises ValueError, caught below.
        if not (raw.isascii() and raw.isdecimal()) or raw.startswith("0"):
            return _bad_request(f"page must be a number from 1, got {raw!r}")
        try:
            page = get_graph().ldes_page(
                int(raw),
                stream_iri=URIRef(request.build_absolute_uri(request.path)),
                # Relative to this URL, so a URL prefix (SCRIPT_NAME) is kept.
                graph_iri=URIRef(request.build_absolute_uri("triples")),
            )
        except PageNotFoundError as error:
            return _not_found(error)
        except ValueError as error:
            return _bad_request(error)
        # Not JSON-LD: it changes xsd:double values, see decision 0004 in kgg-core.
        return HttpResponse(page.serialize(format="nt"), content_type="application/n-triples")
