#!/usr/bin/env bash
# One-time setup of the Google Cloud resources. Safe to run again.
source "$(dirname "$0")/scripts/common.sh"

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

echo "Enabling APIs..."
gcloud services enable run.googleapis.com iap.googleapis.com firestore.googleapis.com \
  storage.googleapis.com aiplatform.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com

echo "Creating the article bucket..."
gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 ||
  gcloud storage buckets create "gs://$BUCKET" --location="$REGION" \
    --uniform-bucket-level-access --public-access-prevention

echo "Creating the Firestore database..."
gcloud firestore databases describe --database="$FIRESTORE_DB" >/dev/null 2>&1 ||
  gcloud firestore databases create --database="$FIRESTORE_DB" --location="$REGION"

echo "Creating the app's service account..."
gcloud iam service-accounts describe "$SERVICE_ACCOUNT" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SERVICE" --display-name="Zhuyin Reader"

echo "Granting roles..."
retry gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --member="serviceAccount:$SERVICE_ACCOUNT" --role=roles/storage.objectAdmin
grant_project_role "$SERVICE_ACCOUNT" roles/datastore.user
grant_project_role "$SERVICE_ACCOUNT" roles/aiplatform.user
# Lets Cloud Build build the image from source
grant_project_role "$PROJECT_NUMBER-compute@developer.gserviceaccount.com" roles/run.builder

echo "Creating the login proxy's (IAP) service identity..."
gcloud beta services identity create --service=iap.googleapis.com

echo
echo "Setup finished. If this project has no Google organisation, set up the OAuth"
echo "client described in the README before running ./deploy.sh."
