from functools import cache

import kgg_core
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from kgg_core import KnowledgeGraph, TripleNotFoundError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import load_history, save_changeset
from .serializers import (
    ChangesetSerializer,
    TripleFilterSerializer,
    TripleSerializer,
    TriplesWriteSerializer,
    TripleUpdateSerializer,
)
from .store import get_store


@cache
def get_graph() -> KnowledgeGraph:
    """Return the knowledge graph on the pyoxigraph store, created once per process."""
    return KnowledgeGraph(get_store(), load_history())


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
    def get(self, request):
        """List all triples, or only those matching the optional query parameters."""
        query = TripleFilterSerializer(data=request.query_params.dict())
        query.is_valid(raise_exception=True)
        try:
            triples = get_graph().store.triples(**query.validated_data)
        except ValueError as error:
            return _bad_request(error)
        return Response(TripleSerializer(triples, many=True).data)

    def post(self, request):
        """Add triples and return the changeset of what was really added."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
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

    def patch(self, request):
        """Replace one triple by another in a single changeset."""
        body = TripleUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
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

    def delete(self, request):
        """Delete triples and return the changeset of what was really removed."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            changeset = get_graph().delete(
                body.validated_data["triples"], author=body.validated_data["author"]
            )
        except ValueError as error:
            return _bad_request(error)
        return _write(changeset)
