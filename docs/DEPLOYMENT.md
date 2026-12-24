# Deployment

The app ships as **one container** (API + officer workbench) that needs **one PostgreSQL 16
database** and **one persistent volume** for claim files. Any host that runs a Docker image and can
reach a PostgreSQL database will do. Serverless/function hosts will not: the app keeps
long-running OCR/adjudication jobs in-process and needs the Tesseract binary.

## What was verified, and what was not

Verified locally with Docker (the exact `Dockerfile` in this repo, a throw-away PostgreSQL 16, a
fresh database):

| Check | Result |
|---|---|
| Image builds; starts healthy in about 3 s | Pass |
| `alembic upgrade head` and policy ingest run on a fresh database | Pass |
| Plain `postgres://` URLs (as many hosts provide) are accepted | Pass |
| Access gate: no / wrong token `401`, right token `200`; `/health` and `/workbench/` public | Pass |
| 20 claims submitted in one burst to `POST /api/eval/claims`: all complete (about 60 s), no stall. The files were served from a local test server, so this run used `ALLOW_PRIVATE_DOWNLOADS=true`; production must not | Pass |
| Gold set through the container (Linux Tesseract 5.5.0, live SOAP lookup): decision, amount and clauses 20/20 | Pass (in-sample, see [EVALUATION.md](EVALUATION.md)) |
| Start-up without the policy PDFs: clear one-line error and exit status 1 on an empty database; normal start when the products are already stored | Pass |
| No decision was submitted to the SOAP service during these runs | Confirmed |

**Not verified:** any real hosting provider, TLS, a custom domain, memory limits below the
laptop's (the container used about 250 MiB during a burst of 20 submissions; treat **512 MB as a
floor** and 1 GB as comfortable), and behaviour after weeks of uptime. Do these checks on the real host (see
[Check the deployment](#check-the-deployment)).

## What you need

1. A PostgreSQL 16 database and its connection URL (`postgresql://`, `postgres://` and
   `postgresql+psycopg://` are all accepted).
2. A host that runs the image, with a **persistent volume mounted at `/data/files`**. Claim files are
   stored there; the database only references them.
3. The three policy wording PDFs (see [Policy wordings](#policy-wordings)).
4. The SOAP sandbox credentials from the assignment.

## Settings

Set these as environment variables on the host (never bake them into the image, never commit them).

| Variable | Required | Notes |
|---|---|---|
| `DATABASE_URL` | yes | Your PostgreSQL URL. |
| `SOAP_BASE_URL`, `SOAP_USERNAME`, `SOAP_PASSWORD` | yes | Core-system sandbox. |
| `ACCESS_TOKEN` | **yes on a public host** | Gates `/api/v1/*` and the workbench's data with `Authorization: Bearer <token>`. Unset means the officer API is open to anyone with the URL. Generate: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. |
| `PROTECT_EVAL` | no (`false`) | `true` also requires the token on `/api/eval/*`. Leave `false` if the party calling the evaluation hook cannot send a header. |
| `STORAGE_DIR` | no (`/data/files`) | Where claim files are written. Must be on the persistent volume. |
| `POLICY_DIR` | no (`/app/backend/policies`) | Folder holding the three wording PDFs. |
| `MAX_CONCURRENT_JOBS` | no (`3`) | Evaluation jobs processed at once; the rest wait as `queued`. Keep it below the database pool size (15). |
| `ALLOW_PRIVATE_DOWNLOADS` | no (`false`) | **Leave `false`.** `true` lets the download hook fetch loopback/private addresses (testing only). |
| `MAX_DOWNLOAD_BYTES`, `DOWNLOAD_TIMEOUT_SECONDS` | no | Remote download limits (10 MiB, 20 s). |
| `PORT` | no (`8000`) | Many hosts inject this themselves. |

## Policy wordings

The engine needs the three policy wordings in the database. On every start the container runs
`scripts/ingest_policies.py`, which loads any product that is missing and leaves the rest untouched.
It needs these files in `POLICY_DIR`:

```
smart_policy_wording.pdf   family_policy_wording.pdf   senior_policy_wording.pdf
```

`data/` is git-ignored, so a deployment built from a clean checkout does **not** contain them. Either
copy them into `backend/policies/` before building the image (the Dockerfile copies `backend/`), or
mount them and point `POLICY_DIR` at the mount. If a needed file is missing the container exits at
start-up with a one-line message naming the missing files, instead of serving a claim engine with no
rules. Once all three products are stored the files are no longer needed.

## Run it with Docker Compose (recommended)

[docker-compose.deploy.yml](../docker-compose.deploy.yml) starts the app and its own PostgreSQL with
two named volumes (`db_data`, `claim_files`). It is a separate Compose project, so it never touches the
development database from `docker-compose.yml`.

1. Put these in `.env` (copy `.env.example`): `DB_PASSWORD` (letters, digits and `- _ . ~` only, it
   goes into a URL), `SOAP_BASE_URL`, `SOAP_USERNAME`, `SOAP_PASSWORD`, `ACCESS_TOKEN`.
2. Make sure the three policy PDFs are in `data/assignment/policies/` (or set `POLICY_SOURCE`).
3. `docker compose -f docker-compose.deploy.yml up -d --build` (the first build takes a few minutes).
4. `curl http://127.0.0.1:8000/health`, then open `http://127.0.0.1:8000/workbench/` and enter the token.

Useful commands (add `-f docker-compose.deploy.yml` to each):

```bash
docker compose -f docker-compose.deploy.yml logs -f app   # watch the app
docker compose -f docker-compose.deploy.yml down          # stop; data is kept in the volumes
docker compose -f docker-compose.deploy.yml up -d --build # redeploy after pulling new code
```

**Never** add `-v` to `down` unless you mean to delete the database and all claim files.

Optional settings: `APP_PORT` (host port, default `8000`; change it if something already uses 8000),
`APP_BIND` (default `127.0.0.1`, reachable from this machine only; use `0.0.0.0` on a public server
and put HTTPS in front), `POLICY_SOURCE` (folder with the PDFs, default `./data/assignment/policies`).

Tested: build, start, token gate, restart with the volumes kept (claim, uploaded file and policies all
survived `down` and `up`). Not tested: a public server, HTTPS.

## Run it with plain Docker

```bash
docker build -t starr-claims .

docker run -d --name starr-claims -p 8000:8000 \
  -e DATABASE_URL='postgresql://USER:PASSWORD@HOST:5432/DBNAME' \
  -e SOAP_BASE_URL='...' -e SOAP_USERNAME='...' -e SOAP_PASSWORD='...' \
  -e ACCESS_TOKEN='...' \
  -v starr-claim-files:/data/files \
  starr-claims
```

On start the container applies the database migrations (additive only; they never drop data), loads
any missing policy, then serves with **one worker**. Keep it at one instance: evaluation jobs run
in-process and resume from the database after a restart, so a second instance would duplicate work.
Redeploying is safe: every start-up step is idempotent.

## Check the deployment

Replace `$URL` with the public address and `$TOKEN` with `ACCESS_TOKEN`.

```bash
curl -s  $URL/health                                     # {"status":"healthy", ...}
curl -si $URL/api/v1/claims | head -1                    # HTTP 401 without the token
curl -s  -H "Authorization: Bearer $TOKEN" "$URL/api/v1/claims?limit=1"   # 200
curl -si $URL/workbench/ | head -1                       # 200: the page loads, asks for the token
```

Then open `$URL/workbench/` in a private/incognito window, enter the token, and open a claim.

## Keeping it up

The submission needs the link to work, unattended, until **31 January**. Before choosing a host:

* **Free tiers often sleep** after idle time (the first request then takes tens of seconds) and
  **free databases may expire or be deleted**. Check the provider's *current* terms for both. If
  either applies, pay for the smallest always-on instance and database, or pick another host.
* Use the host's **health check** on `/health` and its restart-on-failure policy.
* Turn on **database backups** if the provider offers them. Never reset or drop the database to
  "fix" a deployment; the migrations are written to be re-run safely.
* A restart loses nothing: queued/running evaluation jobs are picked up again from the database.

## Reviewers and the access token

With `ACCESS_TOKEN` set, someone opening the workbench sees a token prompt. The token is kept for that
browser tab only, so a new tab or an incognito window asks again.

To save reviewers typing, share a link that carries the token:

```text
https://<your-service>.onrender.com/workbench/#token=<ACCESS_TOKEN>
```

Opening it unlocks that tab and removes the token from the address bar straight away. The part after
`#` is not sent to any server. Build the link in your own terminal so the token never goes through
chat: `echo "https://<host>/workbench/#token=$(grep '^ACCESS_TOKEN=' .env | cut -d= -f2-)"`.
A link with the token is a shared password: anyone who sees it has full access, including review and
submit actions. Share it only where the reviewers will see it, **never in the public repository or
README**, and change `ACCESS_TOKEN` on the host after the review period.
If the link must open with no prompt at all, leave `ACCESS_TOKEN` unset, but then anyone with the URL
can read claim data and trigger decisions and sandbox submissions.

## OCR differs slightly between Tesseract builds

The container uses Debian's Tesseract (5.5.0); a developer's Mac may have a different build. On one
bill the container read `3,400.00` as `3,400,00`. The bill parser now accepts a comma standing in
for the decimal point **only when the digits after it are `00`**, and the printed-total check still
has to reconcile. Any other misread amount still produces an unrecognised row and a `QUERY`, never a
guess. Expect occasional OCR variance on new documents; the engine's answer to doubt is to ask an
officer.
