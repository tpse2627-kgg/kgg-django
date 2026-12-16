from drf_spectacular.openapi import AutoSchema
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiResponse, extend_schema

from .serializers import (
    ChangesetSerializer,
    ErrorSerializer,
    TripleSerializer,
    TriplesWriteSerializer,
    TripleUpdateSerializer,
)


class KggAutoSchema(AutoSchema):
    """OpenAPI schema generation that also documents a request body for DELETE.

    drf-spectacular leaves out DELETE bodies (HTTP gives them no defined meaning),
    but DELETE /triples takes the triples to delete in the body.
    """

    def _get_request_body(self, direction="request"):
        if self.method != "DELETE":
            return super()._get_request_body(direction)
        # shortcut: build the body as for POST, the only check that differs is the method
        self.method = "POST"
        try:
            return super()._get_request_body(direction)
        finally:
            self.method = "DELETE"


# --- Documentation of the /triples methods, used as decorators in views.py ---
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


list_triples_schema = extend_schema(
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

add_triples_schema = extend_schema(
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

replace_triple_schema = extend_schema(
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

delete_triples_schema = extend_schema(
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
