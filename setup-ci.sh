#!/usr/bin/env bash
# One-time setup so GitHub Actions can deploy without a stored key. Safe to run again.
# Usage: ./setup-ci.sh OWNER/REPO
source "$(dirname "$0")/scripts/common.sh"

REPO=${1:-}
[[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || fail "Usage: ./setup-ci.sh OWNER/REPO"
gcloud run services describe "$SERVICE" --region "$REGION" >/dev/null 2>&1 ||
  fail "Service $SERVICE not found in $REGION. Run ./setup.sh and ./deploy.sh first."

# The numeric ID can't be taken over if the repo is renamed or deleted.
# A private repo isn't visible here: find its ID yourself and set GITHUB_REPO_ID.
REPO_ID=${GITHUB_REPO_ID:-$(curl -fsS "https://api.github.com/repos/$REPO" |
  sed -n 's/^  "id": \([0-9]*\),$/\1/p')} || true
[[ "$REPO_ID" =~ ^[0-9]+$ ]] || fail "Could not look up $REPO. If it is private, set GITHUB_REPO_ID."

POOL=$SERVICE-github
DEPLOYER=$SERVICE-deploy@$PROJECT_ID.iam.gserviceaccount.com
BUILDER=$SERVICE-build@$PROJECT_ID.iam.gserviceaccount.com
POOL_PATH=projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/$POOL

echo "Enabling APIs..."
gcloud services enable iam.googleapis.com iamcredentials.googleapis.com \
  sts.googleapis.com cloudresourcemanager.googleapis.com

echo "Creating the deploy service account..."
gcloud iam service-accounts describe "$DEPLOYER" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SERVICE-deploy" --display-name="Zhuyin Reader deploys"
grant_project_role "$DEPLOYER" roles/run.sourceDeveloper
grant_project_role "$DEPLOYER" roles/serviceusage.serviceUsageConsumer
# Lets it deploy a service that runs as the app's account
retry gcloud iam service-accounts add-iam-policy-binding "$SERVICE_ACCOUNT" \
  --member="serviceAccount:$DEPLOYER" --role=roles/iam.serviceAccountUser

# Builds use their own account. The default one often has Editor on the whole
# project, which GitHub should not be able to borrow.
echo "Creating the build service account..."
gcloud iam service-accounts describe "$BUILDER" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$SERVICE-build" --display-name="Zhuyin Reader builds"
grant_project_role "$BUILDER" roles/run.builder
retry gcloud iam service-accounts add-iam-policy-binding "$BUILDER" \
  --member="serviceAccount:$DEPLOYER" --role=roles/iam.serviceAccountUser

echo "Trusting $REPO (main branch only)..."
gcloud iam workload-identity-pools describe "$POOL" --location=global >/dev/null 2>&1 ||
  gcloud iam workload-identity-pools create "$POOL" --location=global --display-name="GitHub Actions"
if gcloud iam workload-identity-pools providers describe github --location=global \
  --workload-identity-pool="$POOL" >/dev/null 2>&1; then
  VERB=update-oidc
else
  VERB=create-oidc
fi
gcloud iam workload-identity-pools providers "$VERB" github --location=global \
  --workload-identity-pool="$POOL" \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository_id=assertion.repository_id" \
  --attribute-condition="assertion.repository_id == '$REPO_ID' && assertion.ref == 'refs/heads/main' && assertion.environment == 'production'"
retry gcloud iam service-accounts add-iam-policy-binding "$DEPLOYER" \
  --member="principalSet://iam.googleapis.com/$POOL_PATH/attribute.repository_id/$REPO_ID" \
  --role=roles/iam.workloadIdentityUser

cat <<DONE

Google Cloud is ready. Now, on GitHub, at https://github.com/$REPO/settings/environments

1. Create an environment named: production
2. Under "Deployment branches and tags", choose "Selected branches and tags" and add: main
3. Add these environment secrets:
   GCP_PROJECT_ID                  $PROJECT_ID
   GCP_DEPLOY_SERVICE_ACCOUNT      $DEPLOYER
   GCP_WORKLOAD_IDENTITY_PROVIDER  $POOL_PATH/providers/github
DONE
if [[ "$REGION" != asia-east1 || "$SERVICE" != zhuyin-reader ]]; then
  cat <<DONE
   Because you changed the defaults, also add these as environment secrets:
   GCP_REGION                      $REGION
   GCP_SERVICE                     $SERVICE
DONE
fi
cat <<DONE
4. At https://github.com/$REPO/settings/variables/actions add a repository variable:
   DEPLOY_ENABLED                  true

The next push to main will deploy. Access can take about 5 minutes to start working.
DONE
