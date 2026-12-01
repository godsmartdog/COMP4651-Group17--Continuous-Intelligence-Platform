#!/bin/bash
# Start the Spark standalone master. Prints the URL workers must join.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source /etc/profile.d/gitpulse-spark.sh
# shellcheck disable=SC1091
source "$SCRIPT_DIR/common.sh"

IP=$(gitpulse_private_ip)
export SPARK_MASTER_HOST="$IP"
export SPARK_LOCAL_IP="$IP"
export SPARK_PUBLIC_DNS="$IP"

"$SPARK_HOME/sbin/start-master.sh"
echo "Master URL: spark://${IP}:7077"
echo "Master UI:  http://${IP}:8080"
