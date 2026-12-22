# Run once in Google Cloud Shell. Lets GitHub Actions in johnniecheung-dev/swingdesk-pipeline
# (and no other repository) act as the github-pipeline service account. No key file is created.
set -e
PROJECT_ID=project-e9d2fd10-2f46-46e8-b18
REPO=johnniecheung-dev/swingdesk-pipeline
SA=github-pipeline@${PROJECT_ID}.iam.gserviceaccount.com

gcloud config set project "$PROJECT_ID"
gcloud services enable iamcredentials.googleapis.com sts.googleapis.com iam.googleapis.com

gcloud iam workload-identity-pools create github \
  --location=global --display-name="GitHub Actions"

gcloud iam workload-identity-pools providers create-oidc swingdesk \
  --location=global --workload-identity-pool=github \
  --display-name="swingdesk-pipeline" \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository=='${REPO}'"

PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')

gcloud iam service-accounts add-iam-policy-binding "$SA" \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github/attribute.repository/${REPO}"

echo
echo "Copy this line into the GitHub variable GCP_WIF_PROVIDER:"
echo "projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github/providers/swingdesk"
