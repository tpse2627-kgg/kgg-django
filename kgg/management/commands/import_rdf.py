"""Import RDF files: ``python manage.py import_rdf <file> [<file> …] --author <name>``."""

import hashlib
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from kgg_core import Changeset, Triple
from kgg_core.ntriples import NTriple, parse_ntriples
from rdflib import XSD, BNode, Graph, Literal, URIRef
from rdflib.plugins.parsers.notation3 import RDFSink, SinkParser, sfloat

from kgg.store import FusekiError
from kgg.views import get_graph


class _FileOrderGraph(Graph):
    """Keeps the triples in the order of the file, in ``rows``."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[NTriple] = []

    def add(self, triple: NTriple) -> Graph:
        self.rows.append(triple)
        return self


class _Sink(RDFSink):
    """Keeps the literals as they are in the file.

    rdflib would change some, e.g. "2026-12-18Z"^^xsd:date loses its timezone.
    """

    def newLiteral(self, s, dt=None, lang=None):
        return Literal(s, datatype=dt, lang=lang, normalize=False)

    def normalise(self, f, n):
        if isinstance(n, sfloat):  # 1e0 without quotes; rdflib would write 1e400 as "inf"
            return Literal(n, datatype=XSD.double, normalize=False)
        return super().normalise(f, n)


def parse_turtle(data: bytes) -> list[NTriple]:
    graph = _FileOrderGraph()
    # The base is for relative IRIs in a file without @base. It is not valid because of the
    # "_", so Triple rejects them.
    parser = SinkParser(_Sink(graph), baseURI="relative_iri:/", turtle=True)
    try:
        parser.loadBuf(data)
    except SyntaxError as error:
        raise SyntaxError(" ".join(str(error).split())) from error
    # rdflib also raises these for a file that ends too early.
    except (AssertionError, AttributeError, IndexError, ValueError) as error:
        raise SyntaxError(f"not valid Turtle: {error}") from error
    return graph.rows


FORMATS = {".nt": parse_ntriples, ".ttl": parse_turtle}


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
        try:
            changeset = write(triples, author=author, source=source)
        except FusekiError as error:
            raise CommandError(
                f"{error} Is Fuseki running? You can run the import again, triples that are "
                "already in the graph are not added twice."
            ) from error
        self.stdout.write(f"{len(changeset.added)} of {len(triples)} triples were new: {source}")


def read_triples(path: Path) -> list[Triple]:
    """Read one file, with every blank node replaced by an IRI.

    The IRI is built from the hash of the file and the position of the node in it, so
    importing the same file again gives the same IRIs, and equal names in two files do not
    get mixed up. Names from the file are not used: ``[ ]`` in Turtle has none.
    """
    parse = FORMATS.get(path.suffix.lower())
    if parse is None:
        raise CommandError(f"{path}: unknown file type, expected {' or '.join(FORMATS)}")
    try:
        data = path.read_bytes()
    except OSError as error:
        raise CommandError(f"cannot read the file: {error}") from error
    prefix = f"urn:kgg:bnode:{hashlib.sha256(data).hexdigest()}"
    numbers: dict[BNode, int] = {}

    def convert(term):
        if isinstance(term, BNode):
            return URIRef(f"{prefix}:{numbers.setdefault(term, len(numbers) + 1)}")
        return term

    try:
        # Not the predicate: a blank node there is not valid, and Triple rejects it.
        return [Triple(convert(s), p, convert(o)) for s, p, o in parse(data)]
    except (SyntaxError, TypeError, ValueError) as error:  # a syntax error names the line
        raise CommandError(f"{path}: {error}") from error


def write(triples: set[Triple], *, author: str, source: str) -> Changeset:
    """Add *triples* to the graph as one changeset; the store writes its history too."""
    try:
        graph = get_graph()
    except (RuntimeError, ValueError) as error:  # no history or a damaged one
        raise CommandError(f"cannot read the history. ({error})") from error
    return graph.add(triples, author=author, source=source)
