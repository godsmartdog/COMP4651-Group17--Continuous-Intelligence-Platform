#!/bin/bash
# Install Java 17, Python 3.10 or 3.11, and PySpark on this EC2 instance.
# Ubuntu 22.04 has Python 3.10 and does not ship a python3.11 package.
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

apt_has_candidate() {
  local candidate
  candidate=$(apt-cache policy "$1" | awk '/Candidate:/ {print $2; exit}')
  [ -n "$candidate" ] && [ "$candidate" != "(none)" ]
}

install_apt_python() {
  # apt output stays on the terminal. Only the interpreter name goes to stdout.
  if apt_has_candidate python3.11; then
    apt-get install -y python3.11 python3.11-venv >&2
    printf '%s\n' python3.11
    return 0
  fi
  if apt_has_candidate python3.10; then
    apt-get install -y python3.10 python3.10-venv >&2
    printf '%s\n' python3.10
    return 0
  fi
  apt-get install -y software-properties-common >&2
  add-apt-repository -y ppa:deadsnakes/ppa >&2
  apt-get update >&2
  apt-get install -y python3.11 python3.11-venv >&2
  printf '%s\n' python3.11
}

if command -v dnf >/dev/null 2>&1; then
  dnf install -y java-17-amazon-corretto-headless python3.11 rsync nfs-utils tar gzip curl
  dnf install -y python3.11-pip || true
  PYTHON=python3.11
elif command -v apt-get >/dev/null 2>&1; then
  apt-get update
  apt-get install -y openjdk-17-jre-headless rsync nfs-common tar gzip curl ca-certificates
  PYTHON=$(install_apt_python)
else
  echo "This script supports Amazon Linux (dnf) and Ubuntu (apt)."
  exit 1
fi

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Python 3.10 or 3.11 is required. Found: ${PYTHON}"
  exit 1
fi
echo "Using $($PYTHON -c 'import sys; print(sys.version.split()[0])') at $(command -v "$PYTHON")"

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

SPARK_HOME=/opt/spark
if [ ! -x "$SPARK_HOME/sbin/start-master.sh" ]; then
  curl -fL "https://archive.apache.org/dist/spark/spark-3.5.7/spark-3.5.7-bin-hadoop3.tgz" -o /tmp/spark-3.5.7.tgz
  tar -xzf /tmp/spark-3.5.7.tgz -C /opt
  rm -rf "$SPARK_HOME"
  mv /opt/spark-3.5.7-bin-hadoop3 "$SPARK_HOME"
  rm -f /tmp/spark-3.5.7.tgz
fi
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
  chown -R "$OWNER" /opt/gitpulse /opt/spark /data/gitpulse
fi

echo "GitPulse Spark is installed."
echo "Code: $INSTALL_ROOT"
echo "Next on the master: bash $PIPELINE/deploy/ec2/start-master.sh"
