"""Import RDF files: ``python manage.py import_rdf <file> [<file> …] --author <name>``."""

import hashlib
from pathlib import Path

import pyoxigraph as ox
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from kgg_core import Changeset, Triple
from rdflib import URIRef

from kgg.models import save_changeset
from kgg.store import _from_ox
from kgg.views import get_graph

FORMATS = {".nt": ox.RdfFormat.N_TRIPLES, ".ttl": ox.RdfFormat.TURTLE}


class Command(BaseCommand):
    help = "Import N-Triples (.nt) and Turtle (.ttl) files as one changeset. Stop the server first."

    def add_arguments(self, parser):
        parser.add_argument("files", nargs="+", type=Path, metavar="file")
        parser.add_argument("--author", required=True, help="who makes the change")

    def handle(self, *args, files, author, **options):
        if not author.strip():
            raise CommandError("--author must not be empty")
        # Read all files before the first write, so an invalid one imports nothing.
        triples = {triple for path in files for triple in read_triples(path)}
        source = ", ".join(path.name for path in files)
        changeset = write(triples, author=author, source=source)
        self.stdout.write(f"{len(changeset.added)} of {len(triples)} triples were new: {source}")


def read_triples(path: Path) -> list[Triple]:
    """Read one file, with every blank node replaced by an IRI.

    The IRI is built from the hash of the file and the position of the node in it, so
    importing the same file again gives the same IRIs, and equal names in two files do not
    get mixed up. Names from the file are not used: ``[ ]`` in Turtle has none.
    """
    rdf_format = FORMATS.get(path.suffix.lower())
    if rdf_format is None:
        raise CommandError(f"{path}: unknown file type, expected {' or '.join(FORMATS)}")
    try:
        data = path.read_bytes()
    except OSError as error:
        raise CommandError(f"cannot read the file: {error}") from error
    prefix = f"urn:kgg:bnode:{hashlib.sha256(data).hexdigest()}"
    numbers: dict[ox.BlankNode, int] = {}

    def convert(term):
        if isinstance(term, ox.BlankNode):
            return URIRef(f"{prefix}:{numbers.setdefault(term, len(numbers) + 1)}")
        # RDF 1.2 terms that Triple has no form for
        if isinstance(term, ox.Triple) or getattr(term, "direction", None):
            raise CommandError(f"{path}: not supported: {term}")
        return _from_ox(term)

    try:
        return [Triple(*map(convert, quad.triple)) for quad in ox.parse(data, format=rdf_format)]
    except SyntaxError as error:  # the message names the line
        raise CommandError(f"{path}: {error.msg}") from error


def write(triples: set[Triple], *, author: str, source: str) -> Changeset:
    """Add *triples* to the graph as one changeset and save it in the history.

    This is the only place of the import that touches the graph and the history.
    """
    try:
        graph = get_graph()
    except OSError as error:
        raise CommandError(
            "cannot open the graph store. Stop the server first if it is running. "
            f"({str(error).strip()})"
        ) from error
    except DatabaseError as error:
        raise CommandError(
            f"cannot read the history. Run 'python manage.py migrate' first. ({error})"
        ) from error
    changeset = graph.add(triples, author=author, source=source)
    # An empty changeset is saved too, as in the API, so its id stays used.
    # shortcut: not atomic with the write to the store, as in _write() in kgg.views. #26
    # stores both in one transaction.
    save_changeset(changeset)
    return changeset
