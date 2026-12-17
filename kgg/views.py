import threading
from functools import cache

import kgg_core
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from kgg_core import KnowledgeGraph, TripleNotFoundError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .schema import (
    add_triples_schema,
    delete_triples_schema,
    list_triples_schema,
    replace_triple_schema,
)
from .serializers import (
    ChangesetSerializer,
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


def _written(changeset, status_code=status.HTTP_200_OK):
    """Answer with the changeset; the store has already written it to the history."""
    return Response(ChangesetSerializer(changeset).data, status=status_code)


@require_GET
def health(request):
    return JsonResponse({"status": kgg_core.health()})


class TriplesView(APIView):
    @list_triples_schema
    def get(self, request):
        """List all triples."""
        triples = get_graph().store.triples()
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
            return Response({"detail": str(error)}, status=status.HTTP_404_NOT_FOUND)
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
