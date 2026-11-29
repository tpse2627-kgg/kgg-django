import kgg_core
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from kgg_core import Changeset, InMemoryGraphStore
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import (
    ChangesetSerializer,
    TriplesWriteSerializer,
    TripleSerializer,
    TripleUpdateSerializer,
)

# For now the triples live in memory and are lost when the server restarts.
# The pyoxigraph store (#4) will replace this.
_store = InMemoryGraphStore()


def get_store():
    return _store


@require_GET
def health(request):
    return JsonResponse({"status": kgg_core.health()})


class TriplesView(APIView):
    def get(self, request):
        """List all triples."""
        triples = get_store().triples()
        return Response(TripleSerializer(triples, many=True).data)

    def post(self, request):
        """Add triples and return the changeset of what was really added."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        changeset = Changeset.create(
            added=body.validated_data["triples"],
            author=body.validated_data["author"],
        )
        applied = get_store().apply(changeset)
        return Response(ChangesetSerializer(applied).data, status=status.HTTP_201_CREATED)

    def patch(self, request):
        """Replace one triple by another in a single changeset."""
        body = TripleUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        if body.validated_data["old"] not in get_store():
            return Response({"detail": "old triple not found"}, status=status.HTTP_404_NOT_FOUND)
        changeset = Changeset.create(
            removed=[body.validated_data["old"]],
            added=[body.validated_data["new"]],
            author=body.validated_data["author"],
        )
        applied = get_store().apply(changeset)
        return Response(ChangesetSerializer(applied).data)

    def delete(self, request):
        """Delete triples and return the changeset of what was really removed."""
        body = TriplesWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        changeset = Changeset.create(
            removed=body.validated_data["triples"],
            author=body.validated_data["author"],
        )
        applied = get_store().apply(changeset)
        return Response(ChangesetSerializer(applied).data)
