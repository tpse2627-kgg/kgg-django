import kgg_core
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from kgg_core import InMemoryGraphStore, KnowledgeGraph
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import load_history, save_changeset
from .serializers import (
    ChangesetSerializer,
    TripleFilterSerializer,
    TriplesWriteSerializer,
    TripleSerializer,
    TripleUpdateSerializer,
)

_graph = None


def get_graph():
    """Return the knowledge graph, created on first use from the stored history."""
    global _graph
    if _graph is None:
        history = load_history()
        # Until the pyoxigraph store (#4) exists, the triples live in memory.
        # Replaying the stored history rebuilds them after a server restart.
        store = InMemoryGraphStore()
        for changeset in history:
            store.apply(changeset)
        _graph = KnowledgeGraph(store, history)
    return _graph


def _write(changeset, status_code=status.HTTP_200_OK):
    """Store a changeset that changed something and return it as the response."""
    if not changeset.is_empty:
        save_changeset(changeset)
    return Response(ChangesetSerializer(changeset).data, status=status_code)


@require_GET
def health(request):
    return JsonResponse({"status": kgg_core.health()})


class TriplesView(APIView):
    def get(self, request):
        """List all triples, or only those matching the optional query parameters."""
        query = TripleFilterSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        triples = get_graph().store.triples(**query.validated_data)
        return Response(TripleSerializer(triples, many=True).data)

    def post(self, request):
        """Add triples and return the changeset of what was really added."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        changeset = get_graph().add(
            body.validated_data["triples"], author=body.validated_data["author"]
        )
        status_code = status.HTTP_200_OK if changeset.is_empty else status.HTTP_201_CREATED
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
        except KeyError as error:
            return Response({"detail": error.args[0]}, status=status.HTTP_404_NOT_FOUND)
        return _write(changeset)

    def delete(self, request):
        """Delete triples and return the changeset of what was really removed."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        changeset = get_graph().delete(
            body.validated_data["triples"], author=body.validated_data["author"]
        )
        return _write(changeset)
