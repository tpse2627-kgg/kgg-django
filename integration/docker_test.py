"""Integration test: the app in Docker keeps its triples and their history on disk (#16).

Needs Docker and a free port 8000. Not named ``test*.py``, so that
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
    # Own project name: `down -v` must not delete the volume of a developer's setup.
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


class DockerTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(compose, "down", "-v", "--rmi", "local")
        self.addCleanup(compose, "logs")  # runs before `down`, shows why a test failed
        compose("down", "-v")  # leftovers of an aborted run
        start()

    def test_writes_are_still_there_in_a_new_container(self):
        request("POST", "/triples", {"triples": [NAME, KNOWS_BOB, KNOWS_CAROL]})
        request("PATCH", "/triples", {"old": NAME, "new": NEW_NAME})
        request("DELETE", "/triples", {"triples": [KNOWS_BOB]})

        compose("down")
        # The API does not list the history yet, so count it in a container: one per write.
        # The server must not run, because only one process can open the store.
        check = "from kgg.views import get_graph; n = len(get_graph().history); assert n == 3, n"
        compose("run", "--rm", "-T", "django", "python", "manage.py", "shell", "-c", check)
        start()

        self.assertCountEqual(request("GET", "/triples"), [NEW_NAME, KNOWS_CAROL])


if __name__ == "__main__":
    unittest.main()
