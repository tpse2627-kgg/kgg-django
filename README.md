# kgg-django

Django app of the Knowledge Graph Generator (TPSE 2026/27, TU Darmstadt): a thin wrapper around [kgg-core](https://github.com/tpse2627-kgg/kgg-core).

How we work (shared by all repos): [process](https://github.com/tpse2627-kgg/kgg-core/blob/develop/docs/process/process.md)

## Setup and run

Requires Python 3.12+, Git, and either Docker or Java 21 for the database.

```
git clone https://github.com/tpse2627-kgg/kgg-django.git
cd kgg-django
python3 -m venv .venv          # Windows: python -m venv .venv
```

Activate the virtual environment (in every new terminal):

- Windows (PowerShell): `.venv\Scripts\Activate.ps1`
- Linux/macOS: `source .venv/bin/activate`

Start [Apache Jena Fuseki](https://jena.apache.org/documentation/fuseki2/) 6.2.0, the server that stores the graph. With Docker:

```
docker compose up -d --build --wait fuseki
```

Or without Docker, in a terminal of its own that stays open. Download the server once (57 MB, on Windows PowerShell with `curl.exe`), then start it in the folder `kgg-django`:

```
curl -o fuseki/fuseki-server.jar https://repo1.maven.org/maven2/org/apache/jena/jena-fuseki-server/6.2.0/jena-fuseki-server-6.2.0.jar
java -cp fuseki/fuseki-server.jar org.apache.jena.fuseki.main.cmds.FusekiServerPlainCmd --config fuseki/config.ttl --localhost --no-cors --ping --compact
```

The SHA-256 checksum of the file is in `fuseki/Dockerfile`. Compare it with `shasum -a 256 fuseki/fuseki-server.jar` (Windows: `Get-FileHash fuseki\fuseki-server.jar`).

Install the dependencies (Django and kgg-core), create the database and start the app:

```
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

In a second terminal, check that the server is running:

```
curl localhost:8000/health     # Windows PowerShell: curl.exe localhost:8000/health
```

This should return `{"status": "ok"}`. It only says that the app runs. If `/triples` returns 503, the app cannot reach Fuseki, and the message says why.

Run the tests with the command below. They need Fuseki too, but use the dataset `kgg-test`, which is only in memory, so your data is safe:

```
python manage.py test
```

`--parallel` does not work, because all tests use this one dataset.

Check the code with ruff (should report `All checks passed!`):

```
pip install "ruff>=0.17,<0.18"
ruff check .
```

Both checks also run automatically on every pull request (GitHub Actions, `.github/workflows/ci.yml`).

Format your code with `ruff format .` before committing. The shared rules are in `pyproject.toml`, so everyone gets the same result.

### How the graph is stored

The app uses the Fuseki dataset at `http://127.0.0.1:3030/kgg`. Set the environment variable `KGG_FUSEKI_URL` if it is elsewhere. In code, get the store with `kgg.store.get_store()`. Fuseki keeps its data in the Docker volume `fuseki-data`, or without Docker in the folder `data/fuseki`.

The dataset holds two graphs: the current graph, and the history of all changes as an LDES stream that only grows (named graph `urn:kgg:history`). Both are written in one SPARQL update, so they always match. The format is described in [decision 0004](https://github.com/tpse2627-kgg/kgg-core/blob/develop/docs/decisions/0004-ldes-event-stream.md). The history is not in the Django admin.

- **Run exactly one app process.** The app keeps the history in memory, and Fuseki does not lock out a second process. If another process has changed the graph, the app shows an old history until its next write. That write returns 503 and saves nothing, then the app loads the history again. So stop the server before you run `import_rdf` or `shell`, and use one worker with several threads on a server.
- **Change the graph only with this app.** A change made directly in Fuseki is not in the history. Fuseki has no login, so keep its port closed to other machines. A web page that is open in your browser cannot read the graph (`--no-cors`), but it can still send a form that changes or deletes it. So do not use Fuseki with real data without more protection.
- **Every write takes about 0.3 MB on disk**, because Fuseki does not reuse the space at once. It is more if the graph is larger, e.g. 0.7 MB with 100,000 triples. An empty database already has about 200 MB. To free the space, run this while the app is stopped (Windows: `curl.exe`):

  ```
  curl -X POST 'http://127.0.0.1:3030/$/compact/kgg?deleteOld=true'
  ```

### Update from an older version

The graph used to be in pyoxigraph (`data/store/`), and before that the history was in `db.sqlite3`. Old data is not converted, so you start with an empty graph:

1. Stop the server.
2. To keep the old data, copy the folder `data` and `db.sqlite3`. `migrate` deletes the history in `db.sqlite3` for good.
3. Start Fuseki, see above.
4. Install kgg-core again. pip does not notice the change, because the version number is the same:

   ```
   pip install --force-reinstall --no-deps "kgg-core @ git+https://github.com/tpse2627-kgg/kgg-core.git@develop#subdirectory=core"
   ```

5. Run `python manage.py migrate`.
6. Delete the folder `data/store/`, it is no longer used. The same is true for the variable `KGG_STORE_PATH`. `pip uninstall pyoxigraph` removes the old library.

With Docker, copy the old data first if you want to keep it: `docker compose cp django:/app/data data-old`. Then run `docker compose down`, `docker compose build --no-cache` and `docker compose up`. The folder `store` in the volume `django-data` is no longer used. To delete it, run `docker compose run --rm --no-deps django rm -r data/store`.

On a server, set the environment variables `DJANGO_SECRET_KEY` (a secret random value) and `DJANGO_DEBUG=false`. Without them, development defaults are used.

## Triples API

Interactive API docs (Swagger UI): http://localhost:8000/docs, the OpenAPI schema is at
`/schema`.

Every write is stored as a changeset. The response is the changeset with the
triples that really changed.

A triple in JSON (`object_type` is `iri` or `literal`):

```json
{"subject": "http://example.org/alice", "predicate": "http://xmlns.com/foaf/0.1/name",
 "object": "Alice", "object_type": "literal"}
```

Literals are plain text for now, without datatype or language tag.

List all triples:

```
curl localhost:8000/triples
```

Add triples (201, or 200 if all triples already exist):

```
curl -X POST localhost:8000/triples -H "Content-Type: application/json" -d '{
  "author": "alice",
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
N-Triples, 100 changesets per page. `/ldes` redirects to `/ldes?page=1`, a full page
links to the next one. A page past the last one returns 404:

```
curl -L localhost:8000/ldes
```

## Import RDF files

Imports N-Triples (`.nt`) and Turtle (`.ttl`) files as one changeset, with the file names as its source. Fuseki must run, but stop the app first, because only one process may use the graph:

```
python manage.py import_rdf <file> [<file> ...] --author alice
```

PowerShell does not expand `*.nt`. To import a whole folder there, use `(Get-ChildItem dblp\*.nt).FullName` as the files.

- If one file is invalid, nothing is imported. The message names the file, and the line if it is a syntax error. In Turtle, rdflib accepts a few mistakes, e.g. `:x.`, and reads a relative IRI like `<?q=1>` against the folder of `@base`, not its file. N-Triples files do not have this problem.
- Importing the same file again adds nothing.
- One import should have at most about 100,000 triples, which take about 20 seconds and 0.5 GB of memory. Split larger data into several calls.
- Blank nodes (nodes without an IRI) become `urn:kgg:bnode:<hash of the file>:<number>`. If the file changes, its blank nodes get new IRIs, so importing the new version adds them again next to the old ones.
- Numbers, booleans and dates are written as Fuseki stores them, e.g. `1.50` becomes `1.5`. A few values and IRIs that Fuseki would change into others are rejected, e.g. an `xsd:integer` of more than 64 bits, see [decision 0001](https://github.com/tpse2627-kgg/kgg-core/blob/develop/docs/decisions/0001-triple-and-changeset-model.md).
- Datatypes and language tags are kept in the graph, but the Triples API does not show them yet. So it cannot change or delete these literals (e.g. years and numbers) either.

For example data, download records from [dblp](https://dblp.org/db/journals/ncn/index.html) (license CC0), e.g. `https://api.dblp.org/v1/rec/journals/ncn/DivyaA26.nt`.

### Import with Docker

Your files are not in the container. So stop the app, then start a container just for the import, with the folder of the files mounted (here `dblp` in the current folder):

```
docker compose stop django
docker compose build
docker compose run --rm -v "${PWD}/dblp:/import:ro" django sh -c "python manage.py import_rdf /import/*.nt --author alice"
docker compose up
```

Do not use `docker compose down -v` here, it deletes the data.

### Start with empty data

Fuseki holds the graph and its history. Stop the app and Fuseki, then delete the data of Fuseki:

- Without Docker, delete the folder `data/fuseki`.
- With Docker, run `docker compose down`, then `docker volume rm kgg-django_fuseki-data`. The first part of the name is the name of your folder, see `docker volume ls`.

`db.sqlite3` can stay, it only holds the admin users. `docker compose down -v` deletes both.

## Run with Docker

Requires Docker with Compose. One command builds and starts everything:

```
docker compose up --build
```

The API then runs on `localhost:8000` (`curl localhost:8000/health` returns `{"status": "ok"}`).

This starts two containers, the app and Fuseki. Fuseki can also be reached at `localhost:3030`, but only from this machine. The SQLite database lives in the volume `django-data` and the graph in `fuseki-data`. They survive `docker compose down`; `docker compose down -v` deletes them.

After a change in kgg-core, run `docker compose build --no-cache` first; otherwise Docker reuses the old version.

The integration test writes over the API, replaces the containers and checks that the triples and their history are still there. It runs on every pull request. To run it yourself, stop everything on the ports 8000 and 3030 first (it uses its own volumes, your data is safe):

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
