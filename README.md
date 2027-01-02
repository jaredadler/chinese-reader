# Zhuyin Reader

A private web app for reading zhuyin-annotated Chinese articles on a computer or phone.

- Upload `.html` articles and keep them in a library: a sidebar on a computer, a drop-down list on a phone.
- Or paste a link to a Chinese Wikipedia article: the app fetches it, adds zhuyin and puts it in the library.
- Or paste the text of any article. Simplified Chinese is converted to traditional.
- Or take a photo of text, such as a museum placard. The app reads it, and you check the text before adding it.
- Edit pasted text and photo texts later, or add more, such as the next page of a pamphlet.
- See how hard each article is: its level in TOCFL and HSK is shown in the list, with details under **View**.
- Select a word and press the book button (**Define**) for its zhuyin, Chinese definition and English meaning from two dictionaries. Each part of the answer names its source. If neither dictionary has the word, Gemini answers instead, and the answer says so.
- Ask Gemini to explain the selection: **中** gives its meaning in context, and **英** translates it into English.
- Read in lines, or in vertical columns from right to left (**Reading Orientation** under **View**).
- Hide zhuyin on words you know: the **Annotation** slider under **View** goes from every word, through the 500 to 10,000 most common, to none.
- On a phone, tap a word to select it, or hold and slide to select a passage.
- Highlight text. Highlights and answers sync between devices and export to Markdown.

You deploy your own copy to your own Google Cloud project, and only the Google account you choose can sign in.

**The app doesn't add zhuyin to uploaded files.** It displays HTML that already has it, for example through an embedded zhuyin font. Such fonts often choose a character's reading with invisible codes (U+E0100 to U+E01EF); the app stores these unchanged and leaves them out of AI requests and exports.

## Run it on your computer

You need Python 3.12. No Google account is needed: AI replies and photo texts are fake and files stay in `./data/`. Dictionary lookups are real; add `MOEDICT=off` to work offline.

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

### See what Gemini costs

Each Gemini request is labelled with the feature it was for:

| `feature` | Used for |
|---|---|
| `zhuyin` | Choosing readings when you add or edit text |
| `explain-chinese`, `explain-english` | The two Explain buttons |
| `define` | Define, when neither dictionary has the word |

- **Real costs:** in the Google Cloud console, open **Billing → Reports**, then under **Group by** choose label keys and `feature`. Costs usually appear within a day. Requests made before you deployed the labels have none.
- **Estimate:** run `./gemini-usage.sh` for each feature's requests, tokens and share of the cost over the last 30 days, or `./gemini-usage.sh 7` for 7 days. It reads token counts from the app's logs, which never contain your text, and uses the prices set at the top of the script.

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
BUILD=zhuyin-reader-build@$PROJECT_ID.iam.gserviceaccount.com
gcloud projects remove-iam-policy-binding $PROJECT_ID \
  --member=serviceAccount:$BUILD --role=roles/run.builder --condition=None
gcloud iam service-accounts delete $BUILD
gcloud iam workload-identity-pools delete zhuyin-reader-github --location=global
```

App images stay in the `cloud-run-source-deploy` repository in Artifact Registry, which other Cloud Run services may share.

## Deploy automatically from GitHub

Optional. Every push to `main` that passes the tests can deploy itself. This works from a public repo: GitHub signs in to Google with short-lived logins (Workload Identity Federation), so there is no key to store. Until you turn it on, the deploy job is skipped.

1. Deploy by hand first, as above, and check that you can sign in.
2. Run `./setup-ci.sh OWNER/REPO` with your own GitHub repo. It creates one service account that can deploy the app and another that only builds it, and accepts logins only from that repo's `main` branch.
3. Follow the steps it prints to add three secrets and a variable on GitHub.

Good to know:

- Anyone who can push to `main` can deploy code that reads your articles and notes. Protect those accounts with two-factor login.
- The deploy account's role covers every Cloud Run service in the project, so a project used only for this app is safest.
- Workflow logs on a public repo are public, so the job hides `gcloud`'s output. If a deployment fails, look at Cloud Build history and the Cloud Run logs in the Google Cloud console.
- Automatic deployments update the code only. After changing `deploy.env` or `deploy.sh`, run `./deploy.sh` yourself.
- To pause, set the `DEPLOY_ENABLED` variable to `false`.

## Dictionaries

- **重編國語辭典修訂本**, © Ministry of Education, Taiwan, [CC BY-ND 3.0 TW](https://creativecommons.org/licenses/by-nd/3.0/tw/), looked up through [moedict.tw](https://www.moedict.tw/). When you use Define on a short run of Chinese characters, your server sends just those characters to moedict.tw. If the site is down, Define carries on without it. Quotations from classical texts are left out.
- **[CC-CEDICT](https://cc-cedict.org/)**, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), ships as `app/cedict.txt.gz`. The app shows its pinyin as zhuyin and prefers the Taiwan reading where one is given. To update it:
  ```bash
  curl -fL -o app/cedict.txt.gz https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz
  ```

To select whole words on a phone, your server splits the article with [jieba](https://github.com/fxsjy/jieba) (MIT), using its larger dictionary (`app/jieba.txt.gz`) and the words in CC-CEDICT.

## Wikipedia articles

Only links to articles on zh.wikipedia.org are accepted. The server asks Wikipedia's API for the Taiwan version and keeps the headings, text, lists and pictures. Tables, footnotes and reference sections are left out. Pictures load from Wikimedia when you read.

- **Zhuyin** is drawn by [BpmfZihiKaiStd](https://github.com/ButTaiwan/bpmfvs) (`static/fonts/`, licences beside it). The app adds the font's invisible codes to choose each character's reading. The copy here, `BpmfReaderKai.woff2`, is changed so that zhuyin can be hidden on every reading (see `scripts/build-font.py`).
- **Readings** come from [McBopomofo](https://github.com/openvanilla/McBopomofo)'s dictionary (MIT, `app/phrases.txt.gz` and `app/readings.txt.gz`). Where a character's reading depends on the sentence, Gemini chooses among those the font has, so the article's text is sent to Gemini once. If Gemini fails, those characters show their usual reading.
- **Common words** for the Annotation slider are the 10,000 with the highest counts in McBopomofo's `phrase.occ` (`app/common_words.txt`).
- Some readings will be wrong, mostly in names.

Article text is from Wikipedia, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); each imported article links to the version used.

## Pasted text

Each line becomes a paragraph, and zhuyin is added as for Wikipedia articles. If you give no title, a short first line becomes the title. Text is limited to 100,000 characters.

- **Gemini** is optional here. With **Use Gemini to choose readings** off, adding the text sends nothing to Gemini, and characters whose reading depends on the sentence show their usual one. Explain still sends what you select.
- **Simplified Chinese** is converted to Taiwan's characters with [OpenCC](https://github.com/BYVoid/OpenCC) (Apache 2.0). The words themselves stay as written.
- Check that a site's terms allow your use of its text.

## Editing

Articles made from pasted text or photos have a pencil button in the list. It opens their text without zhuyin, and **Add photo** puts the text of more photos at the end. Uploaded files and Wikipedia articles can't be edited.

- Only new and changed paragraphs get zhuyin again, so only those go to Gemini.
- Highlights move along with their words. If you remove or rewrite highlighted text, the highlight stays in the list but is no longer marked in the article.
- Saving replaces the old text; no earlier version is kept.

## Photos

**Photo** reads up to 20 photos for an article with [Google Cloud Vision](https://cloud.google.com/vision/docs/ocr). The text goes in the same box as pasted text, for you to correct.

- **Cost:** Google reads 1,000 photos a month for free, then charges [$1.50 per 1,000](https://cloud.google.com/vision/pricing). The app stops at 900 a month (`MONTHLY_LIMIT` in `app/photo.py`).
- **Privacy:** each photo is sent to Google. The page first shrinks it to 2,000 pixels, which also removes the location saved in it.
- **Storage:** photos are kept inside the article, below its text, and deleted with it. Remove one in the box if you don't want to keep it.
- If you ran `setup.sh` before the app had this, enable the API once: `gcloud services enable vision.googleapis.com --project=your-project-id`

## Reading levels

Each article gets a TOCFL and an HSK level when it's added. Articles added earlier get theirs the next time you open the app.

- **How:** the level is the first one whose words, with those of the levels below it, cover 90% of the text. Long words on no list count as the listed words they are made of. What is still on no list, mostly names, is left out.
- **How good it is:** with the 90% rule, 11 of 14 official TOCFL mock reading tests came out at the upper level of their band (A2, B2 or C1), and the other three one level away. The Novice test came out as A1. It looks only at vocabulary, not at grammar or how familiar the topic is, and it is an estimate, not a test result. HSK has one word list for levels 7 to 9, so they can't be told apart.
- **TOCFL** levels use Taiwan's [TBCL word list, 2026 edition](https://coct.naer.edu.tw/page.jsp?ID=41) (© National Academy for Educational Research, CC BY 4.0), which the test uses from 2027. Its levels 1 to 7 are shown as Novice and A1 to C2.
- **HSK** levels use the syllabus of November 2025, which the test uses from December 2026, as extracted by [hsk30](https://github.com/harukicoder/hsk30) (MIT).

`scripts/build-levels.py` combines both into `app/levels.txt.gz` (see `app/levels.LICENSE.txt`).

## Code

- `app/main.py`: routes, validation and security headers
- `app/storage.py`: local and Google Cloud storage
- `app/dictionary.py`: dictionary lookups and pinyin to zhuyin conversion
- `app/wikipedia.py`: fetching and cleaning Wikipedia articles
- `app/pasted.py`: pasted text, and simplified to traditional conversion
- `app/highlights.py`: moving highlights when text is edited
- `app/photo.py`: reading the text in photos
- `app/page.py`: the HTML page made for an annotated article
- `app/annotate.py`: choosing zhuyin readings
- `app/levels.py`: estimating an article's reading level
- `app/words.py`: splitting text into words
- `app/ai.py`: prompts and Gemini streaming
- `static/`: the page, in plain HTML, CSS and JavaScript

Uploaded HTML is untrusted. It is shown only in a sandboxed iframe where scripts can't run; never add `allow-scripts` to it.
