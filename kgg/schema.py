from drf_spectacular.openapi import AutoSchema
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, OpenApiResponse, extend_schema

from .serializers import (
    ChangesetSerializer,
    ErrorSerializer,
    GraphDiffSerializer,
    RevertConflictSerializer,
    RevertSerializer,
    RollbackSerializer,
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


BAD_PARAMETER = OpenApiResponse(ErrorSerializer, description="Invalid query parameter.")

list_triples_schema = extend_schema(
    summary="List all triples",
    parameters=[
        OpenApiParameter(
            "at",
            OpenApiTypes.DATETIME,
            description="Return the triples at this time instead, e.g. 2026-12-06T20:00:00Z. "
            "The timezone is required.",
        ),
    ],
    responses={200: TripleSerializer(many=True), 400: BAD_PARAMETER},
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


history_schema = extend_schema(
    summary="List the history",
    description="Returns all changesets, oldest first, or only those that added or removed "
    "a triple of the subject or the triple. Give at most one of the two.",
    parameters=[
        OpenApiParameter("subject", OpenApiTypes.URI, description="IRI of a subject."),
        OpenApiParameter(
            "triple",
            OpenApiTypes.STR,
            description="A triple in JSON, as in the body of POST /triples.",
            examples=[OpenApiExample("A triple", value=ALICE_NAME)],
        ),
    ],
    responses={200: ChangesetSerializer(many=True), 400: BAD_REQUEST},
    examples=[
        OpenApiExample(
            "One changeset",
            value=[_changeset_example(added=[ALICE_NAME])],
            response_only=True,
        ),
    ],
)

_POINT = (
    "A changeset id (the state right after it) or a timestamp with timezone, "
    "e.g. 2026-12-06T20:00:00Z."
)

diff_schema = extend_schema(
    summary="Compare two points in the history",
    description="Returns the triples added and removed after `from`, up to and including `to`. "
    "Triples added and removed again in between drop out.",
    parameters=[
        OpenApiParameter(
            "from", OpenApiTypes.STR, description=f"{_POINT} Without it: the empty graph."
        ),
        OpenApiParameter(
            "to", OpenApiTypes.STR, description=f"{_POINT} Without it: the current graph."
        ),
    ],
    responses={
        200: GraphDiffSerializer,
        400: OpenApiResponse(
            ErrorSerializer, description="Invalid point, or `from` comes after `to`."
        ),
        404: OpenApiResponse(
            ErrorSerializer, description="The changeset id is not in the history."
        ),
    },
    examples=[
        OpenApiExample(
            "Name changed",
            value={"added": [ALICE_NAME_NEW], "removed": [ALICE_NAME]},
            response_only=True,
        ),
    ],
)

revert_schema = extend_schema(
    summary="Undo one changeset",
    description="Writes a new changeset that removes what the changeset added and adds back "
    "what it removed. The old changeset stays in the history. If a later change touched "
    "the same triples, nothing changes and 409 names them.",
    request=RevertSerializer,
    responses={
        201: ChangesetSerializer,
        400: BAD_REQUEST,
        404: OpenApiResponse(
            ErrorSerializer, description="The changeset id is not in the history."
        ),
        409: OpenApiResponse(
            RevertConflictSerializer,
            description="Later changes touched these triples, nothing was changed.",
        ),
    },
    examples=[
        OpenApiExample(
            "Undo a changeset",
            value={"author": "alice", "changeset": "3f2b8c1e-6d4a-4e2b-9a57-1c0d2e3f4a5b"},
            request_only=True,
        ),
        OpenApiExample(
            "Changeset",
            value=_changeset_example(added=[ALICE_NAME], removed=[ALICE_NAME_NEW]),
            response_only=True,
            status_codes=["201"],
        ),
    ],
)

rollback_schema = extend_schema(
    summary="Roll the graph back",
    description="Writes one new changeset that brings the graph back to its state at `to`. "
    "The later changesets stay in the history. 201 if something changed, 200 if the graph "
    "already was in that state.",
    request=RollbackSerializer,
    responses={
        201: ChangesetSerializer,
        200: OpenApiResponse(
            ChangesetSerializer, description="The graph already was in that state."
        ),
        400: BAD_REQUEST,
        404: OpenApiResponse(
            ErrorSerializer, description="The changeset id is not in the history."
        ),
    },
    examples=[
        OpenApiExample(
            "Back to a time",
            value={"author": "alice", "to": "2026-12-06T20:00:00Z"},
            request_only=True,
        ),
        OpenApiExample(
            "Changeset",
            value=_changeset_example(added=[ALICE_NAME], removed=[ALICE_NAME_NEW]),
            response_only=True,
            status_codes=["201"],
        ),
    ],
)

ldes_schema = extend_schema(
    summary="Read the history as an LDES stream",
    description="Returns one page of the history as a Linked Data Event Stream in N-Triples, "
    "100 changesets per page. Without `page` it redirects to page 1. A full page links "
    "to the next one and does not change any more.",
    parameters=[
        OpenApiParameter("page", OpenApiTypes.INT, description="Number of the page, from 1.")
    ],
    responses={
        (200, "application/n-triples"): OpenApiTypes.STR,
        302: OpenApiResponse(description="No page given: redirect to `?page=1`."),
        400: OpenApiResponse(ErrorSerializer, description="The page is not a number from 1."),
        404: OpenApiResponse(ErrorSerializer, description="The page is past the last page."),
    },
)
