"""Integration test: the app in Docker keeps its triples and their history on disk (#16).

Needs Docker and the free ports 8000 and 3030. Not named ``test*.py``, so that
``manage.py test`` does not pick it up. Run it with::

    python integration/docker_test.py
"""

import json
import subprocess
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "http://127.0.0.1:8000"

NAME = {
    "subject": "http://example.org/alice",
    "predicate": "http://xmlns.com/foaf/0.1/name",
    "object": "Alice",
    "object_type": "literal",
}
NEW_NAME = {**NAME, "object": "Alice Smith"}
KNOWS_BOB = {
    "subject": "http://example.org/alice",
    "predicate": "http://xmlns.com/foaf/0.1/knows",
    "object": "http://example.org/bob",
    "object_type": "iri",
}
KNOWS_CAROL = {**KNOWS_BOB, "object": "http://example.org/carol"}


def compose(*args):
    # Own project name: `down -v` must not delete the volumes of a developer's setup.
    subprocess.run(["docker", "compose", "-p", "kgg-integration", *args], cwd=ROOT, check=True)


def request(method, path, body=None):
    data = None if body is None else json.dumps({"author": "alice", **body}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    req = urllib.request.Request(URL + path, data, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        error.add_note(error.read().decode())  # the API's reason, else missing in the log
        raise


def start():
    compose("up", "--build", "-d")
    deadline = time.monotonic() + 60
    while True:
        try:
            return request("GET", "/health")
        except OSError:  # not listening yet
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def changes():
    """Return the history; the triples in a changeset have no fixed order, so sort them."""
    history = request("GET", "/history")
    for changeset in history:
        for part in ("added", "removed"):
            changeset[part].sort(key=json.dumps)
    return history


class DockerTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(compose, "down", "-v", "--rmi", "local")
        self.addCleanup(compose, "logs")  # runs before `down`, shows why a test failed
        compose("down", "-v")  # leftovers of an aborted run
        start()

    def test_writes_are_still_there_in_new_containers(self):
        request("POST", "/triples", {"triples": [NAME, KNOWS_BOB, KNOWS_CAROL]})
        request("PATCH", "/triples", {"old": NAME, "new": NEW_NAME})
        request("DELETE", "/triples", {"triples": [KNOWS_BOB]})

        history = changes()
        self.assertEqual(len(history), 3)

        compose("down")
        start()

        self.assertEqual(changes(), history)
        self.assertCountEqual(request("GET", "/triples"), [NEW_NAME, KNOWS_CAROL])

    def test_other_web_pages_cannot_read_the_graph(self):
        # Fuseki allows every web page by default. The browser needs this header to allow it.
        url = "http://127.0.0.1:3030/kgg?query=ASK%7B%7D"
        page = urllib.request.Request(url, headers={"Origin": "https://example.org"})
        with urllib.request.urlopen(page, timeout=10) as response:
            self.assertIsNone(response.headers["Access-Control-Allow-Origin"])


if __name__ == "__main__":
    unittest.main()
