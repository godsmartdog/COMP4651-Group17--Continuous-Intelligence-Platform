#!/bin/bash
# Mount the same EFS path on every master and worker.
# Usage: sudo bash mount-efs.sh fs-0123456789abcdef0.efs.us-east-1.amazonaws.com
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo bash $0 fs-0123456789abcdef0.efs.us-east-1.amazonaws.com"
  exit 1
fi

EFS_DNS=${1:?usage: sudo bash mount-efs.sh fs-0123456789abcdef0.efs.us-east-1.amazonaws.com [/data/gitpulse]}
MOUNT=${2:-/data/gitpulse}
mkdir -p "$MOUNT"
if mountpoint -q "$MOUNT"; then
  echo "$MOUNT is already mounted"
  exit 0
fi
mount -t nfs4 -o nfsvers=4.1,rsize=1048576,wsize=1048576,hard,timeo=600,retrans=2,noresvport "${EFS_DNS}:/" "$MOUNT"
mkdir -p "$MOUNT/bronze/gharchive" "$MOUNT/lake" "$MOUNT/spark-events"
if [ -n "${SUDO_USER:-}" ] && id "$SUDO_USER" >/dev/null 2>&1; then
  chown "$SUDO_USER" "$MOUNT" "$MOUNT/bronze" "$MOUNT/bronze/gharchive" "$MOUNT/lake" "$MOUNT/spark-events"
fi
echo "$MOUNT"
