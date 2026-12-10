#!/bin/bash

# Deploy static files to S3 bucket
AWS_PROFILE=${AWS_PROFILE:-}
PROFILE_FLAG=""
if [ -n "$AWS_PROFILE" ]; then
    PROFILE_FLAG="--profile $AWS_PROFILE"
fi

# Load environment variables from .env if it exists (don't override existing vars)
if [ -f ".env" ]; then
    echo "Loading environment variables from .env..."
    while IFS= read -r line; do
        key="${line%%=*}"
        value="${line#*=}"
        if [ -n "$key" ] && [ -z "${!key}" ]; then
            export "$key=$value"
        fi
    done < <(grep -v '^#' .env | grep -v '^$')
fi

# Build the web app
echo "Building web app..."
npm install --prefix web
VITE_GOOGLE_CLIENT_ID=$GOOGLE_CLIENT_ID VITE_GA_MEASUREMENT_ID=${VITE_GA_MEASUREMENT_ID:-$GA_MEASUREMENT_ID} npm run build --prefix web

STATIC_DIR="web/dist"

if [ ! -d "$STATIC_DIR" ]; then
    echo "Error: Build failed - '$STATIC_DIR' not found"
    exit 1
fi

echo "Deploying static files to S3 bucket: $WEB_BUCKET_NAME"

# Sync hashed assets first (immutable, no --delete yet so in-flight visitors
# on the previous index.html still resolve old chunks during rollout).
if [ -d "$STATIC_DIR/assets" ]; then
    aws s3 sync "$STATIC_DIR/assets" "s3://$WEB_BUCKET_NAME/assets" \
        $PROFILE_FLAG \
        --cache-control "public, max-age=31536000, immutable"
fi

# Sync root static files (index.html, manifest.json, favicons, etc.) with
# revalidation so deploys take effect immediately.
aws s3 sync "$STATIC_DIR" "s3://$WEB_BUCKET_NAME" \
    $PROFILE_FLAG \
    --delete \
    --exclude "assets/*" \
    --cache-control "public, max-age=0, must-revalidate"

# Prune obsolete hashed assets now that index.html references the new build.
if [ -d "$STATIC_DIR/assets" ]; then
    aws s3 sync "$STATIC_DIR/assets" "s3://$WEB_BUCKET_NAME/assets" \
        $PROFILE_FLAG \
        --delete \
        --cache-control "public, max-age=31536000, immutable"
fi

echo "Static files deployed successfully!"

# Invalidate CloudFront cache if distribution ID is provided
if [ -n "$CLOUDFRONT_DISTRIBUTION_ID" ]; then
    echo "Invalidating CloudFront cache..."
    aws cloudfront create-invalidation \
        $PROFILE_FLAG \
        --distribution-id $CLOUDFRONT_DISTRIBUTION_ID \
        --paths "/*" \
        --no-cli-pager
    echo "CloudFront cache invalidation started"
else
    echo "CLOUDFRONT_DISTRIBUTION_ID not set - skipping cache invalidation"
fi
