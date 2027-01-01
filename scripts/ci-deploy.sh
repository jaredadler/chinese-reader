#!/usr/bin/env bash
# Used by GitHub Actions. Updates the code of a service that deploy.sh already created;
# its settings and access rules stay as they are.
# Logs on a public repo are public, so gcloud's output is never printed.
set -euo pipefail
: "${PROJECT_ID:?secret GCP_PROJECT_ID is not set}"
REGION=${REGION:-asia-east1}
SERVICE=${SERVICE:-zhuyin-reader}

# Never create a service here: it would lack the sign-in protection
if ! gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" >/dev/null 2>&1; then
  echo "::error::The Cloud Run service can't be read. Run ./deploy.sh once by hand, then check setup-ci.sh and the secrets."
  exit 1
fi
if ! gcloud run deploy "$SERVICE" --source . --project "$PROJECT_ID" --region "$REGION" --quiet >/dev/null 2>&1; then
  echo "::error::Deployment failed. Details are in Cloud Build history and Cloud Run logs in the Google Cloud console."
  exit 1
fi
echo "Deployed."
