# Gold-set evaluation

Run through the production pipeline (OCR -> extraction -> SOAP lookup -> engine -> DB) on an isolated database; 60 claims processed, default APPROVE labelling. (Stored OCR text is reused when a claim was already processed in that database.)

| Metric | Result |
|---|---|
| Decision match (20 gold) | 20/20 |
| Payable amount exact | 20/20 |
| Payable amount within INR 1 | 20/20 |
| Calculation clauses exactly equal | 20/20 |
| Gold clauses all cited | 20/20 |
| Processing errors | 0 |

Decisions across all processed claims: approve 15, partial 26, query 12, reject 7.

## Gold-set claims

| Claim | Engine | Gold | Decision | Amount | Clauses |
|---|---|---|---|---|---|
| CLM001 | approve 51,300 5.1 | approve 51,300 5.1 | OK | OK | OK |
| CLM002 | partial 29,900 5.1 | partial 29,900 5.1 | OK | OK | OK |
| CLM003 | partial 83,767 4.1,4.2,5.1 | partial 83,767 4.1,4.2,5.1 | OK | OK | OK |
| CLM004 | approve 35,700 5.1 | approve 35,700 5.1 | OK | OK | OK |
| CLM005 | partial 33,733 4.1,4.2,5.1 | partial 33,733 4.1,4.2,5.1 | OK | OK | OK |
| CLM006 | approve 84,400 5.1 | approve 84,400 5.1 | OK | OK | OK |
| CLM007 | approve 83,900 5.1 | approve 83,900 5.1 | OK | OK | OK |
| CLM008 | query 43,743 4.1,4.2,5.1 | query 43,743 4.1,4.2,5.1 | OK | OK | OK |
| CLM009 | partial 100,080 5.1,6.1 | partial 100,080 5.1,6.1 | OK | OK | OK |
| CLM010 | partial 44,145 4.1,4.2,5.1 | partial 44,145 4.1,4.2,5.1 | OK | OK | OK |
| CLM011 | approve 114,500 5.1 | approve 114,500 5.1 | OK | OK | OK |
| CLM012 | partial 40,000 4.3,5.1 | partial 40,000 4.3,5.1 | OK | OK | OK |
| CLM013 | partial 24,000 4.3,5.1,6.1 | partial 24,000 4.3,5.1,6.1 | OK | OK | OK |
| CLM014 | partial 56,080 5.1,6.1 | partial 56,080 5.1,6.1 | OK | OK | OK |
| CLM015 | partial 59,845 4.1,4.2,5.1 | partial 59,845 4.1,4.2,5.1 | OK | OK | OK |
| CLM016 | query 40,000 4.1,4.2,4.3,5.1 | query 40,000 4.1,4.2,4.3,5.1 | OK | OK | OK |
| CLM017 | approve 131,400 5.1 | approve 131,400 5.1 | OK | OK | OK |
| CLM018 | partial 24,000 4.3,5.1,6.1 | partial 24,000 4.3,5.1,6.1 | OK | OK | OK |
| CLM019 | partial 33,522 4.1,4.2,5.1 | partial 33,522 4.1,4.2,5.1 | OK | OK | OK |
| CLM020 | partial 35,000 4.3,5.1 | partial 35,000 4.3,5.1 | OK | OK | OK |

## How to read these numbers

The gold set was used while building the engine, so this is an **in-sample** result, not an independent accuracy estimate. Four conventions were chosen or calibrated against it because the policy wording does not settle them:

1. **Per-line rounding.** Each proportionately reduced line is rounded half-up to a whole rupee before summing. CLM010 (44,145) and CLM015 (59,845) only match this way; exact arithmetic is off by INR 1. Switch: `EngineConfig.round_reduced_lines_to_rupee`.
2. **APPROVE vs PARTIAL label.** The assignment README (data/assignment/README.md) says approve means pay in full, yet gold labels some claims APPROVE when only clause 5.1 items (<= 5% of the bill) were removed. The engine does the same; `--strict-approve` (tolerance 0) relabels those PARTIAL (14/20 decisions, amounts unchanged). Switch: `EngineConfig.approve_deduction_tolerance_pct`.
3. **One-night stays.** Clause 1.1 needs 24 consecutive hours but the documents carry dates only. A stay that spans two dates with at least one room-day billed is accepted, with the assumption recorded; same-day stays go to QUERY because Annexure II (day-care list) is not in the supplied wordings. Switch: `EngineConfig.accept_billed_room_day_for_one_night_stay`.
4. **QUERY carries an indicative amount**, as the gold set does. It is flagged `indicative` and is not an authorisation to pay.

Other limits: the network flag has no payout effect (the wording attaches none); SOAP does not expose prior utilisation, so clause 1.3 uses sum insured less claims adjudicated in this system and says so; claim timeliness (7.1) is not evaluated because no submission date exists in the data.

Regression guard: `STARR_GOLD_EVAL_DATABASE_URL=... pytest backend/tests/test_gold_regression.py`.
