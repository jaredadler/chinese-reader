#!/usr/bin/env bash
# Build and deploy the app. Run it again for every update.
source "$(dirname "$0")/scripts/common.sh"

gcloud run deploy "$SERVICE" --source . --region "$REGION" \
  --service-account "$SERVICE_ACCOUNT" --no-allow-unauthenticated --iap \
  --memory 512Mi --max-instances 1 \
  --set-env-vars "STORAGE=gcp,BUCKET=$BUCKET,FIRESTORE_DB=$FIRESTORE_DB,GEMINI_MODEL=$GEMINI_MODEL,GOOGLE_CLOUD_PROJECT=$PROJECT_ID,GOOGLE_CLOUD_LOCATION=$GEMINI_LOCATION"

echo "Allowing $USER_EMAIL to sign in..."
gcloud run services add-iam-policy-binding "$SERVICE" --region "$REGION" \
  --member="serviceAccount:service-$PROJECT_NUMBER@gcp-sa-iap.iam.gserviceaccount.com" \
  --role=roles/run.invoker >/dev/null
gcloud iap web add-iam-policy-binding --resource-type=cloud-run \
  --service="$SERVICE" --region="$REGION" \
  --member="user:$USER_EMAIL" --role=roles/iap.httpsResourceAccessor >/dev/null

URL=$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')
# A signed-out visitor must never get the page itself
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$URL" || true)
if [[ "$CODE" == 200 ]]; then
  fail "$URL answered a signed-out request. Check that IAP is on before uploading anything."
fi
echo "Deployed: $URL"
echo "New access can take a few minutes to start working."
