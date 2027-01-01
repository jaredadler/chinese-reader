# shellcheck shell=bash disable=SC2034
# Loaded by setup.sh and deploy.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

fail() { echo "Error: $*" >&2; exit 1; }

command -v gcloud >/dev/null || fail "gcloud is not installed. See https://cloud.google.com/sdk/docs/install"
[[ -f deploy.env ]] || fail "deploy.env not found. Run: cp deploy.env.example deploy.env, then edit it."
# shellcheck disable=SC1091
source deploy.env

[[ -n "${PROJECT_ID:-}" && "$PROJECT_ID" != your-project-id ]] || fail "Set PROJECT_ID in deploy.env"
[[ -n "${USER_EMAIL:-}" && "$USER_EMAIL" != you@example.com ]] || fail "Set USER_EMAIL in deploy.env"
REGION=${REGION:-asia-east1}
SERVICE=${SERVICE:-zhuyin-reader}
BUCKET=${BUCKET:-$PROJECT_ID-zhuyin-articles}
FIRESTORE_DB=${FIRESTORE_DB:-zhuyin}
GEMINI_MODEL=${GEMINI_MODEL:-gemini-3.8-flash}
GEMINI_LOCATION=${GEMINI_LOCATION:-global}
SERVICE_ACCOUNT=$SERVICE@$PROJECT_ID.iam.gserviceaccount.com

# Applies to this script only; your gcloud configuration is not changed
export CLOUDSDK_CORE_PROJECT=$PROJECT_ID
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)') ||
  fail "Cannot read project $PROJECT_ID. Run 'gcloud auth login' and check PROJECT_ID."

retry() {  # new service accounts take a little while to become visible
  local try
  for try in 1 2 3 4 5 6; do
    "$@" >/dev/null && return
    echo "Not ready yet, retrying ($try)..." >&2
    sleep 10
  done
  fail "Gave up on: $*"
}

grant_project_role() {
  retry gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:$1" --role="$2" --condition=None
}
