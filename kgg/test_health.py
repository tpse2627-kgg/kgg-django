"""Tests for problems while loading the graph (#40)."""

from unittest import mock

from kgg_core.testing import ALICE_NAME

from kgg.store import get_store

from .test_api import ALICE_NAME as ALICE_NAME_JSON
from .test_api import TriplesApiTestCase


class HealthTests(TriplesApiTestCase):
    def test_health_returns_ok(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_health_returns_503_when_the_graph_cannot_be_loaded(self):
        # Triples without a history, as an older version left them: loading fails.
        get_store().add([ALICE_NAME])

        with self.assertLogs("kgg.views", "ERROR") as logs:
            response = self.client.get("/health")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
        self.assertIn("could not be loaded", logs.output[0])

    def test_health_is_ok_again_once_the_graph_loads(self):
        # A failed load is not cached, so /health asks again on the next request.
        with mock.patch("kgg.views._load_graph", side_effect=OSError("store is busy")):
            with self.assertLogs("kgg.views", "ERROR"):
                self.assertEqual(self.client.get("/health").status_code, 503)

        self.assertEqual(self.client.get("/health").status_code, 200)


class LoadErrorTests(TriplesApiTestCase):
    """A ValueError while loading is the server's fault: 500, not 400."""

    def setUp(self):
        super().setUp()
        self.client.raise_request_exception = False
        patcher = mock.patch("kgg.views._load_graph", side_effect=ValueError("broken history"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_server_error(self, response):
        self.assertEqual(response.status_code, 500)

    def test_get_triples(self):
        self.assert_server_error(self.client.get("/triples"))

    def test_post_triples(self):
        self.assert_server_error(self.add(ALICE_NAME_JSON))

    def test_history(self):
        self.assert_server_error(self.client.get("/history"))

    def test_diff(self):
        self.assert_server_error(self.client.get("/diff"))

    def test_ldes(self):
        self.assert_server_error(self.client.get("/ldes", {"page": "1"}))
