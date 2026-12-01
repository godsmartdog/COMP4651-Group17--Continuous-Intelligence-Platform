#!/bin/bash
# Install Java 17, Python 3.11, and PySpark on this EC2 instance.
# Run on every master and worker: sudo bash bootstrap.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo bash $0"
  exit 1
fi

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd "$SCRIPT_DIR/../../.." && pwd)
INSTALL_ROOT=/opt/gitpulse/src
OWNER=${SUDO_USER:-root}

if command -v dnf >/dev/null 2>&1; then
  dnf install -y java-17-amazon-corretto-headless python3.11 rsync nfs-utils tar gzip curl
  dnf install -y python3.11-pip || true
  PYTHON=python3.11
elif command -v apt-get >/dev/null 2>&1; then
  apt-get update
  apt-get install -y openjdk-17-jre-headless python3.11 python3.11-venv rsync nfs-common tar gzip curl
  PYTHON=python3.11
else
  echo "This script supports Amazon Linux (dnf) and Ubuntu (apt)."
  exit 1
fi

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "python3.11 is required."
  exit 1
fi

mkdir -p /opt/gitpulse
if [ "$REPO_ROOT" != "$INSTALL_ROOT" ]; then
  mkdir -p "$INSTALL_ROOT"
  rsync -a --delete \
    --exclude '.git' \
    --exclude '.venv' \
    --exclude 'data_lakehouse' \
    "$REPO_ROOT/" "$INSTALL_ROOT/"
fi

"$PYTHON" -m venv /opt/gitpulse/venv
/opt/gitpulse/venv/bin/pip install --upgrade pip
/opt/gitpulse/venv/bin/pip install -r "$INSTALL_ROOT/4_spark_pipeline/requirements-cluster.txt"

SPARK_HOME=$(/opt/gitpulse/venv/bin/python -c "import pathlib, pyspark; print(pathlib.Path(pyspark.__file__).resolve().parent)")
JAVA_BIN=$(readlink -f "$(command -v java)")
JAVA_HOME=$(dirname "$(dirname "$JAVA_BIN")")
PIPELINE="$INSTALL_ROOT/4_spark_pipeline"

mkdir -p "$SPARK_HOME/conf" /data/gitpulse/bronze/gharchive /data/gitpulse/lake /data/gitpulse/spark-events
cat > "$SPARK_HOME/conf/spark-env.sh" <<EOF
export JAVA_HOME=$JAVA_HOME
export PYSPARK_PYTHON=/opt/gitpulse/venv/bin/python
export PYSPARK_DRIVER_PYTHON=/opt/gitpulse/venv/bin/python
export SPARK_WORKER_CORES=\${SPARK_WORKER_CORES:-2}
export SPARK_WORKER_MEMORY=\${SPARK_WORKER_MEMORY:-3g}
EOF

cat > /etc/profile.d/gitpulse-spark.sh <<EOF
export JAVA_HOME=$JAVA_HOME
export SPARK_HOME=$SPARK_HOME
export PATH="\$SPARK_HOME/bin:\$SPARK_HOME/sbin:\$PATH"
export PYSPARK_PYTHON=/opt/gitpulse/venv/bin/python
export PYSPARK_DRIVER_PYTHON=/opt/gitpulse/venv/bin/python
export PYTHONPATH=$PIPELINE:$PIPELINE/ingestion
export GITPULSE_HOME=$INSTALL_ROOT
export GITPULSE_PIPELINE=$PIPELINE
export SPARK_EXECUTOR_MEMORY=\${SPARK_EXECUTOR_MEMORY:-2g}
export SPARK_DRIVER_MEMORY=\${SPARK_DRIVER_MEMORY:-2g}
EOF
chmod 644 /etc/profile.d/gitpulse-spark.sh "$SPARK_HOME/conf/spark-env.sh"

if [ "$OWNER" != "root" ] && id "$OWNER" >/dev/null 2>&1; then
  chown -R "$OWNER" /opt/gitpulse /data/gitpulse
fi

echo "GitPulse Spark is installed."
echo "Code: $INSTALL_ROOT"
echo "Next on the master: bash $PIPELINE/deploy/ec2/start-master.sh"
