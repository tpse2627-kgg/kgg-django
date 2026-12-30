from collections.abc import Mapping

from kgg_core import Triple
from rdflib import RDF, XSD, Literal, URIRef
from rest_framework import serializers


class StrictSerializer(serializers.Serializer):
    """A serializer that rejects unknown fields, so a typo is not silently ignored."""

    def to_internal_value(self, data):
        if isinstance(data, Mapping):
            unknown = sorted(set(data) - set(self.fields))
            if unknown:
                raise serializers.ValidationError({name: ["Unknown field."] for name in unknown})
        return super().to_internal_value(data)


class TripleSerializer(StrictSerializer):
    """Converts between the JSON form of a triple and a kgg_core Triple.

    JSON form:
        {"subject": "<IRI>", "predicate": "<IRI>",
         "object": "<IRI or text>", "object_type": "iri" | "literal",
         "datatype": "<IRI>", "language": "<tag>"}

    datatype and language are optional, only for literals, and never both.
    Responses have them only when the literal has a datatype or a language.
    """

    subject = serializers.CharField()
    predicate = serializers.CharField()
    # Keep the literal exactly as sent: no trimming, empty text is a valid literal.
    object = serializers.CharField(trim_whitespace=False, allow_blank=True)
    object_type = serializers.ChoiceField(choices=["iri", "literal"])
    datatype = serializers.CharField(
        required=False,
        allow_null=True,
        help_text="Datatype IRI of a literal, e.g. http://www.w3.org/2001/XMLSchema#integer.",
    )
    language = serializers.CharField(
        required=False, allow_null=True, help_text="Language tag of a literal, e.g. de."
    )

    def validate(self, data):
        datatype = data.get("datatype")
        language = data.get("language")
        if data["object_type"] == "iri" and (datatype is not None or language is not None):
            raise serializers.ValidationError("an IRI has no datatype or language")
        if datatype is not None and language is not None:
            raise serializers.ValidationError("give datatype or language, not both")
        if datatype == str(RDF.langString):
            raise serializers.ValidationError("give language instead of rdf:langString")
        try:
            if data["object_type"] == "iri":
                obj = URIRef(data["object"])
            elif datatype is not None:
                # normalize=False: the core makes the canonical form, rdflib would drop
                # e.g. the timezone of "2026-12-18Z"^^xsd:date.
                obj = Literal(data["object"], datatype=URIRef(datatype), normalize=False)
            else:
                obj = Literal(data["object"], lang=language)
            return Triple(URIRef(data["subject"]), URIRef(data["predicate"]), obj)
        except ValueError as error:
            # The core and rdflib check the terms and explain what is wrong.
            raise serializers.ValidationError(str(error)) from error

    def to_representation(self, triple):
        obj = triple.object
        data = {
            "subject": str(triple.subject),
            "predicate": str(triple.predicate),
            "object": str(obj),
            "object_type": "iri" if isinstance(obj, URIRef) else "literal",
        }
        if isinstance(obj, Literal):
            if obj.language:
                data["language"] = obj.language
            elif obj.datatype is not None and obj.datatype != XSD.string:
                data["datatype"] = str(obj.datatype)
        return data


class TriplesWriteSerializer(StrictSerializer):
    """Request body for adding or deleting triples: who does it, from where, which triples."""

    author = serializers.CharField()
    # Missing or null means no source, empty text is an error like for author.
    source = serializers.CharField(required=False, allow_null=True, default=None)
    triples = TripleSerializer(many=True, allow_empty=False)


class TripleUpdateSerializer(StrictSerializer):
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
