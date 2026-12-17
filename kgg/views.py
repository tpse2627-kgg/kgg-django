import threading
from functools import cache

import kgg_core
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from kgg_core import KnowledgeGraph, TripleNotFoundError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import load_history, save_changeset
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
# Held while a changeset is applied and saved, so the saved order is the applied order.
# Works within one process only, see decision 0003 in kgg-core.
_write_lock = threading.Lock()


@cache
def _load_graph() -> KnowledgeGraph:
    return KnowledgeGraph(get_store(), load_history())


def get_graph() -> KnowledgeGraph:
    """Return the knowledge graph on the pyoxigraph store, created once per process."""
    # cache alone does not lock: parallel first requests would all open the store.
    with _load_lock:
        return _load_graph()


get_graph.cache_clear = _load_graph.cache_clear


def _bad_request(error):
    """Answer 400 for terms kgg-core accepts but the pyoxigraph store rejects."""
    return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)


def _write(changeset, status_code=status.HTTP_200_OK):
    """Store the changeset, also an empty one so its id stays used, and return it."""
    # shortcut: the store is written before the history row, so a failed save
    # leaves the change in the store without history. Undo it or use a
    # transaction when that matters.
    save_changeset(changeset)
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
        with _write_lock:
            try:
                changeset = get_graph().add(
                    body.validated_data["triples"], author=body.validated_data["author"]
                )
            except ValueError as error:
                return _bad_request(error)
            status_code = (
                status.HTTP_200_OK if changeset.is_empty else status.HTTP_201_CREATED
            )
            return _write(changeset, status_code)

    @replace_triple_schema
    def patch(self, request):
        """Replace one triple by another in a single changeset."""
        body = TripleUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        with _write_lock:
            try:
                changeset = get_graph().update(
                    body.validated_data["old"],
                    body.validated_data["new"],
                    author=body.validated_data["author"],
                )
            except TripleNotFoundError as error:
                return Response({"detail": str(error)}, status=status.HTTP_404_NOT_FOUND)
            except ValueError as error:
                return _bad_request(error)
            return _write(changeset)

    @delete_triples_schema
    def delete(self, request):
        """Delete triples and return the changeset of what was really removed."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        with _write_lock:
            try:
                changeset = get_graph().delete(
                    body.validated_data["triples"], author=body.validated_data["author"]
                )
            except ValueError as error:
                return _bad_request(error)
            return _write(changeset)
