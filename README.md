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

## Publish a Gold catalog snapshot

The Spark pipeline writes validated versioned Parquet snapshots to the
lakehouse. Publish the selected snapshot to PostgreSQL only after the Gold
quality checks pass. The publisher builds matching retrieval indexes first,
then inserts the candidate rows and switches the active snapshot in one
PostgreSQL transaction.

Ingestion output is expected under `4_spark_pipeline/data/bronze`, with
`gharchive/` and `github_api/` subdirectories. Run a full catalog rebuild with:

```bash
docker compose run --rm --build spark-pipeline \
  python3 -m catalog.build_catalog \
  --bronze-root /workspace/4_spark_pipeline/data/bronze \
  --lake-root /app/data_lakehouse
```

For subsequent updates, use the incremental processor with the same roots:

```bash
docker compose run --rm spark-pipeline \
  python3 -m catalog.incremental \
  --bronze-root /workspace/4_spark_pipeline/data/bronze \
  --lake-root /app/data_lakehouse
```

Publish the validated `CURRENT` snapshot to PostgreSQL:

```bash
docker compose run --rm spark-pipeline \
  python3 -m catalog.publish_postgres \
  --lake-root /app/data_lakehouse
```

To publish a specific validated snapshot, pass `--snapshot-id <id>`. The
optional `--incr-runtime-min <minutes>` value records measured incremental
runtime; it defaults to `0` when no measurement is available. The pipeline
resolves Java from `JAVA_HOME` or `PATH` and uses the installed PySpark bundle
when `HADOOP_HOME` is not set. If host port `5432` is already occupied, prefix
the Compose commands with `POSTGRES_PORT=5433` (or another available host
port).