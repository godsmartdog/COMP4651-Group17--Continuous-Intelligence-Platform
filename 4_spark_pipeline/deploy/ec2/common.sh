#!/bin/bash
# Shared helpers for the EC2 Spark scripts.

gitpulse_private_ip() {
  local token ip
  token=$(curl -fsS -m 2 -X PUT "http://169.254.169.254/latest/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 60" || true)
  if [ -n "${token}" ]; then
    ip=$(curl -fsS -m 2 -H "X-aws-ec2-metadata-token: ${token}" "http://169.254.169.254/latest/meta-data/local-ipv4" || true)
    if [ -n "${ip}" ]; then
      printf '%s\n' "${ip}"
      return 0
    fi
  fi
  hostname -I | awk '{print $1}'
}
