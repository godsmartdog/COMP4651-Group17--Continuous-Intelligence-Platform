#!/bin/bash
# Download recent GH Archive hours onto the shared bronze path.
# Usage: bash fetch-hours.sh 6
set -euo pipefail
HOURS=${1:-6}
# shellcheck disable=SC1091
source /etc/profile.d/gitpulse-spark.sh
mkdir -p /data/gitpulse/bronze/gharchive
cd "$GITPULSE_PIPELINE"
exec "$PYSPARK_PYTHON" -m fetch_gh_archive --hours "$HOURS" --output /data/gitpulse/bronze/gharchive
