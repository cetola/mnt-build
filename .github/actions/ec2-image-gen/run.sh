#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# action.yml next to this file sets PUBLIC_IP, INSTANCE_ID, SYSIMAGE,
# BOOTLOADER, UBOOT_SHA and ZERO_FILL_MAX_MB.
set -euo pipefail

SSH_OPTS="-T -i ~/.ssh/id_rsa -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ServerAliveCountMax=20 -o TCPKeepAlive=yes -o ConnectTimeout=15"
SYSIMAGE="$(printf '%s' "$SYSIMAGE" | tr -d '\r\n')"
BOOTLOADER="$(printf '%s' "$BOOTLOADER" | tr -d '\r\n')"
UBOOT_SHA="$(printf '%s' "$UBOOT_SHA" | tr -d '\r\n')"
ZERO_FILL_MAX_MB="$(printf '%s' "$ZERO_FILL_MAX_MB" | tr -d '\r\n')"
# shellcheck disable=SC2088 # The remote shell expands ~.
REMOTE_STATE_DIR="~/mnt-build/.gha-image-gen"
REMOTE_EXIT_CODE="${REMOTE_STATE_DIR}/exit_code"
REMOTE_PID_FILE="${REMOTE_STATE_DIR}/pid"
# shellcheck disable=SC2088
REMOTE_LOG="~/mnt-build/image-gen-remote-run.log"

q_bootloader="$(printf '%q' "$BOOTLOADER")"
q_uboot_sha="$(printf '%q' "$UBOOT_SHA")"
q_zero_fill="$(printf '%q' "$ZERO_FILL_MAX_MB")"
q_sysimage="$(printf '%q' "$SYSIMAGE")"
remote_payload="cd ~/mnt-build || exit 97; chmod +x ./scripts/image-gen.sh; export UBOOT_SHA=${q_uboot_sha}; export ZERO_FILL_MAX_MB=${q_zero_fill}; sudo --preserve-env=UBOOT_SHA,ZERO_FILL_MAX_MB ./scripts/image-gen.sh --sysimage ${q_sysimage} --bootloader ${q_bootloader}; rc=\$?; echo \$rc > ${REMOTE_EXIT_CODE}; exit \$rc"
q_remote_payload="$(printf '%q' "$remote_payload")"

ssh $SSH_OPTS "ubuntu@$PUBLIC_IP" "set -euo pipefail; \
  mkdir -p ${REMOTE_STATE_DIR}; \
  rm -f ${REMOTE_EXIT_CODE}; \
  rm -f ${REMOTE_PID_FILE}; \
  nohup bash -lc ${q_remote_payload} > ${REMOTE_LOG} 2>&1 < /dev/null & \
  echo \$! > ${REMOTE_PID_FILE}"

echo "Remote image-gen launched. Polling for completion..."
max_polls=120   # 1h at 30s intervals
poll_interval=30
final_rc=""
prev_tail=""
for ((i=1; i<=max_polls; i++)); do
  status="$(ssh $SSH_OPTS "ubuntu@$PUBLIC_IP" "if [[ -f ${REMOTE_EXIT_CODE} ]]; then cat ${REMOTE_EXIT_CODE}; else echo RUNNING; fi" 2>/dev/null || echo SSH_RETRY)"
  status="$(printf '%s' "$status" | tr -d '\r\n')"
  if [[ "$status" == "RUNNING" || "$status" == "SSH_RETRY" || -z "$status" ]]; then
    if [[ "$status" == "SSH_RETRY" || -z "$status" ]]; then
      ec2_state="$(aws ec2 describe-instances \
        --instance-ids "$INSTANCE_ID" \
        --query 'Reservations[0].Instances[0].State.Name' \
        --output text 2>/dev/null || echo unknown)"
      if [[ "$ec2_state" != "running" ]]; then
        echo "EC2 instance is no longer running (state=$ec2_state). Failing image-gen poll early." >&2
        aws ec2 describe-instances \
          --instance-ids "$INSTANCE_ID" \
          --query 'Reservations[0].Instances[0].{State:State.Name,StateReason:StateReason,StateTransitionReason:StateTransitionReason,InstanceLifecycle:InstanceLifecycle,PublicIp:PublicIpAddress}' \
          --output json || true
        exit 143
      fi
      echo "SSH unreachable but EC2 state is still 'running'; will retry poll." >&2
    fi
    elapsed_min=$(( (i * poll_interval) / 60 ))
    log_tail="$(ssh $SSH_OPTS "ubuntu@$PUBLIC_IP" "tail -n 5 ~/mnt-build/image-gen-remote-run.log 2>/dev/null" || true)"
    if [[ -n "$log_tail" && "$log_tail" != "$prev_tail" ]]; then
      echo "[poll ${i}/${max_polls} | ~${elapsed_min}m] image-gen progress:"
      echo "$log_tail"
      prev_tail="$log_tail"
    else
      echo "[poll ${i}/${max_polls} | ~${elapsed_min}m] image-gen still running..."
    fi
    sleep "$poll_interval"
    continue
  fi
  final_rc="$status"
  break
done

if [[ -z "$final_rc" ]]; then
  echo "Timed out waiting for remote image-gen completion (1h cap)." >&2
  echo "Attempting to collect logs before forced termination..."
  mkdir -p build-logs || true
  scp $SSH_OPTS "ubuntu@$PUBLIC_IP:~/mnt-build/image-gen-remote-run.log" build-logs/ 2>/dev/null || true
  scp $SSH_OPTS "ubuntu@$PUBLIC_IP:~/mnt-build/image-gen-*.log" build-logs/ 2>/dev/null || true
  echo "Terminating EC2 instance due to image-gen timeout..."
  aws ec2 terminate-instances --instance-ids "$INSTANCE_ID" || true
  exit 124
fi

echo "Remote image-gen exit code: $final_rc"
if [[ "$final_rc" != "0" ]]; then
  exit "$final_rc"
fi
