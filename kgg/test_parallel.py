"""Parallel requests to the /triples endpoints (#23).

``SimpleTestCase`` forbids database queries: the graph and its history are both in
the pyoxigraph store (#26).
"""

import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from rest_framework.test import APIClient, APISimpleTestCase

from kgg.store import OxigraphGraphStore, get_store
from kgg.views import get_graph

# How long a paused request waits for the other one. With the lock the other request
# cannot get in between, so the pause always ends after this time.
PAUSE = 0.5


def triple(name):
    return {
        "subject": "http://example.org/alice",
        "predicate": "http://xmlns.com/foaf/0.1/name",
        "object": name,
        "object_type": "literal",
    }


def send(method, **body):
    """Send one request with its own client; an exception in the view becomes a 500."""
    client = APIClient(raise_request_exception=False)
    return getattr(client, method)("/triples", {"author": "alice", **body}, format="json")


class ParallelRequestsTests(APISimpleTestCase):
    def setUp(self):
        # Every test gets its own empty store on disk.
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        override = self.settings(KGG_STORE_PATH=directory.name)
        override.enable()
        self.addCleanup(override.disable)
        self.restart()
        self.addCleanup(self.restart)

    def restart(self):
        """Forget the cached store and graph, as after a server restart."""
        get_graph.cache_clear()
        get_store.cache_clear()

    def test_first_requests_after_the_start_all_succeed(self):
        send("post", triples=[triple("before the restart")])
        self.restart()
        names = [f"name {i}" for i in range(8)]
        together = threading.Barrier(len(names))

        def add(name):
            together.wait()
            return send("post", triples=[triple(name)])

        with ThreadPoolExecutor(len(names)) as pool:
            responses = list(pool.map(add, names))

        self.assertEqual([r.status_code for r in responses], [201] * len(names))
        self.assertCountEqual(
            self.client.get("/triples").json(),
            [triple(name) for name in ["before the restart", *names]],
        )
        self.assertEqual(len(get_store().load_history()), 1 + len(names))

    def test_first_reads_after_the_start_all_succeed(self):
        # Reads do not take a write lock, so only the lock in get_graph() helps here.
        send("post", triples=[triple("before the restart")])
        self.restart()
        threads = 8
        together = threading.Barrier(threads)

        def read(_):
            together.wait()
            return APIClient(raise_request_exception=False).get("/triples")

        with ThreadPoolExecutor(threads) as pool:
            responses = list(pool.map(read, range(threads)))

        self.assertEqual([r.status_code for r in responses], [200] * threads)
        for response in responses:
            self.assertEqual(response.json(), [triple("before the restart")])

    def test_only_one_of_two_updates_of_the_same_triple_succeeds(self):
        send("post", triples=[triple("old")])
        both_checked = threading.Barrier(2)
        contains = OxigraphGraphStore.__contains__

        def pausing_contains(store, item):
            found = contains(store, item)
            try:
                both_checked.wait(PAUSE)
            except threading.BrokenBarrierError:
                pass
            return found

        def update(name):
            return send("patch", old=triple("old"), new=triple(name))

        with (
            mock.patch.object(OxigraphGraphStore, "__contains__", pausing_contains),
            ThreadPoolExecutor(2) as pool,
        ):
            responses = list(pool.map(update, ["new 1", "new 2"]))

        self.assertCountEqual([r.status_code for r in responses], [200, 404])
        self.assertEqual(len(self.client.get("/triples").json()), 1)
        self.assertEqual(len(get_store().load_history()), 2)

    def test_many_parallel_writes_are_stored_in_the_order_of_the_history(self):
        def write(i):
            send("post", triples=[triple(f"name {i}")])
            send("patch", old=triple(f"name {i}"), new=triple(f"new name {i}"))
            return send("delete", triples=[triple(f"new name {i}")]).status_code

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(set(pool.map(write, range(24))), {200})

        self.assert_stored_order_is_the_applied_order(3 * 24)

    def test_add_is_in_the_history_before_the_next_write_is_stored(self):
        self.assert_in_history_before_the_next_write("post", triples=[triple("new")])

    def test_update_is_in_the_history_before_the_next_write_is_stored(self):
        send("post", triples=[triple("old")])
        self.assert_in_history_before_the_next_write(
            "patch", old=triple("old"), new=triple("new")
        )

    def test_delete_is_in_the_history_before_the_next_write_is_stored(self):
        send("post", triples=[triple("old")])
        self.assert_in_history_before_the_next_write("delete", triples=[triple("old")])

    def assert_in_history_before_the_next_write(self, method, **body):
        """Pause a write that is stored but not yet in memory, and send another one meanwhile."""
        before = len(get_graph().history)
        first_stored = threading.Event()
        other_done = threading.Event()
        apply = OxigraphGraphStore.apply

        def pausing_apply(store, changeset):
            effective = apply(store, changeset)
            if not first_stored.is_set():
                first_stored.set()
                other_done.wait(PAUSE)
            return effective

        with (
            mock.patch.object(OxigraphGraphStore, "apply", pausing_apply),
            ThreadPoolExecutor(1) as pool,
        ):
            first = pool.submit(send, method, **body)
            self.assertTrue(first_stored.wait(5))
            other = send("post", triples=[triple("other")])
            other_done.set()

        self.assertLess(first.result().status_code, 300)
        self.assertEqual(other.status_code, 201)
        self.assert_stored_order_is_the_applied_order(before + 2)

    def assert_stored_order_is_the_applied_order(self, count):
        applied = list(get_graph().history)
        self.assertEqual(len(applied), count)
        self.assertEqual(get_store().load_history(), applied)
        self.restart()
        self.assertEqual(list(get_graph().history), applied)
