#!/bin/bash
# Time full rebuild vs incremental update. Run this on the master.
# Usage: bash run-bench.sh spark://10.0.1.10:7077
# Real hours: bash run-bench.sh spark://10.0.1.10:7077 --bronze-root /data/gitpulse/bronze --work-root /data/gitpulse/bench
set -euo pipefail

MASTER=${1:?usage: bash run-bench.sh spark://MASTER:7077 [--bronze-root PATH --work-root PATH]}
shift
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source /etc/profile.d/gitpulse-spark.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/common.sh"

IP=$(gitpulse_private_ip)
export SPARK_MASTER="$MASTER"
export SPARK_DRIVER_HOST="${SPARK_DRIVER_HOST:-$IP}"
export SPARK_LOCAL_IP="$SPARK_DRIVER_HOST"
if [ -d /data/gitpulse/spark-events ]; then
  export SPARK_EVENT_LOG_DIR=/data/gitpulse/spark-events
fi
cd "$GITPULSE_PIPELINE"
exec "$PYSPARK_PYTHON" "$GITPULSE_PIPELINE/benchmarks/run_cluster_bench.py" --master "$MASTER" "$@"
