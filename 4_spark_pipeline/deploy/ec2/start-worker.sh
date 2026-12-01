#!/bin/bash
# Join this machine to a standalone master.
# Usage: bash start-worker.sh spark://10.0.1.10:7077
set -euo pipefail

MASTER=${1:?usage: bash start-worker.sh spark://MASTER_PRIVATE_IP:7077}
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source /etc/profile.d/gitpulse-spark.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/common.sh"

IP=$(gitpulse_private_ip)
export SPARK_LOCAL_IP="$IP"
"$SPARK_HOME/sbin/start-worker.sh" "$MASTER"
echo "Worker started for $MASTER"
echo "Worker UI: http://${IP}:8081"
