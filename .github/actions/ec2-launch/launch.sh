#!/bin/bash
# SPDX-License-Identifier: MIT
#
# Launch an EC2 instance and wait for SSH. Used by action.yml next to this file.
#
# Reads INSTANCE_ARCH (x86_64 or aarch64), the architecture of the EC2 machine
# and not the build target, and VOLUME_SIZE (GiB). Writes instance_id and
# public_ip to $GITHUB_OUTPUT. If it fails after the instance exists, it
# terminates the instance.

set -euo pipefail

: "${INSTANCE_ARCH:?INSTANCE_ARCH is not set}"
: "${VOLUME_SIZE:?VOLUME_SIZE is not set}"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is not set}"

AVAILABILITY_ZONES=(us-west-2a us-west-2b us-west-2c us-west-2d)
KEY_NAME=github-actions-runner
SECURITY_GROUP=sg-09c18dc7c46327e69
SSH_ATTEMPTS=30
SSH_RETRY_DELAY=10

case "$INSTANCE_ARCH" in
    x86_64)
        ami="ami-00f46ccd1cbfb363e"
        instance_type=c6a.8xlarge
        name_tag=github-runner
        ;;
    aarch64)
        ami="$(aws ssm get-parameter \
            --name /aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id \
            --query 'Parameter.Value' \
            --output text)"
        instance_type=c7g.8xlarge
        name_tag=github-runner-arm64
        ;;
    *)
        echo "::error::Unknown instance arch: ${INSTANCE_ARCH}" >&2
        exit 1
        ;;
esac
echo "Using AMI ${ami}, instance type ${instance_type}, ${VOLUME_SIZE} GiB"

# Prints the new instance ID. Extra arguments go to run-instances.
run_instance() {
    aws ec2 run-instances \
        --image-id "$ami" \
        --instance-type "$instance_type" \
        --key-name "$KEY_NAME" \
        --security-group-ids "$SECURITY_GROUP" \
        --block-device-mappings "[{\"DeviceName\":\"/dev/sda1\",\"Ebs\":{\"VolumeSize\":${VOLUME_SIZE},\"VolumeType\":\"gp3\"}}]" \
        --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=${name_tag}}]" \
        --query 'Instances[0].InstanceId' \
        --output text \
        "$@"
}

# First let AWS choose the zone, then try each one, for when capacity is short.
echo "Launching instance (AWS chooses the availability zone)..."
instance_id="$(run_instance)" || instance_id=""
if [[ "$instance_id" != i-* ]]; then
    for az in "${AVAILABILITY_ZONES[@]}"; do
        echo "Trying availability zone ${az}..."
        instance_id="$(run_instance --placement "AvailabilityZone=${az}")" || instance_id=""
        [[ "$instance_id" == i-* ]] && break
    done
fi
if [[ "$instance_id" != i-* ]]; then
    echo "::error::Failed to launch an instance in any availability zone" >&2
    exit 1
fi

ready=false
cleanup() {
    if [[ "$ready" != true ]]; then
        echo "Launch did not complete. Terminating ${instance_id}..." >&2
        aws ec2 terminate-instances --instance-ids "$instance_id" >&2 ||
            echo "::error::Could not terminate ${instance_id}. Terminate it by hand." >&2
    fi
}
trap cleanup EXIT

echo "instance_id=${instance_id}" >> "$GITHUB_OUTPUT"
echo "Launched instance: ${instance_id}"
aws ec2 wait instance-running --instance-ids "$instance_id"
public_ip="$(aws ec2 describe-instances \
    --instance-ids "$instance_id" \
    --query 'Reservations[0].Instances[0].PublicIpAddress' \
    --output text)"
echo "public_ip=${public_ip}" >> "$GITHUB_OUTPUT"
echo "Instance running at: ${public_ip}"

echo "Waiting for SSH to be ready..."
for ((i = 1; i <= SSH_ATTEMPTS; i++)); do
    if ssh -o StrictHostKeyChecking=no -o ConnectTimeout=5 -i ~/.ssh/id_rsa "ubuntu@${public_ip}" true 2>/dev/null; then
        ready=true
        echo "SSH is ready"
        exit 0
    fi
    echo "Waiting for SSH... attempt ${i}/${SSH_ATTEMPTS}"
    sleep "$SSH_RETRY_DELAY"
done

echo "::error::SSH on ${public_ip} did not become ready" >&2
exit 1
