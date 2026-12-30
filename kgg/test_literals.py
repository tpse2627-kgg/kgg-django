"""API tests for datatypes and languages of literals (#35)."""

from .test_api import ALICE_KNOWS_BOB, ALICE_NAME, TriplesApiTestCase

XSD = "http://www.w3.org/2001/XMLSchema#"

ALICE_AGE = {
    "subject": "http://example.org/alice",
    "predicate": "http://xmlns.com/foaf/0.1/age",
    "object": "42",
    "object_type": "literal",
    "datatype": XSD + "integer",
}
HAND_DE = {
    "subject": "http://example.org/hand",
    "predicate": "http://www.w3.org/2000/01/rdf-schema#label",
    "object": "Hand",
    "object_type": "literal",
    "language": "de",
}


class LiteralTests(TriplesApiTestCase):
    def test_datatype_and_language_are_kept(self):
        response = self.add(ALICE_AGE, HAND_DE)

        self.assertEqual(response.status_code, 201)
        self.assertCountEqual(response.json()["added"], [ALICE_AGE, HAND_DE])
        self.assertCountEqual(self.listed(), [ALICE_AGE, HAND_DE])

    def test_they_survive_a_restart(self):
        self.add(ALICE_AGE, HAND_DE)

        self.restart()

        self.assertCountEqual(self.listed(), [ALICE_AGE, HAND_DE])

    def test_plain_literal_has_no_extra_fields(self):
        self.add(ALICE_NAME, ALICE_KNOWS_BOB)

        self.assertCountEqual(self.listed(), [ALICE_NAME, ALICE_KNOWS_BOB])

    def test_xsd_string_is_a_plain_literal(self):
        self.add({**ALICE_NAME, "datatype": XSD + "string"})

        self.assertEqual(self.listed(), [ALICE_NAME])

    def test_null_means_not_given(self):
        response = self.add({**ALICE_NAME, "datatype": None, "language": None})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.listed(), [ALICE_NAME])

    def test_value_and_language_are_stored_in_canonical_form(self):
        self.add({**ALICE_AGE, "object": "042"}, {**HAND_DE, "language": "DE-at"})

        self.assertCountEqual(self.listed(), [ALICE_AGE, {**HAND_DE, "language": "de-at"}])

    def test_same_text_with_other_datatype_or_language_is_another_triple(self):
        self.add(ALICE_AGE, HAND_DE)

        response = self.add(
            {**ALICE_AGE, "datatype": XSD + "string"}, {**HAND_DE, "language": "en"}
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(self.listed()), 4)


class RoundTripTests(TriplesApiTestCase):
    """A triple from GET can be sent back unchanged to change or delete it."""

    def test_patch_and_delete_what_get_returns(self):
        for triple in (ALICE_NAME, {**ALICE_AGE, "object": "042"}, HAND_DE):
            with self.subTest(triple=triple):
                self.add(triple)
                (listed,) = self.listed()

                new = {**listed, "object": "43" if "datatype" in listed else "Neu"}
                response = self.client.patch(
                    self.url, {"author": "alice", "old": listed, "new": new}, format="json"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["removed"], [listed])
                self.assertEqual(self.listed(), [new])

                response = self.client.delete(
                    self.url, {"author": "alice", "triples": [new]}, format="json"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["removed"], [new])
                self.assertEqual(self.listed(), [])


class LiteralErrorTests(TriplesApiTestCase):
    def assertRejected(self, triple):
        response = self.add(triple)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.listed(), [])
        return response.json()

    def test_datatype_and_language_together(self):
        self.assertRejected({**ALICE_AGE, "language": "de"})

    def test_datatype_or_language_on_an_iri(self):
        self.assertRejected({**ALICE_KNOWS_BOB, "datatype": XSD + "string"})
        self.assertRejected({**ALICE_KNOWS_BOB, "language": "de"})

    def test_invalid_language(self):
        self.assertRejected({**HAND_DE, "language": "not valid!"})

    def test_empty_language_or_datatype(self):
        self.assertRejected({**HAND_DE, "language": ""})
        self.assertRejected({**ALICE_AGE, "datatype": ""})

    def test_datatype_that_is_not_an_iri(self):
        self.assertRejected({**ALICE_AGE, "datatype": "integer"})

    def test_lang_string_without_language(self):
        self.assertRejected(
            {
                **HAND_DE,
                "language": None,
                "datatype": "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString",
            }
        )

    def test_unknown_field_in_a_triple(self):
        body = self.assertRejected({**ALICE_NAME, "langauge": "de"})

        self.assertEqual(body, {"triples": {"0": {"langauge": ["Unknown field."]}}})

    def test_unknown_field_in_the_body(self):
        response = self.client.post(
            self.url, {"author": "alice", "triples": [ALICE_NAME], "sorce": "x"}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"sorce": ["Unknown field."]})

    def test_unknown_field_in_patch(self):
        self.add(ALICE_NAME)

        response = self.client.patch(
            self.url,
            {"author": "alice", "old": ALICE_NAME, "new": ALICE_NAME, "neww": ALICE_NAME},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"neww": ["Unknown field."]})
