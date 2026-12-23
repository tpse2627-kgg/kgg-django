"""API tests for /revert and /rollback (kgg-core #64)."""

import uuid

from django.test import SimpleTestCase

from kgg.test_api import ALICE_KNOWS_BOB, ALICE_NAME, ALICE_NEW_NAME
from kgg.test_history import BOB_NAME, HistoryApiTestCase


class RevertTests(HistoryApiTestCase):
    def revert(self, changeset_id):
        return self.client.post(
            "/revert", {"author": "bob", "changeset": changeset_id}, format="json"
        )

    def test_revert_of_an_add_removes_the_triples(self):
        first, _, _ = self.write()
        self.client.patch(
            self.url,
            {"author": "bob", "old": ALICE_NEW_NAME, "new": ALICE_NAME},
            format="json",
        )

        response = self.revert(first["id"])

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["author"], "bob")
        self.assertCountEqual(response.json()["removed"], [ALICE_NAME, ALICE_KNOWS_BOB])
        self.assertCountEqual(self.listed(), [BOB_NAME])

    def test_revert_of_an_update_brings_the_old_triple_back(self):
        _, _, third = self.write()

        response = self.revert(third["id"])

        self.assertEqual(response.status_code, 201)
        self.assertCountEqual(self.listed(), [ALICE_NAME, ALICE_KNOWS_BOB, BOB_NAME])

    def test_revert_is_kept_in_the_history(self):
        changesets = self.write()

        reverted = self.revert(changesets[2]["id"]).json()

        self.assertEqual(self.client.get("/history").json(), [*changesets, reverted])

    def test_revert_after_a_later_change_returns_409_and_changes_nothing(self):
        # The first changeset added Alice's name, the third changed it since.
        first, _, _ = self.write()
        before = self.listed()

        response = self.revert(first["id"])

        self.assertEqual(response.status_code, 409)
        self.assertIn("later changes touched", response.json()["detail"])
        self.assertEqual(response.json()["triples"], [ALICE_NAME])
        self.assertCountEqual(self.listed(), before)

    def test_unknown_changeset_returns_404(self):
        self.write()

        self.assertEqual(self.revert(str(uuid.uuid4())).status_code, 404)

    def test_invalid_body_returns_400(self):
        cases = {
            "no author": {"changeset": str(uuid.uuid4())},
            "no changeset": {"author": "bob"},
            "changeset not an id": {"author": "bob", "changeset": "first"},
        }
        for name, body in cases.items():
            with self.subTest(name):
                response = self.client.post("/revert", body, format="json")

                self.assertEqual(response.status_code, 400)


class RollbackTests(HistoryApiTestCase):
    def rollback(self, to):
        return self.client.post("/rollback", {"author": "bob", "to": to}, format="json")

    def test_rollback_to_a_changeset_brings_back_its_state(self):
        first, _, _ = self.write()

        response = self.rollback(first["id"])

        self.assertEqual(response.status_code, 201)
        self.assertCountEqual(self.listed(), [ALICE_NAME, ALICE_KNOWS_BOB])

    def test_rollback_gives_the_same_triples_as_at(self):
        _, second, _ = self.write()
        expected = self.client.get(self.url, {"at": second["timestamp"]}).json()

        response = self.rollback(second["timestamp"])

        self.assertEqual(response.status_code, 201)
        self.assertCountEqual(self.listed(), expected)

    def test_rollback_to_the_current_state_returns_200(self):
        _, _, third = self.write()

        response = self.rollback(third["id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.client.get("/history").json()), 3)

    def test_unknown_changeset_returns_404(self):
        self.write()

        self.assertEqual(self.rollback(str(uuid.uuid4())).status_code, 404)

    def test_invalid_body_returns_400(self):
        cases = {
            "no author": {"to": "2026-12-06T20:00:00Z"},
            "no to": {"author": "bob"},
            "to not a point": {"author": "bob", "to": "yesterday"},
            "time without timezone": {"author": "bob", "to": "2026-12-06T20:00:00"},
        }
        for name, body in cases.items():
            with self.subTest(name):
                response = self.client.post("/rollback", body, format="json")

                self.assertEqual(response.status_code, 400)


class UndoDocsTests(SimpleTestCase):
    def test_schema_lists_revert_and_rollback(self):
        paths = self.client.get("/schema", {"format": "json"}).json()["paths"]

        self.assertIn("409", paths["/revert"]["post"]["responses"])
        self.assertIn("404", paths["/rollback"]["post"]["responses"])
