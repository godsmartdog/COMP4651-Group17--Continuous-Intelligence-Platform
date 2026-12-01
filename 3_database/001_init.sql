-- Keep the core schema first in Docker's lexically ordered init directory.
CREATE TABLE IF NOT EXISTS catalog_snapshots (
    snapshot_id VARCHAR(128) PRIMARY KEY,
    published_at TIMESTAMPTZ NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    events_processed BIGINT NOT NULL DEFAULT 0,
    repos_indexed BIGINT NOT NULL DEFAULT 0,
    bot_filtered_pct NUMERIC(5,2) NOT NULL DEFAULT 0,
    incr_runtime_min NUMERIC(10,2) NOT NULL DEFAULT 0,
    tfidf_index_path TEXT,
    embed_index_path TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX IF NOT EXISTS catalog_snapshots_one_active
    ON catalog_snapshots (is_active)
    WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS repositories_gold (
    snapshot_id VARCHAR(128) NOT NULL REFERENCES catalog_snapshots(snapshot_id) ON DELETE CASCADE,
    repo_name VARCHAR(255) NOT NULL,
    description TEXT,
    language VARCHAR(128),
    topics TEXT[] NOT NULL DEFAULT '{}',
    semantic_concepts TEXT[] NOT NULL DEFAULT '{}',
    repo_created_at TIMESTAMPTZ,
    is_newly_created BOOLEAN NOT NULL DEFAULT FALSE,
    tags TEXT[] NOT NULL DEFAULT '{}',
    stars_24h INTEGER NOT NULL DEFAULT 0,
    forks_24h INTEGER NOT NULL DEFAULT 0,
    issues_24h INTEGER NOT NULL DEFAULT 0,
    prs_24h INTEGER NOT NULL DEFAULT 0,
    pushes_24h INTEGER NOT NULL DEFAULT 0,
    baseline_avg_7d NUMERIC(12,3) NOT NULL DEFAULT 0,
    momentum_z_score NUMERIC(12,3) NOT NULL DEFAULT 0,
    ml_cluster VARCHAR(128),
    hourly_history JSONB NOT NULL DEFAULT '[]'::JSONB,
    rank_order INTEGER,
    PRIMARY KEY (snapshot_id, repo_name)
);

CREATE INDEX IF NOT EXISTS repositories_gold_momentum_idx
    ON repositories_gold (snapshot_id, momentum_z_score DESC);

CREATE TABLE IF NOT EXISTS user_profiles (
    username VARCHAR(128) PRIMARY KEY,
    avatar_url TEXT,
    role_title VARCHAR(255),
    selected_tags TEXT[] NOT NULL DEFAULT '{}',
    signal_goals TEXT[] NOT NULL DEFAULT '{}',
    workflow_query TEXT NOT NULL DEFAULT '',
    onboarding_completed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_feedback (
    username VARCHAR(128) NOT NULL REFERENCES user_profiles(username) ON DELETE CASCADE,
    repo_name VARCHAR(255) NOT NULL,
    is_saved BOOLEAN NOT NULL DEFAULT FALSE,
    is_hidden BOOLEAN NOT NULL DEFAULT FALSE,
    relevance_score SMALLINT,
    is_unfamiliar BOOLEAN NOT NULL DEFAULT TRUE,
    study_rated BOOLEAN NOT NULL DEFAULT FALSE,
    generating_model VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (username, repo_name),
    CONSTRAINT user_feedback_relevance_check
        CHECK (relevance_score IS NULL OR relevance_score BETWEEN 0 AND 2)
);

CREATE INDEX IF NOT EXISTS user_feedback_ratings_idx
    ON user_feedback (username, updated_at)
    WHERE relevance_score IS NOT NULL;

CREATE TABLE IF NOT EXISTS pipeline_benchmarks (
    horizon_label VARCHAR(64) PRIMARY KEY,
    sort_order INTEGER NOT NULL,
    full_recompute_min NUMERIC(12,3) NOT NULL,
    incremental_update_min NUMERIC(12,3) NOT NULL
);

CREATE INDEX IF NOT EXISTS pipeline_benchmarks_sort_idx
    ON pipeline_benchmarks (sort_order);

CREATE TABLE IF NOT EXISTS model_cost_accounting (
    model_name VARCHAR(255) PRIMARY KEY,
    sort_order INTEGER NOT NULL,
    indexing_time VARCHAR(64) NOT NULL,
    latency_p50_p95 VARCHAR(64) NOT NULL,
    ram_usage VARCHAR(64) NOT NULL,
    disk_footprint VARCHAR(64) NOT NULL,
    precision_at_10 NUMERIC(5,3) NOT NULL,
    ndcg_at_10 NUMERIC(5,3) NOT NULL,
    novelty_at_10 NUMERIC(5,3) NOT NULL
);

CREATE INDEX IF NOT EXISTS model_cost_accounting_sort_idx
    ON model_cost_accounting (sort_order);