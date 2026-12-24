# Architecture

## Principles

1. **Deterministic.** The decision is plain rule code over parsed evidence and the policy
   wording. The same inputs always produce the same output; there is no model in the loop.
2. **Evidence-traceable.** Every extracted value and every figure keeps `document_id`, filename,
   field, source snippet and policy clause. Clause text is quoted verbatim from the stored wording.
3. **Refer, don't guess.** Anything missing, unreadable, ambiguous or inconsistent becomes a
   `review_reason` and the decision `QUERY`. Unreadable values (dates, policy numbers) are recorded
   as invalid and never repaired by guessing; only look-alike characters in the *alphabetic prefix* of
   a policy number are normalised, and one-character OCR variance in a policy number or date of birth
   is recorded as a low-severity note.
4. **Nothing irreversible without a person.** Adjudication never contacts the core system's decision
   endpoint. Submission is a separate, explicit, idempotent step.
5. **Layered and testable.** Pure functions at the core (parser, extractors, evidence, engine,
   pipeline); a thin DB service around them; HTTP on the outside.

## System diagram

```mermaid
flowchart LR
  UP["Officer upload<br/>POST /api/v1/claims/{id}/documents"] --> ST["Validate and store file<br/>(type sniffed from bytes)"]
  HOOK["Evaluation hook<br/>POST /api/eval/claims"] --> DL["SSRF-safe download"] --> ST
  ST --> OCR["Text layer or Tesseract OCR"]
  OCR --> FLD["Classify and extract fields<br/>with source snippets"]
  OCR --> BILL["Bill parser and reconciliation"]
  FLD --> EVI["Cross-document evidence checks"]
  BILL --> EVI
  SOAP[("Core system SOAP<br/>GetPolicy")] --> MEM["Member checks"]
  EVI --> MEM
  EVI --> FLAG["Fraud and quality flags"]
  POL[("Policy wording and<br/>structured rules")] --> ENG
  MEM --> ENG["Adjudication engine<br/>rules verified against wording"]
  FLAG --> ENG
  ENG --> REC[("Adjudication record<br/>calculation, clauses, evidence,<br/>assumptions, audit log")]
  REC --> WB["Officer workbench<br/>review or override"]
  WB --> REC
  REC -- "explicit and idempotent" --> SUB["SubmitClaimDecision"] --> CORE[("Core system")]
```

## Modules (backend/app/services)

| Layer | Module | Responsibility |
|---|---|---|
| Ingest | `document_storage`, `download_service` | validate (type sniffed from bytes, size), store; SSRF-safe remote fetch |
| Read | `document_extractor`, `extraction_service` | text layer or Tesseract OCR with confidence |
| Parse | `bill_parser` | line items between the `Amount (Rs)` header and `TOTAL`, 18 categories, fuzzy labels, room header, reconciliation (tolerance < INR 1) |
| Parse | `document_fields` | classify document; per-type field extractors returning `{value, raw, valid, snippet}` |
| Check | `claim_evidence_service` | cross-document consistency: names, dates, ages, policy numbers, diagnosis, duplicates, missing documents |
| Check | `policy_validation_service` | documents vs the SOAP member record (plan, sum insured, DOB, name, sex) |
| Signals | `fraud_service` | bill fingerprint, duplicate-submission and OCR-quality flags |
| Rules | `policy_rules_service` | structured rules per product; bill-category -> policy-class mapping; verbatim clause text; rules-vs-wording verification |
| Decide | `adjudication_engine` | the calculation and decision (pure) |
| Compose | `adjudication_pipeline` | evidence + SOAP checks + flags + engine for one claim (pure) |
| Persist | `adjudication_service`, `claim_workflow` | DB orchestration, status machine, idempotent SOAP submit, officer review, audit log |
| Hook | `eval_service` | durable background jobs behind `/api/eval/claims` |
| Integrate | `soap_client` | Login / GetPolicy / SubmitClaimDecision / GetClaimStatus with session reuse and bounded retries |

## Engine order (backend/app/services/adjudication_engine.py)

```
gross bill
 - 5.1 non-payable items
 - 4.1/4.2 room above the daily limit: room paid at the limit; nursing, doctor visit, surgeon,
           anaesthetist and OT charges reduced by limit/rate (pharmacy, implants, consumables,
           diagnostics untouched)
 - 4.3 cataract cap per eye (after the deductions above)
 - 6.1 co-payment (after all deductions and sub-limits)
 - 1.3 ceiling at the remaining sum insured
 -> rounded to whole rupees (half up)
```

Rejections: 3.1 (initial 30-day wait) and 3.2 (24-month specific wait) on the wording's own terms;
no payable expenses after 5.1. Referrals (`QUERY`): evidence blockers, unknown room type, unmapped
bill rows, 1.1 not provable, synonyms of waiting-period conditions, possible 5.2 exclusions,
rules that disagree with the wording, missing member record.

## Data model

```mermaid
erDiagram
  CLAIMS ||--o{ CLAIM_DOCUMENTS : has
  CLAIM_DOCUMENTS ||--o| EXTRACTIONS : "OCR text and confidence"
  CLAIMS ||--o{ ADJUDICATIONS : "history, never overwritten"
  ADJUDICATIONS ||--o| ADJUDICATIONS : supersedes
  CLAIMS ||--o{ FRAUD_FLAGS : has
  CLAIMS ||--o{ AUDIT_LOGS : has
  CLAIMS ||--o{ PROCESSING_JOBS : "evaluation hook"
  POLICIES {
    string policy_number "product code"
    int version
    json rules "full_text and structured_rules"
  }
  CLAIMS {
    uuid id PK
    string claim_number UK
    string policy_number
    string status
    bool network_declared
  }
  ADJUDICATIONS {
    uuid id PK
    string decision "APPROVE PARTIAL REJECT QUERY"
    string source "engine or officer"
    decimal payable_amount
    json calculation
    json assumptions
    string soap_request_id UK
    string bill_fingerprint
  }
```

Additions in this milestone are listed below the diagram under "Data model (additions)".

## Data model (additions)

* `adjudications`: decision, status, source (`engine`/`officer`), calculation, rules applied,
  review reasons, assumptions, evidence, `engine_version`, bill fingerprint, `supersedes_id`
  (history is never overwritten), and the SOAP submission (`soap_request_id` unique, reference,
  status, response, time).
* `claims`: `network_declared`, `hospital_name`. `processing_jobs`: durable evaluation jobs.
* `audit_logs`: who did what, before/after, reason.

## Submission idempotency

`soap_request_id = "{claim_number}-{adjudication.id}"` is written **before** the call. If the call
times out or the process dies, retrying re-sends the same `RequestId`, which the core system answers
with the original result. A submission that already succeeded returns the stored result without
calling SOAP. After submission a claim can no longer be re-run or reviewed.

## Evaluation hook

`POST /api/eval/claims` -> `ProcessingJob(queued)` -> background task downloads (SSRF-safe), stores,
OCRs, adjudicates -> `completed | failed`. Jobs that were queued/running at shutdown are resumed on
start-up; a transient core-system failure is retried up to 3 times; resubmitting a claim id returns the
existing job (a failed job can be submitted again).

## Deployment and access

One container serves the API and the static workbench; it needs one PostgreSQL database and one
volume for claim files (see [DEPLOYMENT.md](DEPLOYMENT.md)). A single process runs the jobs, so it
is deployed as one instance.

* **Access gate.** A small HTTP middleware (`app/main.py`) requires `Authorization: Bearer <ACCESS_TOKEN>` on
  `/api/v1/*` (and `/api/eval/*` only when `PROTECT_EVAL=true`), compared in constant time.
  `/health`, `/docs` and the workbench's static files stay public; the workbench asks for the token
  and keeps it in `sessionStorage` only.
* **Bounded jobs.** At most `MAX_CONCURRENT_JOBS` evaluation jobs run at once; the rest wait as
  `queued`. A job backing off before a retry waits *outside* its slot.
* **Connections are released early.** The submit endpoint closes its database session before the
  background job starts. Found by running a burst of 20 submissions in the container: request
  sessions held for the life of their jobs used the whole 15-connection pool, jobs then waited for
  a connection inside the event loop, and the server stopped answering (even to `/health`-style
  requests). Both limits above exist because of that test, and each has a regression test.
* **Start-up** runs `alembic upgrade head` (additive) and loads any missing policy wording; if a
  needed PDF is absent it exits with one clear line instead of serving a claim engine with no rules.

## Known limits

* Access control is a single shared bearer token (`ACCESS_TOKEN`): no per-user accounts, roles or
  authorisation, and the officer name is self-declared. `/api/eval/*` is open unless `PROTECT_EVAL=true`.
* SOAP exposes no prior-utilisation figure; clause 1.3 uses claims known to this system.
* Day-care procedures (Annexure II) and claim timeliness (7.1) are not evaluated.
* Free-text medical judgement (e.g. whether a procedure is cosmetic) is not attempted: keyword hits go
  to an officer.
* The `/api/eval/claims` contract is inferred from the project handoff; see the README caveat.

## Trade-offs

| Choice | Gained | Given up |
|---|---|---|
| Rule code, no LLM in the decision | Same answer every time, every figure traceable to a clause | Free-text medical judgement is not attempted: keyword hits go to an officer |
| `QUERY` instead of guessing | Silent errors are rare; assumptions are visible | More claims need a human; indicative amounts are shown but not authorised |
| Regex field extraction over OCR text | Transparent, testable, cites the source text | Brittle to new layouts; mitigated by recording unreadable values as invalid |
| Conventions calibrated on the gold set (rounding, APPROVE label, one-night stay) | Matches the reference amounts | In-sample: not independent evidence of accuracy; each is a config switch |
| In-process background job plus a durable job table | No extra infrastructure; survives restarts | Single instance only; a queue (Celery/RQ) is the next step for scale |
| One shared SOAP session | Respects the session-call limit, fewer logins | A single point of retry/back-off logic |
| In-memory SQLite for tests, PostgreSQL in production | Fast, hermetic tests | Dialect differences; covered by the gold run on PostgreSQL |
| Static workbench, no build step | Tiny, auditable, strict CSP | Fewer UI niceties than a framework app |
| One shared access token instead of user accounts | Protects a public deployment with almost no moving parts | No individual identity or roles; the audit trail records a self-declared name |
