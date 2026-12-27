#!/bin/bash

set +x  # Key custody must never enter shell tracing.

# Manual CloudFormation deployment for the y-agent shared infrastructure stack
# (queues, storage, web distribution and CloudFront VPC origins).
# Usage: ./scripts/deploy.sh

AWS_PROFILE=${AWS_PROFILE:-default}
STACK_NAME=${STACK_NAME:-y-agent}
AWS_REGION=${AWS_REGION:-us-east-1}

# Load environment variables from .env if it exists
if [ -f ".env" ]; then
    echo "Loading environment variables from .env..."
    export $(grep -v '^#' .env | xargs)
fi

set -e

echo "Starting deployment of ${STACK_NAME} in ${AWS_REGION}..."

PARAM_OVERRIDES=()
add_param() {
    local param_name="$1"
    local env_var="$2"
    if [ -n "${!env_var}" ]; then
        PARAM_OVERRIDES+=("$param_name=${!env_var}")
    fi
}

add_param "DomainName" "DOMAIN_NAME"
add_param "CertificateArn" "CERTIFICATE_ARN"
add_param "ControlPlaneInstanceId" "CONTROL_PLANE_INSTANCE_ID"
add_param "ControlPlaneOriginDomain" "CONTROL_PLANE_ORIGIN_DOMAIN"
add_param "ControlPlaneSecurityGroupId" "CONTROL_PLANE_SECURITY_GROUP_ID"

# Run only from a DB-reachable deploy host. With no parameter name set, the
# guard does not read SSM, so this deploy stays available before the separate
# grant and SSM copy. This script does not copy the key or change IAM.
uv run python scripts/tenant_encryption_guard.py

aws cloudformation deploy \
    --profile "$AWS_PROFILE" \
    --stack-name "$STACK_NAME" \
    --region "$AWS_REGION" \
    --template-file template.yaml \
    --parameter-overrides "${PARAM_OVERRIDES[@]}" \
    --capabilities CAPABILITY_IAM

echo ""
echo "Deployment complete!"
echo ""
