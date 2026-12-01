UPDATE catalog_snapshots SET is_active = FALSE;

INSERT INTO catalog_snapshots (
    snapshot_id, published_at, is_active, events_processed, repos_indexed,
    bot_filtered_pct, incr_runtime_min
) VALUES (
    'render-demo-v1', CURRENT_TIMESTAMP, TRUE,
    0, 0, 0, 0
)
ON CONFLICT (snapshot_id) DO UPDATE SET
    published_at = EXCLUDED.published_at,
    is_active = EXCLUDED.is_active,
    events_processed = EXCLUDED.events_processed,
    repos_indexed = EXCLUDED.repos_indexed,
    bot_filtered_pct = EXCLUDED.bot_filtered_pct,
    incr_runtime_min = EXCLUDED.incr_runtime_min,
    tfidf_index_path = NULL,
    embed_index_path = NULL;

DELETE FROM repositories_gold
WHERE snapshot_id = 'render-demo-v1';

INSERT INTO repositories_gold (
    snapshot_id, repo_name, description, language, topics, semantic_concepts,
    repo_created_at, is_newly_created, tags, stars_24h, forks_24h, issues_24h,
    prs_24h, pushes_24h, baseline_avg_7d, momentum_z_score, ml_cluster,
    hourly_history, rank_order
) VALUES
    ('render-demo-v1', 'quantflow-labs/event-sim-engine',
     'Event-driven simulation engine for quantitative investment evaluation and portfolio replay.',
     'Python / Rust', ARRAY['quantitative-finance','event-driven','simulation','portfolio-evaluation'],
     ARRAY['backtest','backtesting','trading','strategies','algorithmic','market','alpha','python'],
     TIMESTAMPTZ '2026-11-04 00:00:00+00', TRUE,
     ARRAY['quant-finance','python','rust-systems'], 420, 58, 19, 14, 46, 22, 15.800,
     'Newly Created', '[8,15,32,75,150,265,420]'::JSONB, 1),
    ('render-demo-v1', 'pytrade-org/backtest-lite-cli',
     'Lightweight Python CLI scripts for backtesting simple moving-average trading strategies on CSV candles.',
     'Python', ARRAY['backtesting','trading-strategies','csv','python'],
     ARRAY['backtesting','trading','strategies','candles'],
     TIMESTAMPTZ '2025-08-19 00:00:00+00', FALSE,
     ARRAY['quant-finance','python','devtools'], 145, 24, 6, 3, 12, 18, 6.400,
     'Lexical Match', '[14,22,38,55,84,112,145]'::JSONB, 2),
    ('render-demo-v1', 'deepseek-ai/DeepSeek-MoE-V4',
     'Mixture-of-Experts LLM inference engine with FP8 CUDA kernels and low-latency token routing.',
     'Python / CUDA', ARRAY['llm-inference','mixture-of-experts','cuda','transformer'],
     ARRAY['ai','neural','deep-learning','gpu','serving','model'],
     TIMESTAMPTZ '2026-10-29 00:00:00+00', TRUE,
     ARRAY['ai-llm','python'], 2840, 410, 92, 37, 68, 145, 18.420,
     'Viral Breakout', '[120,185,310,490,820,1450,2840]'::JSONB, 3),
    ('render-demo-v1', 'apache/spark-lakehouse-agent',
     'Deterministic Parquet snapshot validation, event_id deduplication, and adaptive shuffle tuning for Spark.',
     'Scala / Python', ARRAY['apache-spark','parquet','lakehouse','deduplication'],
     ARRAY['distributed','pipeline','big-data','etl','streaming','catalog'],
     TIMESTAMPTZ '2026-10-21 00:00:00+00', TRUE,
     ARRAY['data-spark','python','cloud-go'], 1190, 215, 31, 28, 94, 82.5, 14.150,
     'Newly Created', '[60,95,180,320,540,810,1190]'::JSONB, 4),
    ('render-demo-v1', 'langchain-ai/langgraph-swarm',
     'Multi-agent workflow state machine with deterministic checkpoint recovery and tool orchestration.',
     'Python / TypeScript', ARRAY['agents','workflow-engine','checkpointing','llm'],
     ARRAY['autonomous','reasoning','rag','assistant','orchestrator'],
     TIMESTAMPTZ '2026-11-01 00:00:00+00', TRUE,
     ARRAY['ai-llm','python','typescript-web'], 780, 142, 27, 19, 83, 95, 9.850,
     'High Momentum', '[80,125,210,330,460,610,780]'::JSONB, 5),
    ('render-demo-v1', 'astral-sh/uv-workspace-rs',
     'Zero-overhead Rust package resolver and deterministic lockfile build orchestrator.',
     'Rust', ARRAY['rust','package-manager','build-tool','cli'],
     ARRAY['fast','compiler','dependency','monorepo','tooling'],
     TIMESTAMPTZ '2026-09-14 00:00:00+00', FALSE,
     ARRAY['rust-systems','python','devtools'], 960, 88, 22, 16, 112, 70, 12.840,
     'Viral Breakout', '[55,90,165,290,470,710,960]'::JSONB, 6),
    ('render-demo-v1', 'vercel/next-edge-runtime',
     'Lightweight V8 isolate execution layer for globally distributed full-stack TypeScript web apps.',
     'TypeScript', ARRAY['edge-runtime','typescript','serverless','v8'],
     ARRAY['frontend','web','react','api','cloud','fast'],
     TIMESTAMPTZ '2026-06-10 00:00:00+00', FALSE,
     ARRAY['typescript-web','cloud-go','devtools'], 640, 128, 18, 24, 115, 110.2, 8.940,
     'High Momentum', '[90,130,190,280,390,510,640]'::JSONB, 7),
    ('render-demo-v1', 'cncf/kube-ebpf-tracer',
     'Zero-instrumentation eBPF kernel packet profiler for diagnosing cloud microservice latency.',
     'Go / C', ARRAY['ebpf','kubernetes','observability','networking'],
     ARRAY['distributed','monitoring','incident','logs','tracing','cloud'],
     TIMESTAMPTZ '2026-11-06 00:00:00+00', TRUE,
     ARRAY['cloud-go','rust-systems'], 530, 74, 11, 9, 59, 68, 7.620,
     'Newly Created', '[60,85,140,210,310,420,530]'::JSONB, 8)
ON CONFLICT (snapshot_id, repo_name) DO UPDATE SET
    description = EXCLUDED.description,
    language = EXCLUDED.language,
    topics = EXCLUDED.topics,
    semantic_concepts = EXCLUDED.semantic_concepts,
    repo_created_at = EXCLUDED.repo_created_at,
    is_newly_created = EXCLUDED.is_newly_created,
    tags = EXCLUDED.tags,
    stars_24h = EXCLUDED.stars_24h,
    forks_24h = EXCLUDED.forks_24h,
    issues_24h = EXCLUDED.issues_24h,
    prs_24h = EXCLUDED.prs_24h,
    pushes_24h = EXCLUDED.pushes_24h,
    baseline_avg_7d = EXCLUDED.baseline_avg_7d,
    momentum_z_score = EXCLUDED.momentum_z_score,
    ml_cluster = EXCLUDED.ml_cluster,
    hourly_history = EXCLUDED.hourly_history,
    rank_order = EXCLUDED.rank_order;

UPDATE catalog_snapshots AS snapshot
SET repos_indexed = stats.repo_count,
    events_processed = stats.activity_count,
    published_at = CURRENT_TIMESTAMP
FROM (
    SELECT
        snapshot_id,
        COUNT(*) AS repo_count,
        COALESCE(SUM(stars_24h + forks_24h + issues_24h + prs_24h + pushes_24h), 0) AS activity_count
    FROM repositories_gold
    WHERE snapshot_id = 'render-demo-v1'
    GROUP BY snapshot_id
) AS stats
WHERE snapshot.snapshot_id = stats.snapshot_id;

INSERT INTO pipeline_benchmarks (
    horizon_label, sort_order, full_recompute_min, incremental_update_min
) VALUES
    ('24h Catalog', 1, 14.2, 2.1),
    ('7d Catalog', 2, 89.5, 3.4),
    ('30d Catalog', 3, 380.0, 5.8)
ON CONFLICT (horizon_label) DO UPDATE SET
    sort_order = EXCLUDED.sort_order,
    full_recompute_min = EXCLUDED.full_recompute_min,
    incremental_update_min = EXCLUDED.incremental_update_min;

INSERT INTO model_cost_accounting (
    model_name, sort_order, indexing_time, latency_p50_p95, ram_usage,
    disk_footprint, precision_at_10, ndcg_at_10, novelty_at_10
) VALUES
    ('Baseline · Sublinear TF-IDF + Cosine', 1, '1.8 sec', '4.2 ms / 9.1 ms',
     '310 MB', '28 MB', 0.64, 0.68, 0.71),
    ('Main · Sentence Transformer (all-MiniLM-L6-v2)', 2, '42.6 sec',
     '18.5 ms / 34.0 ms', '1.85 GB', '412 MB', 0.86, 0.89, 0.84)
ON CONFLICT (model_name) DO UPDATE SET
    sort_order = EXCLUDED.sort_order,
    indexing_time = EXCLUDED.indexing_time,
    latency_p50_p95 = EXCLUDED.latency_p50_p95,
    ram_usage = EXCLUDED.ram_usage,
    disk_footprint = EXCLUDED.disk_footprint,
    precision_at_10 = EXCLUDED.precision_at_10,
    ndcg_at_10 = EXCLUDED.ndcg_at_10,
    novelty_at_10 = EXCLUDED.novelty_at_10;