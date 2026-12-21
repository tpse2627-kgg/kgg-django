from kgg_core import Triple
from rdflib import Literal, URIRef
from rest_framework import serializers


class TripleSerializer(serializers.Serializer):
    """Converts between the JSON form of a triple and a kgg_core Triple.

    JSON form:
        {"subject": "<IRI>", "predicate": "<IRI>",
         "object": "<IRI or text>", "object_type": "iri" | "literal"}
    """

    subject = serializers.CharField()
    predicate = serializers.CharField()
    # Keep the literal exactly as sent: no trimming, empty text is a valid literal.
    object = serializers.CharField(trim_whitespace=False, allow_blank=True)
    object_type = serializers.ChoiceField(choices=["iri", "literal"])

    def validate(self, data):
        if data["object_type"] == "iri":
            obj = URIRef(data["object"])
        else:
            obj = Literal(data["object"])
        try:
            return Triple(URIRef(data["subject"]), URIRef(data["predicate"]), obj)
        except ValueError as error:
            # The core checks the IRIs and explains what is wrong.
            raise serializers.ValidationError(str(error)) from error

    def to_representation(self, triple):
        is_iri = isinstance(triple.object, URIRef)
        return {
            "subject": str(triple.subject),
            "predicate": str(triple.predicate),
            "object": str(triple.object),
            "object_type": "iri" if is_iri else "literal",
        }


class TriplesWriteSerializer(serializers.Serializer):
    """Request body for adding or deleting triples: who does it, from where, which triples."""

    author = serializers.CharField()
    # Missing or null means no source, empty text is an error like for author.
    source = serializers.CharField(required=False, allow_null=True, default=None)
    triples = TripleSerializer(many=True, allow_empty=False)


class TripleUpdateSerializer(serializers.Serializer):
    """Request body for changing one triple: the old triple is replaced by the new one."""

    author = serializers.CharField()
    # Missing or null means no source, empty text is an error like for author.
    source = serializers.CharField(required=False, allow_null=True, default=None)
    old = TripleSerializer()
    new = TripleSerializer()


class ChangesetSerializer(serializers.Serializer):
    """Response body: the changeset with the triples that really changed."""

    id = serializers.UUIDField()
    author = serializers.CharField()
    source = serializers.CharField(allow_null=True)
    timestamp = serializers.DateTimeField()
    added = TripleSerializer(many=True)
    removed = TripleSerializer(many=True)


class GraphDiffSerializer(serializers.Serializer):
    """Response body of /diff: the net change between two points in the history."""

    added = TripleSerializer(many=True)
    removed = TripleSerializer(many=True)


class ErrorSerializer(serializers.Serializer):
    """Response body of an error: a message that explains what went wrong."""

    detail = serializers.CharField()
