#!/bin/bash
# Incrementally update the catalog. Run this on the master.
# Usage: bash run-incremental.sh /data/gitpulse/bronze /data/gitpulse/lake spark://10.0.1.10:7077
set -euo pipefail

BRONZE=${1:?usage: bash run-incremental.sh BRONZE_ROOT LAKE_ROOT spark://MASTER:7077}
LAKE=${2:?usage: bash run-incremental.sh BRONZE_ROOT LAKE_ROOT spark://MASTER:7077}
MASTER=${3:?usage: bash run-incremental.sh BRONZE_ROOT LAKE_ROOT spark://MASTER:7077}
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
exec "$PYSPARK_PYTHON" -m catalog.incremental \
  --bronze-root "$BRONZE" \
  --lake-root "$LAKE" \
  --master "$MASTER"
