"""Tests run on a real Fuseki, in the dataset ``kgg-test`` next to the real one."""

from django.conf import settings
from django.test.runner import DiscoverRunner

from kgg.store import FusekiGraphStore, get_store
from kgg.views import get_graph


class TestRunner(DiscoverRunner):
    """Let every test use the test dataset, because the tests delete everything in it."""

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        settings.KGG_FUSEKI_URL += "-test"


def restart():
    """Forget the cached store and graph, as after a server restart."""
    get_graph.cache_clear()
    get_store.cache_clear()


def empty_store() -> FusekiGraphStore:
    """Delete everything in the test dataset and return a new store on it."""
    assert settings.KGG_FUSEKI_URL.endswith("-test"), "this would delete the real data"
    restart()
    store = FusekiGraphStore(settings.KGG_FUSEKI_URL)
    store._update("DROP ALL")
    return FusekiGraphStore(settings.KGG_FUSEKI_URL)
