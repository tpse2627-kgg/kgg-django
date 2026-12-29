# kgg-django

Django app of the Knowledge Graph Generator (TPSE 2026/27, TU Darmstadt): a thin wrapper around [kgg-core](https://github.com/tpse2627-kgg/kgg-core).

How we work (shared by all repos): [process](https://github.com/tpse2627-kgg/kgg-core/blob/develop/docs/process/process.md)

## Setup and run

Requires Python 3.12+ and Git.

```
git clone https://github.com/tpse2627-kgg/kgg-django.git
cd kgg-django
python3 -m venv .venv          # Windows: python -m venv .venv
```

Activate the virtual environment (in every new terminal):

- Windows (PowerShell): `.venv\Scripts\Activate.ps1`
- Linux/macOS: `source .venv/bin/activate`

Install the dependencies (Django, pyoxigraph and kgg-core), create the database and start the server:

```
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

In a second terminal, check that the server is running:

```
curl localhost:8000/health     # Windows PowerShell: curl.exe localhost:8000/health
```

This should return `{"status": "ok"}`.

Run the tests with:

```
python manage.py test
```

Check the code with ruff (should report `All checks passed!`):

```
pip install "ruff>=0.17,<0.18"
ruff check .
```

Both checks also run automatically on every pull request (GitHub Actions, `.github/workflows/ci.yml`).

Format your code with `ruff format .` before committing. The shared rules are in `pyproject.toml`, so everyone gets the same result.

The knowledge graph is kept on disk with [pyoxigraph](https://pyoxigraph.readthedocs.io/), in `data/store/` by default. Set `KGG_STORE_PATH` to put it elsewhere. In code, get the store with `kgg.store.get_store()`.

The store holds two graphs: the current graph, and the history of all changes as an LDES stream that only grows (named graph `urn:kgg:history`). Both are written in one transaction, so they always match. The format is described in [decision 0004](https://github.com/tpse2627-kgg/kgg-core/blob/develop/docs/decisions/0004-ldes-event-stream.md). The history is not in the Django admin. Only one process can open the store, so stop the server before another command uses it.

### Update from an older version

The history used to be in `db.sqlite3`. Old data is not converted, so you start with an empty graph:

1. Stop the server.
2. **To keep the old history, copy `db.sqlite3` first.** `migrate` deletes the history in it for good.
3. Install kgg-core again. pip does not notice the change, because the version number is the same:

   ```
   pip install --force-reinstall "kgg-core @ git+https://github.com/tpse2627-kgg/kgg-core.git@develop#subdirectory=core"
   ```

4. Delete the folder of the graph store (`data/store/`, or the one in `KGG_STORE_PATH`). Until then `/triples` returns 500 and the log says which folder to delete. `db.sqlite3` can stay, it only holds the admin users.
5. Run `python manage.py migrate`.

With Docker, run `docker compose down -v`, `docker compose build --no-cache` and `docker compose up`. This also deletes the admin users. To keep the old history, run `docker compose cp django:/app/data/db.sqlite3 .` before that.

On a server, set the environment variables `DJANGO_SECRET_KEY` (a secret random value) and `DJANGO_DEBUG=false`. Without them, development defaults are used.

## Triples API

Interactive API docs (Swagger UI): http://localhost:8000/docs, the OpenAPI schema is at
`/schema`.

Every write is stored as a changeset. The response is the changeset with the
triples that really changed.

A write can name its `source`, where the change comes from, e.g. a file or a paper.
It is optional: leave it out or send `null` for no source. An empty text returns 400.
The source is kept in the history, but not published in the LDES stream. A write that
changes nothing is not listed in the history, so its source is not either.

A triple in JSON (`object_type` is `iri` or `literal`):

```json
{"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/name",
 "object": "Alice", "object_type": "literal"}
```

A literal can have a `datatype` or a `language`, not both:

```json
{"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/age",
 "object": "42", "object_type": "literal", "datatype": "http://www.w3.org/2001/XMLSchema#integer"}
{"subject": "http://example.org/hand", "predicate": "http://www.w3.org/2000/01/rdf-schema#label",
 "object": "Hand", "object_type": "literal", "language": "de"}
```

- Both are optional. Responses have them only when the literal has one.
- Values are stored in canonical form, e.g. `"042"` becomes `"42"` and `DE-at` becomes `de-at`. A triple from GET can be sent back unchanged to PATCH or DELETE it.
- `xsd:string` is the same as no datatype.
- Unknown fields return 400, so a typo like `langauge` is not ignored.

List all triples:

```
curl localhost:8000/triples
```

Add triples (201, or 200 if all triples already exist):

```
curl -X POST localhost:8000/triples -H "Content-Type: application/json" -d '{
  "author": "alice",
  "source": "paper-42.pdf",
  "triples": [
    {"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/name",
     "object": "Alice", "object_type": "literal"},
    {"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/knows",
     "object": "http://example.org/bob", "object_type": "iri"}
  ]
}'
```

Update one triple (200, 404 if the old triple does not exist):

```
curl -X PATCH localhost:8000/triples -H "Content-Type: application/json" -d '{
  "author": "alice",
  "source": "paper-43.pdf",
  "old": {"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/name",
          "object": "Alice", "object_type": "literal"},
  "new": {"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/name",
          "object": "Alice Smith", "object_type": "literal"}
}'
```

Delete triples (200):

```
curl -X DELETE localhost:8000/triples -H "Content-Type: application/json" -d '{
  "author": "alice",
  "source": "paper-42 retracted",
  "triples": [
    {"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/knows",
     "object": "http://example.org/bob", "object_type": "iri"}
  ]
}'
```

Invalid input returns 400 with a message. On Windows PowerShell use `curl.exe`
and put the JSON in a file: `--data-binary "@body.json"`.

## History API

Read-only views of the history. Timestamps are ISO 8601 with a timezone, e.g.
`2026-12-06T20:00:00Z`. Write `+01:00` as `%2B01:00` in a URL, a plain `+`
becomes a space. Invalid parameters return 400 with a message.

All changesets, oldest first, in the same form as the responses above:

```
curl localhost:8000/history
```

Only the changesets that added or removed a triple of a subject, or one triple
(in JSON as above, URL-encoded). Give one of the two:

```
curl -G localhost:8000/history --data-urlencode "subject=http://example.org/alice"
curl -G localhost:8000/history --data-urlencode 'triple={"subject": "http://example.org/alice",
  "predicate": "http://xmlns.com/foaf/0.1/name", "object": "Alice", "object_type": "literal"}'
```

What changed after `from`, up to and including `to`, as `{"added": [...], "removed": [...]}`.
Each is a changeset id (the graph right after it) or a timestamp. Without `from`
it starts at the empty graph, without `to` it ends at the current graph. An
unknown changeset id returns 404:

```
curl "localhost:8000/diff?from=3f2b8c1e-6d4a-4e2b-9a57-1c0d2e3f4a5b&to=2026-12-06T20:00:00Z"
```

The triples at a point in time, in the same form as `GET /triples`:

```
curl "localhost:8000/triples?at=2026-12-06T20:00:00Z"
```

The history as a [Linked Data Event Stream](https://w3id.org/ldes/specification), in
N-Triples, 100 changesets per page, without the source of a change. `/ldes` redirects to `/ldes?page=1`, a full page
links to the next one. A page past the last one returns 404:

```
curl -L localhost:8000/ldes
```

## Import RDF files

Imports N-Triples (`.nt`) and Turtle (`.ttl`) files as one changeset, with the file names as its source. Stop the server first, because only one process can open the graph store:

```
python manage.py import_rdf <file> [<file> ...] --author alice
```

PowerShell does not expand `*.nt`. To import a whole folder there, use `(Get-ChildItem dblp\*.nt).FullName` as the files.

- If one file is invalid, nothing is imported. The message names the file, and the line if it is a syntax error.
- Importing the same file again adds nothing.
- One import should have at most about 100,000 triples, which take about 20 seconds and 1 GB of memory. Split larger data into several calls.
- Blank nodes (nodes without an IRI) become `urn:kgg:bnode:<hash of the file>:<number>`. If the file changes, its blank nodes get new IRIs, so importing the new version adds them again next to the old ones.
- Datatypes and language tags are kept, and the Triples API shows them.

For example data, download records from [dblp](https://dblp.org/db/journals/ncn/index.html) (license CC0), e.g. `https://api.dblp.org/v1/rec/journals/ncn/DivyaA26.nt`.

### Import with Docker

The graph store is in the volume and your files are not in the container. So stop the app, then start a container just for the import, with the folder of the files mounted (here `dblp` in the current folder):

```
docker compose down
docker compose build
docker compose run --rm -v "${PWD}/dblp:/import:ro" django sh -c "python manage.py import_rdf /import/*.nt --author alice"
docker compose up
```

Do not use `docker compose down -v` here, it deletes the data.

### Start with empty data

Stop the server and delete the folder of the graph store (`data/store/`, or the one in `KGG_STORE_PATH`). It holds the graph and its history. `db.sqlite3` can stay, it only holds the admin users.

With Docker, run `docker compose down -v`. This also deletes the admin users.

## Run with Docker

Requires Docker with Compose. One command builds and starts everything:

```
docker compose up --build
```

The API then runs on `localhost:8000` (`curl localhost:8000/health` returns `{"status": "ok"}`).

The SQLite database and the graph store live in the volume `django-data`. They survive `docker compose down`; `docker compose down -v` deletes them.

After a change in kgg-core, run `docker compose build --no-cache` first; otherwise Docker reuses the old version.

The integration test writes over the API, replaces the container and checks that the triples and their history are still there. It runs on every pull request. To run it yourself, stop everything on port 8000 first (it uses its own volume, your data is safe):

```
python integration/docker_test.py
```

## Branching

We use [git-flow](https://nvie.com/posts/a-successful-git-branching-model/) (to be confirmed by the team):

| Branch | Purpose |
|---|---|
| `main` | Released versions only (what the AG gets), each release tagged (`v0.1.0`, …) |
| `develop` | Integration branch; the default branch, all feature work is merged here |
| `feature/<issue>-<name>` | One per issue, branched from `develop`, merged back via pull request |
| `release/<version>` | Prepares a release from `develop`, merged into `main` and `develop` |
| `hotfix/<version>` | Urgent fix branched from `main`, merged into `main` and `develop` |

## Commit messages

We follow the [Karma commit convention](https://karma-runner.github.io/6.3/dev/git-commit-msg.html) / [semantic commit messages](https://gist.github.com/joshbuchea/6f47e86d2510bce28f8e7f42ae84c716) (to be confirmed by the team):

```
<type>(<scope>): <subject>

<body: what and why, wrapped at 80 characters>

<footer: Closes #12, BREAKING CHANGE: ...>
```

- **type:** `feat` (new feature), `fix` (bug fix), `docs`, `style` (formatting, no code change), `refactor`, `perf`, `test`, `build`, `ci`, `chore` (tooling, no production code)
- **scope:** optional, the part of the code, e.g. `extract`, `api`, `review-ui`
- **subject:** imperative, present tense, lowercase, no period, first line at most 70 characters
- Example: `feat(extract): add ontology-guided label extractor`
