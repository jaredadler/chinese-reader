# Zhuyin Reader

A private web app for reading zhuyin-annotated Chinese articles on a computer or phone.

- Upload `.html` articles and keep them in a library.
- Select text and ask Gemini to define it, explain it in simpler Chinese, or translate it.
- Highlight text. Highlights and answers sync between devices and export to Markdown.

You deploy your own copy to your own Google Cloud project, and only the Google account you choose can sign in.

**The app doesn't add zhuyin.** It displays HTML that already has it, for example through an embedded zhuyin font. Such fonts often choose a character's reading with invisible codes (U+E0100 to U+E01EF); the app stores these unchanged and leaves them out of AI requests and exports.

## Run it on your computer

You need Python 3.12. No Google account is needed: AI replies are fake and files stay in `./data/`.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
STORAGE=local FAKE_AI=1 uvicorn app.main:app --reload
```

Open http://localhost:8000 and try `tests/fixtures/article.html`.

To use real Gemini replies, which are billed to your project:

```bash
gcloud auth application-default login
STORAGE=local GOOGLE_CLOUD_PROJECT=your-project-id uvicorn app.main:app --reload
```

Run the tests with `playwright install chromium` (once), then `python -m pytest`.

## Deploy to Google Cloud

You need a Google Cloud project with billing enabled, the Owner role on it, and the [gcloud CLI](https://cloud.google.com/sdk/docs/install).

```bash
gcloud auth login
cp deploy.env.example deploy.env    # then set PROJECT_ID and USER_EMAIL
./setup.sh                          # once
./deploy.sh                         # now, and for every update
```

`deploy.env` is gitignored. Don't commit it. There are no API keys: the app uses its own service account to call Gemini.

### Projects without a Google organisation

This includes most projects made with a personal Gmail account. Between `setup.sh` and the first `deploy.sh`, create the OAuth client that the login page (Identity-Aware Proxy, IAP) uses:

1. In the Cloud console, open [Google Auth Platform > Branding](https://console.cloud.google.com/auth/branding) and choose the audience **External**.
2. Create a client of type **Web application**.
3. Add this redirect URI to it, with the client's own ID filled in:
   `https://iap.googleapis.com/v1/oauth/clientIds/CLIENT_ID:handleRedirect`
4. Save the following as `iap_settings.yaml`, which is gitignored:
   ```yaml
   access_settings:
     oauth_settings:
       client_id: CLIENT_ID
       client_secret: CLIENT_SECRET
   ```
5. Run `gcloud iap settings set iap_settings.yaml --project=your-project-id`, then delete the file.

See [Google's IAP guide](https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run) if a step has changed.

### Check access

Before uploading anything, open the URL in a private window: you should get a Google sign-in page. Then sign in with an account you did not allow: it should be refused.

To allow someone else, change `USER_EMAIL` and run `./deploy.sh` again. Everyone you allow shares one library.

### What it uses

| Service | Purpose |
|---|---|
| Cloud Run | The app. At most one instance, none when idle |
| Identity-Aware Proxy | Google sign-in |
| Cloud Storage | Article files, in a private bucket |
| Firestore | Article list, highlights and answers |
| Gemini on Google Cloud | AI replies, `gemini-3.8-flash` by default |
| Cloud Build, Artifact Registry | Building and storing the app image |

The app and its storage run in `asia-east1` (Taiwan) by default. Gemini uses the `global` endpoint, so selected text and its paragraph may be processed in another region.

Set a [budget alert](https://cloud.google.com/billing/docs/how-to/budgets) on the project. It warns you about spending but doesn't stop it.

### Remove everything

If the project is used only for this app, delete the project:

```bash
gcloud projects delete your-project-id
```

Otherwise, delete each part. This permanently removes your articles and highlights, so export first. Use your own values if you changed the defaults.

```bash
PROJECT_ID=your-project-id
SA=zhuyin-reader@$PROJECT_ID.iam.gserviceaccount.com
gcloud config set project $PROJECT_ID
gcloud run services delete zhuyin-reader --region=asia-east1
gcloud storage rm --recursive gs://$PROJECT_ID-zhuyin-articles
gcloud firestore databases delete --database=zhuyin
for role in roles/datastore.user roles/aiplatform.user; do
  gcloud projects remove-iam-policy-binding $PROJECT_ID \
    --member=serviceAccount:$SA --role=$role --condition=None
done
gcloud iam service-accounts delete $SA
```

If you set up automatic deployment, also run:

```bash
CI=zhuyin-reader-deploy@$PROJECT_ID.iam.gserviceaccount.com
for role in roles/run.sourceDeveloper roles/serviceusage.serviceUsageConsumer; do
  gcloud projects remove-iam-policy-binding $PROJECT_ID \
    --member=serviceAccount:$CI --role=$role --condition=None
done
gcloud iam service-accounts delete $CI
gcloud iam workload-identity-pools delete zhuyin-reader-github --location=global
```

App images stay in the `cloud-run-source-deploy` repository in Artifact Registry, which other Cloud Run services may share.

## Deploy automatically from GitHub

Optional. Every push to `main` that passes the tests can deploy itself. This works from a public repo: GitHub signs in to Google with short-lived logins (Workload Identity Federation), so there is no key to store. Until you turn it on, the deploy job is skipped.

1. Deploy by hand first, as above, and check that you can sign in.
2. Run `./setup-ci.sh OWNER/REPO` with your own GitHub repo. It creates a service account that can deploy the app, and accepts logins only from that repo's `main` branch.
3. Follow the steps it prints to add three secrets and a variable on GitHub.

Good to know:

- Anyone who can push to `main` can deploy code that reads your articles and notes. Protect those accounts with two-factor login.
- The deploy account's role covers every Cloud Run service in the project, so a project used only for this app is safest.
- Workflow logs on a public repo are public, so the job hides `gcloud`'s output. If a deployment fails, look at Cloud Build history and the Cloud Run logs in the Google Cloud console.
- Automatic deployments update the code only. After changing `deploy.env` or `deploy.sh`, run `./deploy.sh` yourself.
- To pause, set the `DEPLOY_ENABLED` variable to `false`.

## Code

- `app/main.py`: routes, validation and security headers
- `app/storage.py`: local and Google Cloud storage
- `app/ai.py`: prompts and Gemini streaming
- `static/`: the page, in plain HTML, CSS and JavaScript

Uploaded HTML is untrusted. It is shown only in a sandboxed iframe where scripts can't run; never add `allow-scripts` to it.
