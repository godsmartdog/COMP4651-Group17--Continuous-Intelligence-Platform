# GitPulse

## Build offline retrieval indexes

The index builder reads the active `catalog_snapshots` row and its
`repositories_gold` rows. It does not depend on the unfinished GH Archive or
Spark ingestion stages. It writes one TF-IDF index and one
`sentence-transformers/all-MiniLM-L6-v2` embedding matrix under
`data_lakehouse/indexes/`, then updates the snapshot's index paths only after
both artifacts validate successfully. Model weights are stored under
`data_lakehouse/models/` and are shared read-only with the API container.

Start PostgreSQL, then run the offline job:

```bash
docker compose up -d postgres
docker compose run --rm --build spark-pipeline \
  python3 -m ml_models.build_retrieval_indexes
```

The first run downloads the embedding model and requires network access. If
host port `5432` is already taken, use the same alternate port for both
commands, for example:

```bash
POSTGRES_PORT=5433 docker compose up -d postgres
POSTGRES_PORT=5433 docker compose run --rm --build spark-pipeline \
  python3 -m ml_models.build_retrieval_indexes
```

Run the focused index validation tests with:

```bash
docker compose run --rm spark-pipeline \
  python3 -m unittest discover -s tests
```

The API uses the saved dense embeddings for semantic query scores and keeps
its existing TF-IDF semantic fallback when a snapshot has no dense index.