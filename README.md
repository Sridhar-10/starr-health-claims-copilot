# Starr Health Claims Copilot

Health-insurance claims processing: claim documents go in, a **deterministic, explainable
decision** (`APPROVE` / `PARTIAL` / `REJECT` / `QUERY`) with a payable amount comes out, and a
claims officer reviews and submits it to the core system.

* No language model is involved in extraction or in the decision. Every figure is computed by
  rule code from the policy wording, and every figure cites the **document, field, source text and
  policy clause** it came from.
* Missing, ambiguous or inconsistent evidence produces `QUERY` (review required), never an
  invented assumption. Assumptions that *were* necessary are listed on the decision.
* Nothing is sent to the core (SOAP) system until an officer explicitly submits, and the
  submission is idempotent.

## How a claim flows

```
upload / download  ->  OCR or text layer  ->  classify + extract fields (with sources)
   -> bill parsing + reconciliation  ->  cross-document and SOAP member checks
   -> fraud / quality flags          ->  adjudication engine (clauses 1.1, 1.3, 3.x, 4.x, 5.x, 6.1)
   -> stored decision + audit trail  ->  officer review (optional)  ->  explicit SOAP submit
```

Claim status: `received -> processing -> adjudicated | review_required -> submitted` (terminal);
`failed` can be retried. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

Requires Python 3.12, PostgreSQL 16 (Docker Compose file included), the **Tesseract** binary and
**libmagic** (`brew install tesseract libmagic` on macOS, `apt install tesseract-ocr libmagic1` on
Debian/Ubuntu). Node 18+ is optional (only for the workbench UI test).

```bash
cp .env.example .env              # then edit: database + SOAP credentials. Never commit .env.
docker compose up -d postgres     # or point DATABASE_URL at your own PostgreSQL

cd backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

alembic upgrade head              # additive migrations; never drops data
python scripts/ingest_policies.py # loads the three policy wordings (idempotent)

uvicorn app.main:app --reload     # API docs: /docs   Officer workbench: /workbench/
```

> **Everything in Docker (API + workbench + database):** see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
> (`docker compose -f docker-compose.deploy.yml up -d --build`).

> `docker-compose.yml` reads the database password from `DB_PASSWORD` in `.env` (it must match the
> password in `DATABASE_URL`) and publishes Postgres on localhost only.

The policy PDFs and sample claims are expected in `data/assignment/` (git-ignored).

## Feature status

| Area | Status |
|---|---|
| Upload and OCR / text extraction, field extraction with source text | Done |
| Bill parsing and reconciliation, cross-document and SOAP member checks | Done |
| Fraud and quality flags (duplicate bills, inconsistencies, OCR quality) | Done: rule based, no ML |
| Deterministic adjudication engine, clause citations, assumptions | Done: 20/20 on the gold set, **in-sample** |
| Officer review, audit trail, idempotent SOAP submission | Done |
| Evaluation hook `POST /api/eval/claims` and status polling | Done: request/response contract **unverified** against the brief |
| Officer workbench (`/workbench/`) | Done |
| Access control | One shared bearer token (`ACCESS_TOKEN`) gates the officer API and workbench data; **no per-user accounts or roles** |
| Docker image and deployment guide | Done, verified locally in Docker; **not yet deployed to a host** ([docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)) |
| Annexure II day-care procedures, claim timeliness (clause 7.1) | Not done (list / submission date not in the data) |
| Evaluation on claims the engine was not tuned on | Not done |

## Test logins

There are no user accounts. If `ACCESS_TOKEN` is set, `/api/v1/*` needs
`Authorization: Bearer <token>` and the workbench shows a token prompt; reviewers are given the
token privately (it is never in this repository). A link ending in `/workbench/#token=<token>` unlocks
the tab it is opened in and removes the token from the address bar. If it is unset the API is open, which is fine
locally and **not** on a public host. The officer name typed into the workbench is self-declared
and only recorded in the audit trail. SOAP sandbox credentials are supplied through `.env`
(never committed).

## Configuration

All settings are environment variables (or `.env` in the project root). See
[.env.example](.env.example). To run the container on a host, see
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | PostgreSQL URL | required |
| `SOAP_BASE_URL`, `SOAP_USERNAME`, `SOAP_PASSWORD` | core-system SOAP service | required |
| `STORAGE_DIR` | where claim files are written (contain personal data) | `<project>/storage/claims` |
| `ACCESS_TOKEN` | shared bearer token for `/api/v1/*` (required on any public host) | unset (open) |
| `PROTECT_EVAL` | also require the token on `/api/eval/*` | `false` |
| `MAX_CONCURRENT_JOBS` | evaluation jobs processed at once (the rest stay `queued`) | `3` |
| `POLICY_DIR` | folder with the three wording PDFs, read at container start-up | `/app/backend/policies` |
| `ALLOW_PRIVATE_DOWNLOADS` | allow `http://localhost` style download URLs (**local testing only**) | `false` |
| `MAX_DOWNLOAD_BYTES`, `DOWNLOAD_TIMEOUT_SECONDS` | remote download limits | 10 MiB, 20 s |

## API

Interactive docs at `/docs`. Base path `/api/v1` unless noted.

| Endpoint | Purpose |
|---|---|
| `POST /claims`, `GET /claims`, `GET /claims/{id}` | claim records |
| `POST /claims/{id}/documents`, `GET /claims/{id}/documents` | upload (PDF/JPG/PNG, 10 MB, type sniffed from the bytes) |
| `POST /claims/{id}/adjudicate` | run (or re-run) the engine; does **not** contact the core system's decision endpoint |
| `GET /claims/{id}/adjudication`, `/adjudications` | latest decision / full history (each row supersedes the last) |
| `GET /claims/{id}/evidence` | documents, extracted fields with sources, bill reconciliation, consistency checks |
| `GET /claims/{id}/fraud-flags`, `/audit-log` | signals and the audit trail |
| `POST /claims/{id}/review` | officer resolves a `QUERY` or overrides a decision (new row, audit-logged) |
| `POST /claims/{id}/submit` | send the current decision to SOAP, exactly once (stable `RequestId`) |
| `POST /api/eval/claims`, `GET /api/eval/claims/{claim_id}` | evaluation hook (below) |

### Evaluation hook

`POST /api/eval/claims` takes `claim_id`, `policy_number`, `file_urls` (1-20 URLs) and optional
`network` (bool). It answers `202` immediately and processes in the background as a durable
`ProcessingJob` (resumed after a restart). Poll `GET /api/eval/claims/{claim_id}` for
`status` (`queued | processing | completed | failed`) and, when completed: `decision` (lower-case,
like the gold set), `payable_amount`, `reason`, `policy_clauses`, `extracted_fields` with
`extracted_field_sources`, `fraud_flags`, `review_reasons`, `assumptions`.

Downloads are SSRF-safe: http(s) only, no credentials in URLs, every resolved address must be public,
the connection is pinned to the validated address, redirects are re-validated, size/time limits,
bounded retries. The hook **never submits to SOAP**. URLs (which may carry signed tokens) are never
echoed back or logged unredacted.

> **Contract caveat.** The original assignment brief was not in the repository, and
> `data/assignment/README.md` only refers to "the URL in the brief". Field names follow the
> project handoff; the URL list also accepts the aliases `files`, `documents` and `urls`. If the
> brief differs, adjust [backend/app/schemas/eval.py](backend/app/schemas/eval.py) and
> [backend/app/api/eval.py](backend/app/api/eval.py).

## Officer workbench

Static files in [frontend/](frontend/), served at `/workbench/` (no build step, no external
requests, strict Content-Security-Policy, all server text rendered as text). Claim list and status,
decision with the reasons it needs review and the assumptions made, step-by-step calculation,
policy clauses with verbatim wording, extracted fields with their source text, bill
reconciliation, flags, audit trail, officer review, and submit (with a confirmation that spells out
decision and amount).

> **Access control is one shared token, not user accounts.** With `ACCESS_TOKEN` set the officer API
> and the workbench's data need it; the officer name typed into the workbench is self-declared and
> only recorded in the audit trail. There are no per-officer identities or roles, so the audit trail
> shows who someone *said* they were. `/api/eval/*` stays open unless `PROTECT_EVAL=true`.

## Tests

```bash
cd backend
pytest                               # ~350 tests, a few seconds, no network, no real database
```

Unit and integration tests run against in-memory SQLite with mocked HTTP and a fake SOAP client;
settings are forced to inert values so a developer's `.env` can never leak in. The UI test runs the
workbench under Node when it is installed.

Opt-in regression guard over the supplied gold set (full OCR pipeline, ~90 s cold):

```bash
python scripts/eval_db.py create          # isolated database `starr_claims_eval` (never the main one)
export DATABASE_URL=<url of starr_claims_eval>
alembic upgrade head
STARR_GOLD_EVAL_DATABASE_URL=$DATABASE_URL pytest tests/test_gold_regression.py
# or run the harness directly (writes docs/EVALUATION.md):
STORAGE_DIR=../storage/eval_claims python scripts/run_gold_eval.py [--soap-cache policies.json] [--strict-approve]
```

The harness refuses any database whose name does not end in `_eval` or `_test`, never submits to
SOAP, and writes claim ids and amounts only (no patient names). The files named `backend/test_*.py`
at the top of `backend/` are older manual scripts that talk to the live database/SOAP; they are not
part of the test suite (`pytest.ini` collects `backend/tests/` only).

**Reading the evaluation:** 20/20 on the gold set is an **in-sample** result: four conventions
below were calibrated on those same claims. See [docs/EVALUATION.md](docs/EVALUATION.md).

## Engine behaviour you should know about

Order of application: exclusions (5.1) -> room-rent limit and proportionate deduction (4.1/4.2) ->
cataract sub-limit per eye (4.3) -> co-payment (6.1) -> sum-insured ceiling (1.3) -> rounding.
Waiting periods (3.1, 3.2) reject; the 24-hour rule (1.1) is checked. The structured rules are
re-verified against the wording text at run time; a mismatch sends the claim to `QUERY`.

Judgement calls the wording does not settle (each is a switch on `EngineConfig` and is reported on
the decision):

1. **Per-line rounding**: each proportionately reduced line is rounded half-up to a rupee before
   summing (inferred from the gold amounts CLM010 and CLM015).
2. **`APPROVE` vs `PARTIAL`**: the assignment README says approve means "pay in full", but the gold set
   labels claims `APPROVE` when only clause-5.1 items (up to 5% of the bill) were removed. Same here; the
   tolerance is configurable (0 = strict, which turns 6 of the 20 gold labels into `PARTIAL`).
3. **One-night stays**: the documents carry dates, not times. A stay across two dates with a room-day
   billed is accepted for clause 1.1 with a recorded assumption; same-day stays go to `QUERY` because
   Annexure II (day-care list) is not in the supplied wordings.
4. **`QUERY` carries an indicative payable amount** (as the gold set does). It is marked `indicative` and
   is not an authorisation to pay. If an officer submits a `QUERY`, that is what the core system receives.
5. Cataract with no stated laterality: the per-eye cap is applied once, with an assumption.
6. **Sum insured balance**: SOAP does not expose prior utilisation, so clause 1.3 uses the sum insured
   less claims adjudicated in this system, and says so on every decision.
7. The **network flag** is stored and shown but changes no amount (the wording attaches no consequence).
   Claim **timeliness (7.1)** is not evaluated: the data has no submission date.
8. A bill submitted again on another claim (same bill number, total and lines) is flagged, and the
   later claim is held for review.

## Data protection

* `.env`, `data/` and `storage/` are git-ignored: never commit credentials, claim documents or
  patient data. Logs and API errors carry ids and codes, not document text; download URLs are redacted.
* Migration upgrades only add (tables, columns, indexes); `drop_*` calls appear only in `downgrade()`. The application itself never drops or resets tables.
* SOAP submissions may create sandbox records. Submit only decisions you intend to be recorded.

## Repository layout

```
backend/app/api         HTTP routers (claims, adjudication, eval)
backend/app/services    bill parser, field extractors, evidence, engine, pipeline, SOAP client, downloader
backend/app/models      SQLAlchemy models        backend/migrations   Alembic
backend/scripts         eval_db.py, ingest_policies.py, run_gold_eval.py
backend/tests           pytest suite             frontend/            officer workbench
docs/                   ARCHITECTURE.md, EVALUATION.md
```

## AI usage log

AI assistance was used heavily and is recorded here.

* **Tool:** Claude Code (Anthropic's coding agent, run inside VS Code), model Claude Sonnet 5.5.
* **Owner's role:** supplied the requirements (handoff document, policy wordings, sample claims and
  gold set) and decides what is committed and submitted. *(Owner: edit this line to describe exactly what
  you did yourself.)*
* **What the AI wrote in the adjudication milestone:** the bill parser and field extractors, the evidence
  and fraud layers, the engine, the DB services, SOAP orchestration, the SSRF-safe downloader, the
  evaluation hook, the officer workbench, the test suite, the gold-set harness and these docs.
* **How its output was checked:** 354 automated tests whose expected figures are hand-calculated from the
  wording; deliberately breaking safety-critical code to confirm the tests fail; a full run through the
  real pipeline on an isolated database; a live end-to-end run of the hook; a scan of the committable
  files for the real credential values.
* **Mistakes the checking caught (examples):** the first gold run scored 12/20 because anaesthetist fees
  were not recognised as covered (coverage is clause 2.1 plus the expenses clause 4.2 names); a
  re-submitted bill escaped duplicate detection because OCR changed a paise digit; duplicate flag rows were
  found by inspecting the stored data; a size-limit test passed without exercising the limit; an
  unbalanced bracket in the workbench script was caught by a syntax check. Running the real container
  caught three more: a burst of 20 submissions froze the server (my first fix, a cap on concurrent jobs,
  was not enough: the request sessions were still pinning the connection pool, found by checking the
  database's open connections), one bill amount OCR'd differently on Linux (`3,400,00`), and a start-up
  that crashed with a raw traceback when the policy PDFs were absent.
* **Not delegated:** nothing is committed, pushed, submitted to the core system or deployed without the
  owner's approval.
