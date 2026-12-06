from functools import cache

import kgg_core
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiResponse, extend_schema
from kgg_core import KnowledgeGraph, TripleNotFoundError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import load_history, save_changeset
from .serializers import (
    ChangesetSerializer,
    ErrorSerializer,
    TripleSerializer,
    TriplesWriteSerializer,
    TripleUpdateSerializer,
)
from .store import get_store


@cache
def get_graph() -> KnowledgeGraph:
    """Return the knowledge graph on the pyoxigraph store, created once per process."""
    return KnowledgeGraph(get_store(), load_history())


# --- API documentation (OpenAPI schema at /schema, Swagger UI at /docs) ---
# The examples are the same as in the README, section "Triples API".

ALICE_NAME = {
    "subject": "http://example.org/alice",
    "predicate": "http://xmlns.com/foaf/0.1/name",
    "object": "Alice",
    "object_type": "literal",
}
ALICE_NAME_NEW = {**ALICE_NAME, "object": "Alice Smith"}
ALICE_KNOWS_BOB = {
    "subject": "http://example.org/alice",
    "predicate": "http://xmlns.com/foaf/0.1/knows",
    "object": "http://example.org/bob",
    "object_type": "iri",
}


def _changeset_example(added=(), removed=()):
    return {
        "id": "3f2b8c1e-6d4a-4e2b-9a57-1c0d2e3f4a5b",
        "author": "alice",
        "timestamp": "2026-12-06T20:00:00Z",
        "added": list(added),
        "removed": list(removed),
    }


BAD_REQUEST = OpenApiResponse(
    response=OpenApiTypes.OBJECT,
    description="Invalid input: a missing or wrong field (an error per field), "
    'or a term the store cannot keep ({"detail": "..."}).',
)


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
    @extend_schema(
        summary="List all triples",
        responses={200: TripleSerializer(many=True)},
        examples=[
            OpenApiExample(
                "Two triples",
                value=[ALICE_NAME, ALICE_KNOWS_BOB],
                response_only=True,
            ),
        ],
    )
    def get(self, request):
        """List all triples."""
        triples = get_graph().store.triples()
        return Response(TripleSerializer(triples, many=True).data)

    @extend_schema(
        summary="Add triples",
        description="Returns the changeset of the triples that were really added: "
        "201 if something was added, 200 if all triples already existed.",
        request=TriplesWriteSerializer,
        responses={
            201: ChangesetSerializer,
            200: OpenApiResponse(
                ChangesetSerializer, description="All triples already existed, nothing added."
            ),
            400: BAD_REQUEST,
        },
        examples=[
            OpenApiExample(
                "Add two triples",
                value={"author": "alice", "triples": [ALICE_NAME, ALICE_KNOWS_BOB]},
                request_only=True,
            ),
            OpenApiExample(
                "Changeset",
                value=_changeset_example(added=[ALICE_NAME, ALICE_KNOWS_BOB]),
                response_only=True,
                status_codes=["201"],
            ),
        ],
    )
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

    @extend_schema(
        summary="Replace one triple",
        description="Replaces the old triple by the new one in a single changeset.",
        request=TripleUpdateSerializer,
        responses={
            200: ChangesetSerializer,
            400: BAD_REQUEST,
            404: OpenApiResponse(ErrorSerializer, description="The old triple does not exist."),
        },
        examples=[
            OpenApiExample(
                "Change a name",
                value={"author": "alice", "old": ALICE_NAME, "new": ALICE_NAME_NEW},
                request_only=True,
            ),
            OpenApiExample(
                "Changeset",
                value=_changeset_example(added=[ALICE_NAME_NEW], removed=[ALICE_NAME]),
                response_only=True,
                status_codes=["200"],
            ),
            OpenApiExample(
                "Old triple not found",
                value={
                    "detail": "triple to update is not in the graph: "
                    '<http://example.org/alice> <http://xmlns.com/foaf/0.1/name> "Alice"'
                },
                response_only=True,
                status_codes=["404"],
            ),
        ],
    )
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

    @extend_schema(
        summary="Delete triples",
        description="Returns the changeset of the triples that were really removed.",
        request=TriplesWriteSerializer,
        responses={200: ChangesetSerializer, 400: BAD_REQUEST},
        examples=[
            OpenApiExample(
                "Delete one triple",
                value={"author": "alice", "triples": [ALICE_KNOWS_BOB]},
                request_only=True,
            ),
            OpenApiExample(
                "Changeset",
                value=_changeset_example(removed=[ALICE_KNOWS_BOB]),
                response_only=True,
                status_codes=["200"],
            ),
        ],
    )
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
