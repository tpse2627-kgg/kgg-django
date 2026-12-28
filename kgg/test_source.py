"""API tests for the source of a change (#38).

A write to /triples can name where the change comes from. The source is
kept with the changeset in the history, but not published in /ldes.
"""

from kgg_core.ldes import TREE
from rdflib import Graph
from rdflib.namespace import DCTERMS

from kgg.test_api import ALICE_KNOWS_BOB, ALICE_NAME, ALICE_NEW_NAME, TriplesApiTestCase

MISSING = object()


class SourceApiTestCase(TriplesApiTestCase):
    def send(self, method, source=MISSING, **body):
        """Send a write with the given source; MISSING leaves the field out."""
        body = {"author": "alice", **body}
        if source is not MISSING:
            body["source"] = source
        return getattr(self.client, method)(self.url, body, format="json")

    def post(self, *triples, source=MISSING):
        return self.send("post", source, triples=list(triples))

    def patch(self, old, new, source=MISSING):
        return self.send("patch", source, old=old, new=new)

    def delete(self, *triples, source=MISSING):
        return self.send("delete", source, triples=list(triples))


class WriteWithSourceTests(SourceApiTestCase):
    def test_post_returns_the_source(self):
        response = self.post(ALICE_NAME, source="dblp.nt")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["source"], "dblp.nt")

    def test_patch_returns_the_source(self):
        self.post(ALICE_NAME)

        response = self.patch(ALICE_NAME, ALICE_NEW_NAME, source="manual")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["source"], "manual")

    def test_delete_returns_the_source(self):
        self.post(ALICE_NAME)

        response = self.delete(ALICE_NAME, source="paper retracted")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["source"], "paper retracted")

    def test_missing_or_null_source_is_no_source(self):
        self.post(ALICE_NAME)
        writes = {
            "post": lambda source: self.post(ALICE_KNOWS_BOB, source=source),
            "patch": lambda source: self.patch(ALICE_NAME, ALICE_NEW_NAME, source=source),
            "delete": lambda source: self.delete(ALICE_KNOWS_BOB, source=source),
        }
        for method, write in writes.items():
            for name, source in (("missing", MISSING), ("null", None)):
                with self.subTest(method=method, source=name):
                    response = write(source)

                    self.assertIn(response.status_code, (200, 201))
                    self.assertIsNone(response.json()["source"])
                if method == "patch":
                    # Undo the rename, so the next write starts from the same graph.
                    self.patch(ALICE_NEW_NAME, ALICE_NAME)

    def test_empty_source_returns_400_and_stores_nothing(self):
        self.post(ALICE_NAME)
        writes = {
            "post": lambda source: self.post(ALICE_KNOWS_BOB, source=source),
            "patch": lambda source: self.patch(ALICE_NAME, ALICE_NEW_NAME, source=source),
            "delete": lambda source: self.delete(ALICE_NAME, source=source),
        }
        for method, write in writes.items():
            for source in ("", "   "):
                with self.subTest(method=method, source=source):
                    response = write(source)

                    self.assertEqual(response.status_code, 400)
                    self.assertIn("source", response.json())
        self.assertEqual(self.listed(), [ALICE_NAME])
        self.assertEqual(self.changesets(), 1)


class SourceInHistoryTests(SourceApiTestCase):
    def write(self):
        """Add with a source, add without one, delete with another source."""
        self.post(ALICE_NAME, source="dblp.nt")
        self.post(ALICE_KNOWS_BOB)
        self.delete(ALICE_NAME, source="paper retracted")

    def test_history_keeps_the_sources_also_after_a_restart(self):
        self.write()
        for when in ("before a restart", "after a restart"):
            with self.subTest(when):
                history = self.client.get("/history").json()

                self.assertEqual(
                    [changeset["source"] for changeset in history],
                    ["dblp.nt", None, "paper retracted"],
                )
            self.restart()

    def test_ldes_does_not_publish_the_source(self):
        self.write()

        response = self.client.get("/ldes", {"page": 1})

        self.assertEqual(response.status_code, 200)
        page = Graph().parse(data=response.content, format="nt")
        self.assertEqual(len(list(page.objects(None, TREE.member))), 3)
        self.assertEqual(list(page.triples((None, DCTERMS.source, None))), [])
        for source in ("dblp.nt", "paper retracted"):
            self.assertNotIn(source.encode(), response.content)
