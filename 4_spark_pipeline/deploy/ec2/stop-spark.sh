#!/bin/bash
set -euo pipefail
# shellcheck disable=SC1091
source /etc/profile.d/gitpulse-spark.sh
"$SPARK_HOME/sbin/stop-worker.sh" || true
"$SPARK_HOME/sbin/stop-master.sh" || true
