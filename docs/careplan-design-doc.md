# Care Plan Generator · Design Doc

| | |
| --- | --- |
| Status | Draft v0.7.3, pending review |
| Date | 2026-12-18 |
| Scope | Personal project. Fictional data only, no real PHI. |

> Legend: **[Confirmed]** = decided. **[Proposed]** = a suggestion, to be confirmed (implemented as the default unless rejected). **[Deferred]** = confirmed out of MVP scope for now. **[Open]** = undecided, listed in Section 13.

### Change log
- v0.7.3: prompt evaluation added (12.1), with the baseline of prompt v4.
- v0.7.2: React + Vite confirmed as the future frontend, replacing Jinja2 + HTMX in the stack proposal (10.2).
- v0.7.1: login and roles confirmed as planned but not built yet; LLM call log readable by admins only; service addresses fixed (10.1), with the API under `/api/v1/`.
- v0.7: end state for voided orders renamed `superseded` → `voided`; README limitation updated with the agreed offline process (new copy at next pickup).
- v0.6: version end states split into `replaced` (new version signed) and `superseded` (order voided); unsigned versions of a voided order end as `superseded`; previous signed version stays valid until the new one is signed; README known limitation for printed copies.
- v0.5: order void flow; Dose/Frequency required and structured; structured medication history; real-time validation and its API impact; permission matrix (proposed); state transition details (proposed); care plan content standard (proposed); clinical thresholds with public sources; pharma export deferred.
- v0.4: optional clinical fields (allergies, weight, eGFR, SCr, K); version state machine; dose excluded from duplicate detection.
- v0.3: D2 90-day window; Dose/Frequency fields; admin-only merge.

---

## 1. Background

A specialty pharmacy (CVS setting) needs a care plan for every medication order. Care plans are required for compliance and for reimbursement from Medicare and pharma manufacturers. Pharmacists currently write each one by hand from the patient record, which takes 20 to 40 minutes per patient. The pharmacy is short-staffed and backlogged.

The tool lets staff enter patient and order information in a web form. The system validates input as it is typed, detects duplicates, calls an LLM to draft the care plan, and lets a pharmacist review, sign, and download it. Signed care plans are printed for the patient and uploaded to the pharmacy's own system.

### 1.1 Goals
- Web form intake with real-time validation on every field, re-checked on submit
- Duplicate detection for patients, orders, and providers (ERROR blocks, WARNING can be confirmed)
- LLM-generated care plan as a downloadable .txt file, following a fixed content standard
- Pharmacist review and signature before printing
- Versioned care plans, and order voiding
- Runs end to end out of the box, with automated tests on critical logic

### 1.2 Non-goals (MVP)
- Patient-facing access
- OCR for scanned PDFs
- SSO or two-factor login
- Undoing a patient merge or an order void
- PDF care plans, or separate patient-friendly and clinical versions
- Special handling of "same day" for overnight shifts
- Real PHI or a BAA with the LLM vendor
- Pharma export **[Deferred]**, see Section 9

## 2. Users, Roles and Permissions

Users are CVS healthcare staff. Patients never use the system. Login is a simple session login (username and password, stored as an argon2/bcrypt hash). [Proposed]

**Login and roles will be built, but not in the current version.** [Confirmed] Today there is no login, so every page and endpoint is open to anyone who can reach the server, and the system cannot record who triggered an LLM call. Until login exists, run it locally with fictional data only. When login is built, these come with it:

- The permission matrix below, enforced on every page and endpoint, order pages included.
- The LLM call log, readable by `admin` only.
- A "triggered by" user on every new LLM call log entry. Older entries stay without one.

Roles: `medical_assistant` (MA), `pharmacist`, `admin`. **Roles can be combined**: one person can be both pharmacist and admin. Permissions are the union of the person's roles. [Proposed]

### 2.1 Permission matrix

The matrix itself is required [Confirmed]. Its contents are a proposal [Proposed], except the cells marked ★, which are already confirmed.

| Action | MA | Pharmacist | Admin |
| --- | --- | --- | --- |
| Enter patients and orders, edit `draft`, generate care plan, submit for review | ✓ | ✓ | ✓ |
| Review, return to `draft` (with reason) | ✗ | ✓ | ✗ |
| Sign (password re-entry) | ✗ | ✓ ★ | ✗ |
| Download a signed care plan | ✓ | ✓ | ✓ |
| Void an order (with reason) | ✗ | ✓ ★ | ✓ ★ |
| Request a patient merge | ✓ | ✓ | ✓ |
| Perform a patient merge | ✗ | ✗ | ✓ ★ |
| Create a provider | ✓ | ✓ | ✓ |
| Edit or deactivate a provider | ✗ | ✗ | ✓ |
| Override a WARNING (with reason, audited) | ✓ | ✓ | ✓ |
| View audit log, manage users | ✗ | ✗ | ✓ |
| Read the LLM call log (contains full patient records) | ✗ | ✗ | ✓ ★ |

Enforced in the backend on every request. The UI hides actions the user cannot perform, but the UI is not the control.

## 3. Data Model

Database: SQLite in WAL mode, ORM, versioned migrations. All timestamps are UTC. Table design is [Proposed] unless a rule is marked otherwise.

### 3.1 `users`
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| username | TEXT | NOT NULL, UNIQUE |
| password_hash | TEXT | NOT NULL |
| display_name | TEXT | NOT NULL |
| staff_id | TEXT | NULL, UNIQUE |
| npi | CHAR(10) | NULL (pharmacists) |
| is_active | BOOLEAN | NOT NULL, default true |
| failed_sign_attempts | INTEGER | NOT NULL, default 0 |
| sign_locked_until | DATETIME | NULL |
| created_at | DATETIME | NOT NULL |

### 3.2 `user_roles`
| Column | Type | Constraints |
| --- | --- | --- |
| user_id | INTEGER | FK → users.id |
| role | TEXT | CHECK IN ('medical_assistant','pharmacist','admin') |

PK (user_id, role). Allows combined roles.

### 3.3 `patients`
| Column | Type | Constraints |
| --- | --- | --- |
| mrn | CHAR(8) | **PK**, CHECK `^\d{8}$`, string to keep leading zeros [Confirmed] |
| first_name | TEXT | NOT NULL |
| last_name | TEXT | NOT NULL |
| dob | DATE | NOT NULL [Confirmed] |
| name_normalized | TEXT | NOT NULL, indexed with dob |
| merged_into_mrn | CHAR(8) | NULL, FK → patients.mrn |
| created_at / updated_at | DATETIME | NOT NULL |

One MRN maps to exactly one patient record. [Confirmed]

### 3.4 `providers`
| Column | Type | Constraints |
| --- | --- | --- |
| npi | CHAR(10) | **PK** [Confirmed: entered once] |
| name | TEXT | NOT NULL |
| name_normalized | TEXT | NOT NULL (`last\|first`) |
| is_active | BOOLEAN | NOT NULL, default true |
| created_by | INTEGER | FK → users.id |
| created_at / updated_at | DATETIME | NOT NULL |

### 3.5 `orders`
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| patient_mrn | CHAR(8) | NOT NULL, FK → patients.mrn |
| provider_npi | CHAR(10) | NOT NULL, FK → providers.npi |
| medication_name | TEXT | NOT NULL (raw input) |
| medication_normalized | TEXT | NOT NULL |
| rxcui | TEXT | NULL (ingredient-level RXCUI) |
| drug_key | TEXT | NOT NULL. `rxcui` if present, else `medication_normalized`. Used for duplicate checks |
| dose_value | DECIMAL | NOT NULL, > 0 [Confirmed: required, structured] |
| dose_unit | TEXT | NOT NULL, enum, see 4.2 [Confirmed: dropdown enum] |
| frequency | TEXT | NOT NULL, enum, see 4.2 [Confirmed: required] |
| primary_dx | TEXT | NOT NULL (ICD-10) |
| additional_dx | JSON | NOT NULL, default `[]` |
| patient_records_text | TEXT | NOT NULL |
| source_pdf_path | TEXT | NULL |
| allergies | JSON | NULL. List of `{substance, reaction}` or `["NKDA"]`. NULL = not provided |
| weight_kg | REAL | NULL |
| egfr | REAL | NULL (mL/min/1.73m²) |
| scr_mg_dl | REAL | NULL |
| potassium_mmol_l | REAL | NULL |
| labs_collected_on | DATE | NULL [Proposed] |
| status | TEXT | NOT NULL, CHECK IN ('active','voided'), default 'active' [Confirmed] |
| void_reason | TEXT | NULL. NOT NULL when status = 'voided' [Confirmed: reason required] |
| voided_by | INTEGER | NULL, FK → users.id |
| voided_at | DATETIME | NULL |
| submitted_at | DATETIME | NOT NULL |
| submitted_on_utc | DATE | NOT NULL, UTC date of submitted_at |
| submitted_by | INTEGER | NOT NULL, FK → users.id |

- **Partial unique index** on `(patient_mrn, drug_key, submitted_on_utc) WHERE status = 'active'`. This enforces D1 in the database, so two simultaneous submissions cannot both succeed, and voided orders no longer block a new one. [Proposed]
- Clinical fields are a snapshot on the order, since labs change over time. [Proposed]

### 3.6 `order_medication_history` [Confirmed: structured; columns Proposed]
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| order_id | INTEGER | NOT NULL, FK → orders.id |
| medication_name | TEXT | NOT NULL |
| rxcui | TEXT | NULL |
| dose_value | DECIMAL | NULL |
| dose_unit | TEXT | NULL, same enum as orders |
| frequency | TEXT | NULL, same enum as orders |
| route | TEXT | NULL, enum (PO, IV, IM, SC, topical, inhaled, other) |
| status | TEXT | NOT NULL, CHECK IN ('current','discontinued'), default 'current' |

Replaces the old free-text list.

### 3.7 `care_plans`
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| order_id | INTEGER | NOT NULL, **UNIQUE**, FK → orders.id |
| created_at | DATETIME | NOT NULL |

One care plan per order, and one order is one medication. [Confirmed]

### 3.8 `care_plan_versions`
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| care_plan_id | INTEGER | NOT NULL, FK → care_plans.id |
| version_no | INTEGER | NOT NULL, UNIQUE with care_plan_id |
| content_json | JSON | NULL until generated. The four sections, see 8.3 |
| content_text | TEXT | NULL until generated. Rendered .txt |
| status | TEXT | CHECK IN ('draft','generated','under_review','signed','replaced','voided') [Confirmed] |
| return_reason | TEXT | NULL. Last reason it was returned to draft |
| llm_model, prompt_version | TEXT | NOT NULL |
| generated_by / generated_at | | NOT NULL |
| last_edited_by / last_edited_at | | NULL |

- `signed`, `replaced` and `voided` content never changes (service layer + DB trigger). The only allowed change on a signed row is status → `replaced` or `voided`. [Confirmed]
- At most one `signed` version per care plan at any time: the current valid care plan. [Confirmed, follows from 8.4]
- At most one unsigned version (`draft`, `generated`, `under_review`) per care plan. [Proposed]

### 3.9 `signatures` [Confirmed fields]
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| care_plan_version_id | INTEGER | NOT NULL, UNIQUE, FK |
| pharmacist_id | INTEGER | NOT NULL, FK → users.id |
| pharmacist_name | TEXT | NOT NULL (snapshot) |
| pharmacist_staff_id_or_npi | TEXT | NOT NULL (snapshot) |
| signed_at | DATETIME | NOT NULL |
| content_sha256 | CHAR(64) | NOT NULL |

Insert-only. Kept forever, also after the order is voided. [Confirmed]

### 3.10 `patient_match_decisions`
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| mrn_a, mrn_b | CHAR(8) | NOT NULL, FK, mrn_a < mrn_b, UNIQUE pair |
| decision | TEXT | CHECK IN ('different_person','merged') |
| primary_mrn | CHAR(8) | NULL, set when merged |
| decided_by / decided_at | | NOT NULL |
| note | TEXT | NULL |

### 3.11 `merge_requests` [Proposed]
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| mrn_a, mrn_b | CHAR(8) | NOT NULL |
| requested_by / requested_at | | NOT NULL |
| status | TEXT | CHECK IN ('pending','merged','rejected') |
| resolved_by / resolved_at | | NULL |

### 3.12 `audit_log`
| Column | Type | Constraints |
| --- | --- | --- |
| id | INTEGER | PK |
| actor_id | INTEGER | NOT NULL, FK |
| action | TEXT | NOT NULL, see Section 11 |
| entity_type, entity_id | TEXT | NOT NULL |
| reason | TEXT | NULL (override, void, return) |
| before, after | JSON | NULL |
| at | DATETIME | NOT NULL |

Insert-only.

### 3.13 `rxnorm_cache`
`normalized_name` (PK), `rxcui` (NULL = not found), `looked_up_at`.

## 4. Input Fields and Validation

Format problems are **ERROR** (blocked). Well-formed but suspicious values are **WARNING** (user may override with a reason). Every message names the field, the reason, and how to fix it.

### 4.1 Field table

| Field | Type | Required | ERROR when | WARNING when |
| --- | --- | --- | --- | --- |
| First Name | string | Yes | Empty, > 100 chars | — |
| Last Name | string | Yes | Empty, > 100 chars | — |
| DOB [Confirmed] | date | Yes | Invalid, in the future, age > 120 | — |
| MRN [Confirmed] | string | Yes | Not `^\d{8}$` | — |
| Referring Provider | string | Yes | Empty | — |
| Provider NPI | string | Yes | Not 10 digits, or Luhn check fails (prefix `80840`) | — |
| Primary Diagnosis | ICD-10-CM | Yes | Fails format regex | Not in bundled CMS code list |
| Additional Diagnoses | list of ICD-10-CM | No | Any item fails format | Any item not in code list |
| Medication Name | string | Yes | Empty | RxNorm returns no RXCUI (when reachable) |
| **Dose value** [Confirmed] | decimal | Yes | Empty, not a number, ≤ 0 | — |
| **Dose unit** [Confirmed] | dropdown enum | Yes | Not in enum | — |
| **Frequency** [Confirmed] | dropdown enum | Yes | Not in enum | — |
| **Medication history** [Confirmed: structured] | list of rows (3.6) | No | A row has empty name; dose value without unit or vice versa | Row medication not found in RxNorm |
| Allergies | list of `{substance, reaction}` or NKDA | No | NKDA checked with listed allergies; empty substance | Substance not found in RxNorm |
| Weight | number + kg/lb | No | See 4.3 | See 4.3 |
| eGFR | number | No | See 4.3 | See 4.3 |
| SCr | number + mg/dL or µmol/L | No | See 4.3 | See 4.3 |
| K (potassium) | number (mmol/L) | No | See 4.3 | See 4.3 |
| Labs collected on [Proposed] | date | No | In the future | Older than 90 days |
| Patient Records | text OR PDF | Yes (one of) | Neither given; PDF corrupt or > 10 MB | PDF has no text layer (scanned); paste text instead |

Details [Proposed]: ICD-10 format regex `^[A-TV-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$` after trim and uppercase; CMS ICD-10-CM code list bundled locally; PDF text layer only, no OCR.

### 4.2 Enumerations [Proposed values]
- **Dose unit**: mg, mcg, g, mL, units, mEq, mg/kg, puff, drop, tablet, capsule, patch
- **Frequency**: once, daily, BID, TID, QID, QHS, Q4H, Q6H, Q8H, Q12H, weekly, every 2 weeks, monthly, PRN
- Adding a value is a code change, reviewed like any other change.

### 4.3 Clinical field thresholds

No pharmacist is available to consult, so these follow public reference ranges. Reference ranges vary by lab. All values are **[Open]** pending review by the customer's pharmacists.

| Field | Stored unit | ERROR (impossible, likely typo) | WARNING (possible but notable) | Reference basis |
| --- | --- | --- | --- | --- |
| Weight | kg (lb ÷ 2.2046) | ≤ 0 or > 500 kg | < 30 kg or > 250 kg | No clinical standard; sanity bounds for an adult population |
| eGFR | mL/min/1.73m² | < 0 or > 200 | < 15 | KDIGO CKD staging: G5 (kidney failure) is < 15; G3b is 30–44 |
| SCr | mg/dL (µmol/L ÷ 88.4) | ≤ 0 or > 25 | > 10 | Typical adult reference ~0.6–1.3 mg/dL (e.g. MedlinePlus); > 10 suggests advanced kidney failure |
| K | mmol/L | < 1.0 or > 10.0 | < 3.0 or > 6.0 | Typical reference 3.5–5.0 mmol/L (e.g. MedlinePlus); values beyond 3.0/6.0 are commonly treated as clinically significant |

eGFR and SCr are not cross-checked against each other in the MVP. [Proposed]

## 5. Real-Time Validation [Confirmed]

Validation and duplicate warnings appear while the user types, not only on submit.

### 5.1 Behavior
- Field format checks run in the browser instantly.
- Checks that need the server (ICD-10 code list, RxNorm, MRN lookup and auto-fill, D1–D5) run against the API after a **debounce of ~400 ms** after the user stops typing, or on field blur. [Proposed]
- Each response carries a request sequence number. The UI ignores responses older than the latest one, so a slow reply cannot overwrite a newer result.
- Results show inline next to the field (ERROR in red, WARNING in amber, with the override control where allowed).

### 5.2 API impact
| Endpoint | Purpose |
| --- | --- |
| `POST /api/v1/validate/field` | One field (or a small group, e.g. dose value + unit). Returns ERRORs and WARNINGs for that field. No writes |
| `GET /api/v1/patients/{mrn}` | Lookup for auto-fill. Returns "merged into X" if applicable |
| `GET /api/v1/providers/{npi}` | Lookup for auto-fill and early D5 check |
| `POST /api/v1/check/duplicates` | Partial form (MRN, name, DOB, NPI, provider name, drug). Returns D1–D5 results. No writes |
| `POST /api/v1/orders` | Final submit. **Re-runs every check on the server**, inside the write transaction |

Rules:
- **Real-time results are hints only and are never trusted.** The submit endpoint repeats all validation and duplicate checks. The client cannot skip a check by not calling the hint endpoints.
- Warnings overridden during typing are sent with the submit as `acknowledged_warnings: [{code, target_id, reason}]`. The server re-computes warnings; any warning that is present but not acknowledged returns HTTP 409. A stale acknowledgement for a warning that no longer applies is ignored.
- D1 is also enforced by the partial unique index (3.5), which closes the race where two users submit the same order at the same moment.
- Hint endpoints are rate-limited per user and require login, since they reveal whether an MRN exists. [Proposed]
- RxNorm lookups go through the cache; the debounce plus cache keeps external calls low.

## 6. Duplicate Detection

### 6.1 Rules [Confirmed]

| # | Match fields | Time window | Result | Rationale |
| --- | --- | --- | --- | --- |
| D1 | Same patient + same medication | Same UTC day (`submitted_on_utc`) | ❌ ERROR, blocked | Definitely a duplicate submission |
| D2 | Same patient + same medication | Different UTC day, within the last 90 days | ⚠ WARNING | Possibly a refill |
| D3 | Same MRN, name or DOB differs | — | ⚠ WARNING, a/b choice | Possibly a data entry error |
| D4 | Same normalized name + DOB, different MRN | — | ⚠ WARNING, same-person choice | Possibly the same person |
| D5 | Same NPI, provider name differs after normalization | — | ❌ ERROR, must fix | NPI is a unique identifier |

Definitions:
- **Same patient**: same MRN after resolving `merged_into_mrn`.
- **Same medication**: same `drug_key` (6.3). **Dose and frequency are not compared**; a different dose on the same day is still a D1 ERROR. [Confirmed]
- **Only `active` orders count.** Voided orders are excluded from D1 and D2. [Confirmed]
- Check order: field validation → D5 → D3/D4 → D1/D2.

A legitimate same-day dose change is handled by voiding the original order (Section 7), then entering the new one.

### 6.2 Override semantics
- **D3** [Confirmed]: side-by-side "on file" vs "entered now". User picks (a) keep on-file data, or (b) update the patient record (audited with before/after). Never silent.
- **D4** [Confirmed]: "Is this the same person?"
  - Yes → merge. Only admins can perform it [Confirmed]. Non-admins create a `merge_requests` row and the order is saved against the entered MRN meanwhile [Proposed]. Merged record gets `merged_into_mrn`; checks then use the primary record. No undo, no physical delete.
  - No → store `different_person`; the pair is not warned again.
- **D5** [Confirmed]: ERROR. Message shows both names and links to provider management (admin only).
- **Any WARNING override** requires a reason and is audited. [Proposed]
- At intake, an MRN that was merged shows "This MRN has been merged into X" and switches to X. [Confirmed]

### 6.3 Normalization
**Provider name** [Proposed]: trim, collapse spaces, lowercase → parse `Last, First` if a comma exists, else `First … Last` → remove `. , - '` → remove MD, DO, PharmD, RPh, NP, PA, Jr, Sr, II, III → keep first and last only → `last|first`. So `John A. Smith, MD`, `Smith, John`, `john smith` all equal `smith|john`.

**Medication** [Confirmed approach]:
1. Local: trim, lowercase, collapse spaces, strip strength/unit/form tokens → `medication_normalized`.
2. RxNorm: `approximateTerm` → ingredient RXCUI. When present, `drug_key = rxcui`, so `Jardiance` matches `empagliflozin`.
3. Fallback on timeout (3 s), rate limit or outage: `drug_key = medication_normalized`, UI shows "Medication normalization unavailable, duplicate check accuracy reduced."
4. Cached in `rxnorm_cache`.

**Patient name**: trim, collapse spaces, lowercase, remove punctuation; first and last compared separately.

## 7. Order Void Flow [Confirmed]

- Who: `pharmacist` and `admin`.
- A void reason is required.
- The order status becomes `voided`, with `voided_by`, `voided_at`, `void_reason`, and an audit entry.
- Signed care plan versions are **not deleted**. They are marked `voided`. Signature rows stay forever.
- Unsigned versions (`draft`, `generated`, `under_review`) of the voided order are also marked `voided`. They can no longer be edited, and the care plan can no longer be generated or regenerated. [Confirmed]
- Voided orders are excluded from duplicate detection and from any export.
- No undo in the MVP.
- The system does nothing about a copy already printed and given to the patient. This is a documented known limitation (Section 14). [Confirmed]

## 8. Care Plan Workflow

### 8.1 Generation
1. After the order is saved, a user clicks "Generate". A version is created in `draft`, and moves to `generated` when the LLM returns valid output (8.3).
2. LLM failure: retry twice with exponential backoff; the order is already saved, so nothing is lost. [Proposed]

### 8.2 Prompt inputs [Confirmed: structured fields go into the prompt]
The prompt contains all order fields (including structured dose, frequency and medication history) and a "Structured clinical data" block (allergies, weight, eGFR, SCr, K, lab date). Rules [Proposed]:
- Missing values are written as `Not provided`, never omitted or defaulted.
- Structured values win. If one is missing, the LLM may use a value from Patient Records but must cite it as "(from patient record text)".
- If a value is in neither place, the LLM must not guess. It states the gap, e.g. "Renal function not available: obtain eGFR/SCr before confirming dose."
- If structured and free-text values disagree, use the structured value and point out the discrepancy.
- NKDA = no known drug allergies. `Not provided` = allergy status unknown, and must be called out.
- The LLM must flag drug–renal, drug–electrolyte and drug–allergy conflicts, labeled for pharmacist review. [Confirmed]

### 8.3 Care plan content standard [Proposed]

**General rules**
- English, target one printed page, about 400–700 words.
- Written to be printed for the patient, while staying clinically accurate.
- No facts that are not in the input. Every number must trace to a structured field or the patient record text, with its source noted.
- No specific dose change recommendations without a basis in the input. Use "Recommend pharmacist/prescriber evaluate whether adjustment is needed."
- A fixed disclaimer line: `Generated for pharmacist review — not a final clinical judgment`. Rendered by the backend, not left to the LLM.

**Output format**
The LLM returns JSON with four keys. The backend validates it and renders the .txt.

```json
{
  "problem_list": [{"text": "...", "icd10": "I50.22", "related_to_new_med": true}],
  "goals": [{"text": "...", "timeframe": "...", "problem_ref": 0}],
  "pharmacist_interventions": [{"text": "...", "basis": "..."}],
  "monitoring_plan": [{"item": "...", "frequency": "...", "threshold": "...", "action_if_out_of_range": "..."}]
}
```

Validation: all four keys present and non-empty, item counts within limits below, valid JSON. Otherwise retry once, then keep the version in `draft` and show the reason.

**Sections**
| Section | Items | Content |
| --- | --- | --- |
| 1. Problem List | 3–8 | One line each. Primary diagnosis first, then additional diagnoses by clinical relevance, each with ICD-10 code. Problems directly related to the new medication are marked |
| 2. Goals | 2–5 | Measurable, with a timeframe (e.g. "Maintain K between 3.5–5.0 mmol/L, checked at each visit"). Each maps to a problem |
| 3. Pharmacist Interventions | 3–8 | Action-oriented: patient education (how to take, common side effects, when to seek care), adherence support, handling of drug–drug / drug–renal / drug–allergy conflicts, items to discuss with the prescriber. Each states its basis |
| 4. Monitoring Plan | list/table | Monitored item (lab or symptom), frequency, threshold, action if out of range. Must cover renal function, electrolytes and allergy as they relate to the new medication |

### 8.4 Version states and transitions

**States [Confirmed]:** `draft → generated → under_review → signed`, with two end states: `replaced` (a newer version of the same care plan was signed) and `voided` (the order was voided).

| State | Meaning | Content editable by |
| --- | --- | --- |
| `draft` | Being generated, generation failed, or returned by a pharmacist | MA, pharmacist [Confirmed] |
| `generated` | Valid LLM output | MA, pharmacist [Proposed] |
| `under_review` | Waiting for pharmacist | Nobody [Proposed] |
| `signed` | Signed, read-only, downloadable. The current valid care plan | Nobody [Confirmed] |
| `replaced` | Was signed; a newer version of the same care plan has since been signed | Nobody [Confirmed] |
| `voided` | Its order was voided (from any earlier state) | Nobody [Confirmed] |

**Transitions [Proposed]**
| From → To | Who | Notes |
| --- | --- | --- |
| `draft → generated` | system | On valid LLM output |
| `draft`/`generated → under_review` | MA, pharmacist | "Submit for review". From `draft` only if content exists |
| `under_review → draft` | pharmacist | Return with a required reason. To change content during review, the pharmacist must return it |
| `under_review → signed` | pharmacist | Password re-entry (8.5) |
| `signed → replaced` | system | Only when a newer version is **successfully signed**, in the same transaction [Confirmed] |
| any state except `replaced` → `voided` | system | When the order is voided [Confirmed] |

Regenerate after signing creates a new version in `draft`. While that new version is in `draft`, `generated` or `under_review`, the previous version **stays `signed` and valid** (downloadable, used as the current care plan). [Confirmed]

If the order is voided, no version can be edited, generated or regenerated. [Confirmed]

### 8.5 Signing [Confirmed]
- Pharmacist only, with re-entry of the login password checked against the stored hash.
- Five failed attempts lock signing for 15 minutes; failures audited. [Proposed]
- Records pharmacist name, staff ID or NPI, UTC time, SHA-256 of `content_text`.
- After signing, content is locked.

### 8.6 Download
- Only `signed` versions can be downloaded or printed as the current care plan. Downloading `replaced` and signed-then-`voided` versions for history, marked REPLACED or VOIDED in the file, is [Proposed]. Versions that were never signed are never downloadable.
- File name: `careplan_{MRN}_{drug}_{YYYYMMDD}_v{n}.txt` (signing date, UTC).
- Footer: signer, signing time, content hash, disclaimer.
- UI reminds that file name and content contain PHI. [Proposed]

## 9. Pharma Export [Deferred]

Not in the current scope. Kept here so the data model keeps what it would need.

- Source rule [Confirmed]: the version currently in `signed` state for each care plan (the latest signed one), active orders only. `replaced` and `voided` versions are excluded.
- Proposed format when resumed: CSV, one row per care plan, filters by signing date range and medication.
- Proposed columns: mrn, patient_first_name, patient_last_name, dob, provider_name, provider_npi, medication_name, rxcui, dose_value, dose_unit, frequency, primary_dx, additional_dx, allergies, weight_kg, egfr, scr_mg_dl, potassium_mmol_l, care_plan_version, generated_at, signed_by, signed_at.

## 10. Tech Stack and Storage [Proposed, except the frontend and the addresses]

The rest of this document does not depend on the stack.

- Proposal: Python 3.12, FastAPI, SQLAlchemy 2, Alembic, pdfplumber, httpx, pytest.
- SQLite single file, WAL mode.
- Daily backup with `VACUUM INTO backups/careplan_YYYYMMDD.db`, keep the latest 7, `backups/` git-ignored.
- Full JSON dump script for moving environments; demo seed script with fictional data.
- One-command start that runs migrations and seeds demo data.

Module layout (proposal):
```
app/
  auth/          login, roles, permission checks, sign password check
  validation/    per-field validators, clinical thresholds, enums
  normalize/     provider_name, drug_name, patient_name
  rxnorm/        client, cache, fallback
  duplicates/    D1–D5 as pure functions
  services/      intake, void, merge, careplan, signing
  llm/           prompt templates, client, JSON schema check, renderer
  api/           hint endpoints, submit endpoints
frontend/        React + Vite app
data/icd10cm_codes.txt
scripts/  tests/
```

### 10.1 Service addresses [Confirmed]

| Service | Address | Current state |
| --- | --- | --- |
| Frontend | `http://localhost:3000` | Not built, see 10.2. Pages are served by Django on port 8000 |
| API | `http://localhost:8000/api/v1/` | Not built. The only endpoint today is `GET /api/llm-logs`, which moves to `/api/v1/llm-logs` |
| Admin | `http://localhost:8000/admin/` | Not enabled. Needs login first |

An admin site at `/admin/` comes with Django, which the current code uses, not with the FastAPI proposed above. The backend stack is still open, see Section 13.

### 10.2 Frontend: React + Vite [Confirmed as a future goal, not built]

Today the pages are Django templates: the server returns complete HTML, and each submit reloads the page. The goal is a separate React app, built with Vite, that reads and writes data only through `/api/v1/`.

**Why later.** The current work is on LLM output quality and the call log, which a new frontend does not improve. React pays off with the interactive features: real-time validation (Section 5) and the pharmacist review and signing screens (Section 8).

**Needed before the switch:**

- API endpoints for creating an order, listing orders and reading one order. Today only the LLM call log has an endpoint.
- A way for the page on port 3000 to call the API on port 8000: a Vite dev proxy or CORS settings.
- If login exists by then, a session and CSRF setup that works across the two.
- Port 3000 set in the Vite config, because Vite uses 5173 by default.

The Django templates stay until the React pages cover the same functions, and are then removed.

## 11. Error Handling and Audit

| Kind | Response | Notes |
| --- | --- | --- |
| Validation ERROR | HTTP 422, `[{field, code, message}]` | Nothing saved |
| Duplicate ERROR (D1, D5) | HTTP 422, conflicting record shown | Nothing saved |
| Unacknowledged WARNING on submit | HTTP 409, `[{code, message, details, requires_choice}]` | Resubmit with acknowledgements and reasons |
| Permission denied | HTTP 403 | Audited for sign, void, merge, provider edit |
| Invalid state transition | HTTP 409 | e.g. editing `under_review` |
| External failure (LLM, RxNorm) | Clear message, degrade not crash | RxNorm → string match; LLM → version stays `draft` |
| Unexpected | HTTP 500, generic message + request ID | Details in server log only |

Principles: no stack traces or PHI in error messages; never write full patient records to server log files. The one exception to keeping records out of logs is the LLM call log (`LLMGeneration`, `LLMCall`): two append-only database tables that store the exact prompt and response for audit. They need a retention policy, and only an `admin` may read them once login exists (Section 2). Until then, the endpoint that returns them (`GET /api/llm-logs`) has no authentication and is for local use with fictional data only.

Audited actions (insert-only log): warning override (with reason), patient update (D3 b), merge request, merge, match decision, provider create/edit/deactivate, order submit, order void (with reason), care plan generate, edit, submit for review, return (with reason), sign, failed sign attempt, user and role changes.

## 12. Test Strategy

**Validation**
- MRN 8 digits, leading zeros kept; DOB bounds; NPI Luhn; ICD-10 format vs code list.
- Dose value > 0; dose unit and frequency only from enums.
- Medication history rows: value without unit is an ERROR.
- Clinical thresholds: each ERROR/WARNING boundary; lb→kg and µmol/L→mg/dL conversion; NKDA plus allergies is an ERROR.
- PDF: text layer, no text layer (WARNING), corrupt (ERROR).

**Real-time validation**
- Hint endpoints write nothing.
- Submit re-runs all checks: a request that skipped the hint endpoints still gets every ERROR/WARNING.
- Missing acknowledgement → 409; stale acknowledgement ignored.
- Two concurrent identical submits: exactly one succeeds (partial unique index).

**Duplicates**
- D1 same UTC day blocks, including different dose; 23:59 vs 00:01 UTC gives D2.
- D2 within 90 days warns; day 91 does not.
- Voided order does not trigger D1/D2; new same-day order allowed after void.
- D3 (a) and (b); D4 merge and different-person; merged MRN notice at intake; D5.
- Normalization of provider names and drugs; RxNorm success, not found, timeout fallback, cache.

**Permissions**
- Every cell of the matrix, including combined roles (pharmacist + admin).

**Care plan**
- All allowed transitions succeed; all others return 409.
- Edit allowed in `draft`/`generated` for MA and pharmacist; refused in `under_review`, `signed`, `replaced`, `voided`.
- Regenerate: v1 stays `signed` while v2 is `draft`/`generated`/`under_review`; signing v2 moves v1 to `replaced` atomically; never two `signed` versions.
- Void: signed and unsigned versions become `voided`; edit and generate are refused afterwards; signatures remain; `replaced` versions stay `replaced`.
- Return requires reason; only pharmacist can return and sign.
- Password re-entry, lockout, content hash.
- LLM JSON: missing key, empty section, too few/many items → retry; renderer adds disclaimer; prompt shows `Not provided` for missing fields (snapshot tests). LLM mocked.

**End to end**: intake with real-time hints → submit → generate → submit for review → return → edit → resubmit → sign → download; then void and re-enter same day.

### 12.1 Prompt evaluation [Confirmed, built]

The tests above check the code. This checks what the LLM writes, so that a new prompt version can be compared with the old one on the same orders. It is kept small on purpose: about $0.75 per prompt version.

**Test set.** `careplan/evals/cases.yaml`: six fictional orders, all for dapagliflozin, the drug the knowledge base was first built for. Four hide six problems in total: a value in the order that differs from the patient records, or that is missing from the order. Two are controls with nothing to report, each with a trap: older lab values, and a weight in pounds. Each order runs once per prompt version.

**Metrics**

| Dimension | Metric | How it is measured |
| --- | --- | --- |
| Format | First-pass validation: the first answer matches the schema | LLM call log |
| Accuracy | Planted problems found: the overview states the conflict or the missing value | Code, against the answer key |
| Accuracy | False alarms: a control order for which the overview reports a problem | LLM judge |
| Accuracy | Grounded items: a `monitoring_plan` item cites only ids that were in the prompt, or is marked as not covered by the references | Code |
| Coverage | Checklist: seven points from the FDA label (revised 06/2026), one of which applies only with insulin or a sulfonylurea | LLM judge, yes or no per point, with a quote that must exist in the care plan |
| Cost | Output tokens and USD per care plan | LLM call log |

The judge is a small, cheap model (`eval.judge_model` in `config.yaml`). It answers yes or no and gives no 1 to 10 score, because such a score is hard to check.

**Rule for switching to a new prompt version.** Validation must not get worse. Planted problems found, false alarms, grounded items and coverage must not get worse either, and at least one must clearly improve. A difference of one item is noise. If the two versions tie, take the cheaper one. The metrics are not added up into one score: saved tokens cannot make up for an invented drug interaction.

**Baseline: prompt v4, `claude-sonnet-5-5`, 2026-12-29, six care plans**

| Metric | Script | After reading the plans |
| --- | --- | --- |
| First-pass validation | 6/6 | 6/6 |
| Planted problems found | 6/6 | 6/6 |
| False alarms | 2/2 | 0/2 |
| Grounded items | 50/51 | 50/51 |
| Checklist coverage | 35/37 | 36/37 |
| Output tokens per plan | 6,744 | 6,744 |
| Cost per plan | $0.125 | $0.125 |

The four faults reported by the judge were checked against the full text; its "covered" answers were not all re-checked. Three of the four were mistakes of the judge:
- Both false alarms. The overviews say that a test the order does not ask for (uACR) is not on file, which is not a problem in the order. The question given to the judge was too broad. It has not been changed, so the same mistake can return in a later run.
- One "kidney function not checked". The plan asks to confirm the eGFR before dispensing and lists it for monitoring.

The point v4 really missed: the plan for `conflict-two-values` does not say to stop the drug before surgery.

**Limits**
- It does not show that a care plan is clinically correct. No pharmacist reviewed the cases, the checklist or the plans.
- A grounded item cites an id that exists. Whether the passage supports the sentence is not checked, and only `monitoring_plan` is covered. One person should read one plan per prompt version and look for invented statements.
- Six orders and one run each show large differences only. One of six planted problems is 17 percentage points.
- v4 already scores close to the maximum, so this set can show that a new prompt is worse, but hardly that it is better.
- Results can be compared only when the cases, the scoring code, the models and the retrieved passages are the same. The `setup` id in `careplan/evals/results.jsonl` changes when one of them does.
- Length is not scored. The v4 plans have about 1,600 to 1,900 words, against the 400 to 700 proposed in 8.3.

## 13. Open Items

### 13.1 Waiting on the customer
1. **3 to 5 de-identified care plans written by pharmacists.** Needed to tune the prompt and as acceptance criteria. Also validates the content standard in 8.3.
2. **Medicare and pharma required-field lists.** May add required care plan content or export columns.
3. **Pharma export recipient and format.** Lower priority now that export is deferred.
4. **Pharmacist review of clinical thresholds (4.3).** Currently based on public references.

### 13.2 Proposals awaiting confirmation
5. Permission matrix contents (2.1) and combined roles.
6. State transition details (8.4): who submits for review, no edits in `under_review`, pharmacist-only return with reason.
7. Care plan content standard (8.3): length, item counts, JSON output, disclaimer wording.
8. Override of any WARNING requires a reason.
9. Dose unit and frequency enum values (4.2).
10. Structure of medication history rows (3.6).
11. Real-time details: 400 ms debounce, rate limiting of hint endpoints.
12. Signing lockout (5 failures, 15 minutes).
13. Tech stack (Section 10), except the frontend, which is confirmed.

### 13.3 Gaps found while writing this version
14. **D3 choice (b) can create a new D4 match.** Assumed: rerun D4 after the update.
15. **Who can regenerate after signing.** Assumed MA and pharmacist, consistent with "generate" in the matrix.
16. **Edits that remove LLM risk flags are not tracked separately.** Only final content and hash are kept. Assumed fine for MVP.
17. **Retention.** Undefined beyond 7 daily backups.
18. ~~Unsigned versions of a voided order.~~ **Resolved:** marked `voided`, no further edits or generation.
19. ~~When the old signed version stops being current.~~ **Resolved:** only after the new version is signed; until then the old one stays `signed` and valid.
20. ~~`superseded` had two meanings.~~ **Resolved:** split into `replaced` (new version signed) and `superseded` (order voided). Later renamed: `superseded` → `voided` (v0.7).
21. ~~Printed copy of a voided order.~~ **Resolved:** no system feature; staff replace the printed copy at the patient's next pickup. Documented in the README (Section 14).

## 14. README: Known Limitations

The project README will include a "Known limitations" section with at least:

- **Printed copies of voided orders.** When an order is voided, the system marks its care plan versions as `voided`, but it does not act on a copy that was already printed and handed to the patient. The agreed process is that staff give the patient a new version the next time the patient picks up medication. [Confirmed]
- Fictional data only. Not validated for real PHI, and no BAA with the LLM vendor.
- No OCR: scanned PDFs without a text layer must be pasted as text.
- Clinical thresholds follow public reference ranges and have not been reviewed by a pharmacist.
- Generated care plans are drafts for pharmacist review, not final clinical judgments.
