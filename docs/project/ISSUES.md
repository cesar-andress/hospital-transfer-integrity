# Issue backlog

One section per GitHub issue. Assign after the collaborators accept the invite.

Labels: `track:saas`, `track:api`, `track:joint`, `boundary`, `mvp`, `ambitious`.

Daniel's issues (D1 to D8, CI-S): [`DANIEL_SCOPE.md`](DANIEL_SCOPE.md) (R01–R26).  
Alessa's issues (A1 to A7, CI-A): [`ALESSA_SCOPE.md`](ALESSA_SCOPE.md) (M0–M5 + proposal).  
MVP acceptance criteria below are binding: what is listed under an MVP issue is required.  
Day-one commands: [`../GETTING_STARTED.md`](../GETTING_STARTED.md).

## Milestone: MVP (due 2026-12-31)

### MVP gate (applies to every issue below)

The MVP is delivered when, from a **clean clone**, one command brings up both services and proves end to end that a file uploaded through the SaaS verifies as `intact` and, after a one-byte change, as `altered`:

```bash
git clone https://github.com/cesar-andress/hospital-transfer-integrity
cd hospital-transfer-integrity
make demo-mvp
```

On **2026-12-30** the tutor runs exactly this on a clean machine. If it does not exit `0` in under 5 minutes, the MVP is not delivered, whatever works on a laptop.

What counts: code merged into `main`, tests green **in CI**, J1 run by the tutor.  
What does not count: unmerged branches, screenshots, local demos, skipped tests, xfails removed without the feature.  
If a criterion looks impossible or ambiguous, raise it in the issue **before** implementing.

### Control dates (mandatory)

| Date | Daniel | Alessa | Joint |
|------|--------|--------|-------|
| Fri 2026-12-04 | Fork, env, `make test-unit` green, D1 branch | Fork, env, `make test` green, A1 branch | B0 ACK |
| Fri 2026-12-11 | D1 PR open, CI-S green | A1 PR open, CI-A green | Cross-review: each reads the other's PR and leaves at least one comment |
| Mon 2026-12-14 | D1 merged | A1 merged | |
| Fri 2026-12-18 | D2 + D3 merged | A2 merged; extended health announced in the issue | Joint compose starts both services healthy |
| Thu 2026-12-24 | SaaS steps of J1 | IVS steps of J1 | `make demo-mvp` exits 0 on both machines |
| Wed 2026-12-30 | Fixes | Fixes | Tutor runs `make demo-mvp` from a clean clone |
| Thu 2026-12-31 | | | MVP milestone closed |

A missed control date is reported in the issue **the same day**, with the reason and a proposed new date. Holidays: 8 and 25 December.

### D1: Path guards for tenant storage (upload, OTP download and delete)

Assignee: Daniel. Labels: `track:saas`, `mvp`. Control: PR open with CI green **2026-12-11**, merged **2026-12-14**.

Requirements R07 and R11 (path part). Spec: `saas/docs/SPEC.md`, R1 and R4.

Current code: `doc_router` builds the path with `os.path.join(vm_path, f"{transfer_id}_{title}")` and validates nothing. Both `title` and `file.filename` come from the client. `verify-otp` serves `transfers.file_path` as stored, and `DELETE /doc/{id}` calls `os.remove` on `file_path` without checking where it points.

Scope:

1. `saas/backend/app/storage_paths.py` with `safe_join(root, name)` and `assert_under_root(root, path)`.
2. Always resolve with `os.path.realpath` and compare with `os.path.commonpath`. Comparing with `startswith` is **not accepted**: `tenant_a` and `tenant_a2` share a prefix.
3. Sanitise `title` **and** `file.filename` (the value used when `title` is empty).
4. Validate the tenant root against `STORAGE_BASE_PATH` before creating folders or writing. Do not trust `vm_storage_path`.
5. Re-check in `POST /api/v1/app/download/{id}/verify-otp` before `FileResponse`. Reject symlinks that leave the root.
6. Re-check in `DELETE /api/v1/app/doc/{transfer_id}` before `os.remove`.
7. Remove every `TODO(path-guards)` and its `@pytest.mark.xfail` in:
   - `saas/backend/tests/unit/test_storage_paths.py`
   - `saas/backend/tests/acceptance/test_path_guards_milestone.py`
   - `saas/backend/tests/acceptance/test_tenant_isolation.py` (path guard cases)
   - `saas/backend/tests/acceptance/test_otp_download.py` (only the two path guard xfails)
8. Add one test for every acceptance case below that is not already covered.

Done when (each line is a test or a command):

- [ ] Title `../../evil.txt` returns 400 and nothing is written outside the tenant root
- [ ] Title `/tmp/evil.txt` returns 400
- [ ] Title with backslashes (`..\..\evil.txt`) returns 400
- [ ] Title with a NUL byte returns 400, not 500
- [ ] Titles `.`, `..` or whitespace-only combined with a malicious filename return 400
- [ ] Name longer than 255 bytes returns 400, not 500
- [ ] No title and multipart filename `../x.txt` returns 400
- [ ] A path stored under `tenant_a2` is not accepted as belonging to `tenant_a`
- [ ] A symlink inside the root pointing outside is refused on OTP download (403 or 404)
- [ ] With `vm_storage_path` outside `STORAGE_BASE_PATH` the upload is refused and no folder is created
- [ ] `DELETE` with `file_path` tampered to point at an external file does not delete that file
- [ ] Legitimate names with spaces, accents and `ñ` (`Informe clínico ñ.pdf`) are accepted
- [ ] Normal upload and OTP download still work; downloaded sha256 equals uploaded sha256
- [ ] `rg 'TODO\(path-guards\)' saas/` prints nothing
- [ ] `make test` with PostgreSQL: zero path-guard xfails and zero tests skipped for lack of DB
- [ ] PR text and commits in English

Not accepted: string blacklists as the only defence (replacing `..` with nothing); catching the error and returning 200 with a silently renamed file; touching credits, nginx, passwords, OTP lockout or the IVS in this PR.

### D2: Point the SaaS at the monorepo IVS and record integrity per transfer

Assignee: Daniel. Labels: `track:saas`, `track:joint`, `mvp`. Control: merged **2026-12-18** (needs A2).

Current code: `baseline_id` only survives inside the free text of `audit_logs`, so a given transfer cannot be verified later. When the IVS fails, the client returns `status=error` and the upload is still audited as `INTEGRITY_BASELINE` with `baseline=None`.

Scope:

1. In `docker-compose.joint.yml`, `INTEGRITY_API_BASE_URL=http://api:8090`. The echo stub is no longer the demo target; it stays documented as a local fallback only.
2. Document `INTEGRITY_ENABLED`, `INTEGRITY_API_BASE_URL` and `INTEGRITY_SHARED_TOKEN` in `saas/.env.example` (default and effect).
3. Migration on `transfers`: columns `integrity_baseline_id` and `integrity_status` (`registered` | `degraded` | `disabled`).
4. If the IVS is down or errors, the upload still returns 200, stores `integrity_status=degraded` and audits `INTEGRITY_BASELINE_DEGRADED` with the reason.
5. New endpoint `POST /api/v1/app/doc/{transfer_id}/verify-integrity`, owning tenant only: reads the file through `assert_under_root`, recomputes sha256, calls `/v1/verifications` with the stored `baseline_id`, audits the verdict and returns it.
6. The SaaS only computes sha256 of the content. No other integrity logic lives in `saas/`.

Done when:

- [ ] With the IVS up, every upload stores an `integrity_baseline_id` starting with `bl_` and status `registered`
- [ ] With the IVS stopped, the upload returns 200 in under 6 s and is `degraded` with its audit event
- [ ] `verify-integrity` on an untouched file returns `intact`
- [ ] After changing one byte on disk, `verify-integrity` returns `altered`
- [ ] `verify-integrity` with another tenant's JWT returns 404
- [ ] With `IVS_REQUIRE_TOKEN=true`: right token works; wrong token gives `degraded`, never 500
- [ ] Acceptance tests for the six points above run against a test HTTP server, not mocks of internal functions
- [ ] No import from `api/` anywhere in `saas/`

Not accepted: blocking the upload when the IVS is down; storing verdicts in, or reading, the IVS database; signatures, content diffing or clinical logic in the SaaS.

### D3: `vms` table, `max_accounts` and user invites (PR3)

Assignee: Daniel. Labels: `track:saas`, `mvp`. Control: merged **2026-12-18**. Only D3 may be cut, and only with explicit tutor ACK.

Requirements R04, R05 and R06.

Current code: no endpoint adds users to a tenant, `max_accounts` is never enforced, the storage root lives only in `tenants.vm_storage_path`, and every seeded user has role `user`.

Scope:

1. Idempotent migration: `vms` table with `id`, `tenant_id` (UNIQUE, FK), `kind` restricted to `fs` | `linux`, `storage_root`, `status`, `created_at`. Backfill one row per existing tenant.
2. One source of truth for the root: routers read it from `vms`. If `tenants.vm_storage_path` is kept, document why and which one wins.
3. Role `owner`: the first user created by the WooCommerce webhook is owner.
4. `POST /api/v1/app/users` (invite by email) and `GET /api/v1/app/users` (list), both scoped to the JWT tenant.
5. `max_accounts` is checked inside a transaction with a lock (`SELECT ... FOR UPDATE` on the tenant row).
6. Every invite is written to `audit_logs`.

Done when:

- [ ] The `max_accounts` and invite xfails in `test_tenancy_model.py` pass and their markers are removed
- [ ] A non-owner gets 403 when inviting
- [ ] Inviting an email that already exists in the tenant returns 409
- [ ] With `max_accounts=2` and one user, two concurrent invites create exactly one account (threaded test)
- [ ] The invited user sees the owner's files and none from another tenant
- [ ] Running the migration twice neither fails nor duplicates rows
- [ ] `test_each_tenant_has_exactly_one_storage_root` stays green

Not accepted: checking the limit with a `SELECT COUNT` outside the transaction; a storage root per user; mixing D3 with D1 or D2 in one PR.

### CI-S: SaaS CI workflow

Assignee: Daniel. Labels: `track:saas`, `mvp`. Control: with the D1 PR, **2026-12-11**.

The repo has no workflow under `.github/workflows/`. SaaS DB tests auto-skip without PostgreSQL, so a local green `make test` may test nothing.

Scope: `.github/workflows/saas.yml` on every push and every PR touching `saas/`; PostgreSQL service in the job; the job fails if any test is skipped for lack of DB; publish `make test-spec-report` in the job summary.

Done when:

- [ ] Workflow green on `main`
- [ ] A PR that breaks a SaaS test is red
- [ ] No DB-related `skipped` in the log
- [ ] Tutor enables the required check on `main`

Not accepted: `TEST_SKIP_DB=1` in CI; `continue-on-error` on the test step.

### A1: Durable IVS store

Assignee: Alessa. Labels: `track:api`, `mvp`. Control: PR open with CI green **2026-12-11**, merged **2026-12-14**.

Current code: `app/store.py` is a `MemoryStore` of dicts; `find_baseline` scans every record; everything is lost on restart.

Scope:

1. `SqliteStore` with the same interface as `MemoryStore` (`put_baseline`, `get_baseline`, `find_baseline`, `put_verification`, `get_verification`, `clear`).
2. Path configurable with `IVS_DB_PATH`; default `api/data/ivs.sqlite3`, ignored by git.
3. Versioned schema: `schema_version` table and migrations in code. If the DB is not writable the service refuses to start with a clear message.
4. Index on `(tenant_id, sha256)`; `find_baseline` never scans the table.
5. Persist every field, including `object_meta` and `context` as JSON; timestamps UTC ISO 8601.
6. Baselines are immutable: no update or delete through the API. `clear()` exists for tests only.
7. WAL mode; one connection per thread or per request, never shared across threads.
8. Decide, document and test what happens when the same tenant registers the same hash twice (new `baseline_id` or the existing one).
9. `make reset-db`, explained in `api/README.md`.

Done when:

- [ ] Real restart test: process 1 registers a baseline and a verification and exits; process 2 with the same `IVS_DB_PATH` gets both back and `/v1/reports` returns the same report
- [ ] 200 concurrent `POST /v1/baselines` leave exactly 200 rows
- [ ] `find_baseline` never returns another tenant's baseline with the same hash
- [ ] Verifying against another tenant's baseline still returns 403
- [ ] M0, M1 and contract tests pass with SQLite active; M2–M5 xfails stay xfail
- [ ] The `.sqlite3` file never appears in `git status`
- [ ] Duplicate-hash decision written in `api/README.md` and tested
- [ ] `make reset-db` empties the store and the service restarts unaided

Not accepted: dumping the dict to a JSON file; removing M2–M5 xfails or changing asserts; moving SaaS logic or tenant data into the IVS.

### A2: IVS container ready for the joint demo

Assignee: Alessa. Labels: `track:api`, `mvp`. Control: merged **2026-12-18** (Daniel's D2 depends on it).

Current code: `api/Dockerfile` runs as root, has no `HEALTHCHECK` and no volume; even with A1, `docker compose down` would wipe the store.

Scope:

1. Non-root user in the image.
2. `HEALTHCHECK` against `/v1/health` written in Python (the slim image has no curl).
3. Volume `/data` with `IVS_DB_PATH=/data/ivs.sqlite3` declared in `docker-compose.joint.yml`.
4. `api/.dockerignore` excluding `.venv`, `tests`, `data`, `.pytest_cache`.
5. `/v1/health` keeps `service=ivs` and `contract_version=0.1.0` and adds `store=sqlite` plus DB status. New optional fields: announce them to Daniel in the issue.
6. Document local run (`make install`, `make test`, `make run`) and container run in `api/README.md`.

Done when:

- [ ] `docker build -t ivs ./api` succeeds
- [ ] After `docker run`, `docker inspect` shows `healthy` within 30 s
- [ ] `docker exec <container> whoami` is not `root`
- [ ] A baseline survives `docker compose restart api`
- [ ] A baseline survives `docker compose down` + `up` (without `-v`)
- [ ] With `IVS_REQUIRE_TOKEN=true`: no token gives 401, right token gives 200
- [ ] The image starts on an empty DB with no manual step

Not accepted: baking the DB into the image; installing curl just for the healthcheck; editing `saas/docker-compose.yml` (Daniel owns the SaaS wiring).

### CI-A: IVS CI workflow

Assignee: Alessa. Labels: `track:api`, `mvp`. Control: with the A1 PR, **2026-12-11**.

Scope: `.github/workflows/api.yml` on every push and every PR touching `api/` or `docs/contract/`; `make test` on Python 3.12; build the image and check `/v1/health` inside the job.

Done when:

- [ ] Workflow green on `main`
- [ ] A PR that breaks an IVS or contract test is red
- [ ] The image step fails if the healthcheck never reaches `healthy`
- [ ] Tutor enables the required check on `main`

Not accepted: `continue-on-error` on the test step; disabling `xfail_strict`.

### B0: Contract 0.1.0 acknowledgement

Assignees: Daniel and Alessa. Labels: `boundary`, `track:joint`, `mvp`. Control: **2026-12-04**. No PR is reviewed before B0.

Each student reads `docs/architecture/BOUNDARY.md` and `docs/contract/` and comments "ACK" on the issue, adding in their own words (five lines max): what crosses the boundary, what does not, and what the SaaS does when the IVS does not answer. No code.

- [ ] Daniel ACK with explanation
- [ ] Alessa ACK with explanation
- [ ] Neither explanation contradicts `BOUNDARY.md`

### J1: Joint happy path: `make demo-mvp`

Assignees: Daniel and Alessa. Labels: `track:joint`, `mvp`, `ambitious`. Control: full run **2026-12-24**; tutor gate **2026-12-30**.

A `make demo-mvp` target in the root `Makefile` calling a script under `docs/j1/` or `scripts/`. Real packages, each with its own database. No mocks, no echo stub, no manual steps. Every step asserts its result; the script exits non-zero at the first failure and names the step. Daniel owns the SaaS steps, Alessa the IVS steps; both review the script PR.

Script steps:

1. `docker compose -f saas/docker-compose.yml -f docker-compose.joint.yml up -d --build`; wait for SaaS and IVS health (max 120 s). *(both)*
2. IVS reports `service=ivs`, `contract_version=0.1.0`, sqlite store OK. *(Alessa)*
3. Real login of a `tenant_a` user, obtain a JWT; no hard-coded tokens. *(Daniel)*
4. Upload a synthetic clinical file generated on the fly; assert `integrity_status=registered` and a `baseline_id` starting with `bl_`. *(Daniel)*
5. `docker compose restart api`; wait for healthy. *(Alessa)*
6. `verify-integrity` on that transfer: `intact` (the baseline survived the restart). *(both)*
7. Change exactly one byte of the file inside the tenant root. *(Daniel)*
8. `verify-integrity` again: `altered`, with `expected_sha256` ≠ `observed_sha256`. *(both)*
9. `GET /v1/reports/{verification_id}` on the IVS: verdict and tenant match. *(Alessa)*
10. With a `tenant_b` JWT, try to verify the `tenant_a` transfer: refused (404). *(Daniel)*
11. Stop the IVS; upload another file: 200, `integrity_status=degraded`, `INTEGRITY_BASELINE_DEGRADED` in `audit_logs`. *(Daniel)*
12. Bring the IVS back, print a summary, save the full transcript to `docs/evidence/j1-YYYYMMDD-HHMM.log`, exit 0. *(both)*

Done when:

- [ ] From a clean clone, `make demo-mvp` exits 0 in under 5 minutes
- [ ] It runs three times in a row with no manual cleanup
- [ ] Transcript shows `intact` before the change and `altered` after
- [ ] The baseline survives the IVS container restart
- [ ] Cross-tenant access is refused
- [ ] With the IVS stopped, upload works and is `degraded`
- [ ] The IVS runs with `IVS_REQUIRE_TOKEN=true` for the whole demo
- [ ] No mocks, no integrity-stub, no manual steps

Not accepted: hard-coded JWTs, `baseline_id`s or hashes; fixed `sleep`s instead of waiting for health; a script that only prints messages without asserting.

### MVP working rules

Apply to every MVP PR. A PR that breaks any of them is returned without reviewing the rest.

1. One issue, one branch (`feat/…` or `fix/…` from `main` in your fork), one PR with `Closes #N`. English commits and description.
2. PR description: what changes, how it was tested (paste `make test` output), remaining risks, which acceptance lines it covers.
3. Green means green in CI. A PR with red CI is not reviewed.
4. If the diff exceeds ~400 lines excluding tests, split it.
5. Tests are the spec: no deleting or relaxing asserts, no added `skip`, no changing expected values to pass, no removing an xfail without the feature.
6. PR defence: at the weekly meeting each author explains their diff and answers questions on any line. Code its author cannot explain, AI-generated or not, is not merged.
7. Stay in your package. Joint work goes in `docs/`, the root `Makefile`, `docker-compose.joint.yml` and `.github/`.
8. Blockers are written in the issue the day they appear, with what was tried. Between students: label `track:joint`, answer within one working day.
9. No `--no-verify`, no force push to `main`, no secrets. Only `.env.example` is committed.
10. Contract 0.1.0: additive optional changes only, announced in the issue and ACKed by both. Breaking changes bump the version before merge.

## Milestone: Depth (due 2027-02-28)

### D4: Credit ledger, debit on upload and download (PR4)

Assignee: Daniel. Labels: `track:saas`, `ambitious`.

Requirements R03, R12, R13, R14 and R15. Tests: `test_credits.py`.

- `credit_accounts` and `credit_ledger` tables, append-only deltas with `idempotency_key`; the balance equals `SUM(delta)` per tenant.
- Upload and download each cost 1 credit; with an empty balance the API answers 402 or 403.
- A failed OTP never debits. Deleting a file does not refund (assumption in SPEC, confirm with the tutor).
- Debit and transfer in the same transaction. A WooCommerce purchase adds credits to the same tenant.

### D5: Tenant routing by Host in nginx and the API (PR5)

Assignee: Daniel. Labels: `track:saas`, `ambitious`.

Requirement R10. Tests: `test_routing.py`.

nginx wildcard `<tenant>.app.saas.local` that passes the tenant to the API; login resolves the tenant from the Host. A `tenant_b` JWT on `alfa.app...` is rejected.

### D6: Security hardening (PR6)

Assignee: Daniel. Labels: `track:saas`, `ambitious`.

Requirements R02 (HMAC), R11 (attempts), R17, R18, R19, R20. Also the OTP hash / single-use / Host-bound link xfails in `test_otp_download.py` (not the path-guard ones — those are D1).

Scope:

1. Passwords hashed at rest; login uses the hash; seed/demo updated.
2. Activation mail: no cleartext password (one-time set-password link or equivalent).
3. WooCommerce webhook verifies `X-WC-Webhook-Signature` (HMAC); reject bad signatures.
4. OTP: lockout after N failed attempts; store hash not cleartext; single-use (or configurable max downloads); bind redemption to tenant Host where routing exists.
5. SuperAdmin not hard-coded in source (env/config).

Done when the matching xfails in `test_tenancy_model.py` and `test_otp_download.py` (non path-guard) go green and are unmarked. Out of scope: Alessa IVS, real Linux VM, credit ledger (D4), path guards (D1).

### A3: M2 signatures on baselines

Assignee: Alessa. Labels: `track:api`, `ambitious`.

Sign baselines (for example Ed25519). Verify signature on check; reject tampered material.

Done when every `TODO(m2)` / xfail in `api/tests/acceptance/test_m2_signatures.py` is gone and green. Document algorithm + key handling briefly in `api/docs/`.

### A4: M3 synthetic EHR and imaging corpus with attack harness

Assignee: Alessa. Labels: `track:api`, `ambitious`.

1. Fixture corpora under `tests/fixtures/ehr/` and `tests/fixtures/dicom/` (or imaging stand-ins).
2. Baselines for `kind=ehr_record` and `kind=dicom_study` with `object.clinical` metadata.
3. Attack harness: bit-flip → `altered`; encrypt-like → `encrypted_or_unreadable`; insider edit → `altered`.
4. Clear every `TODO(m3)` in `test_m3_ehr_dicom_attacks.py`.

### A5: First metrics table on the synthetic corpus

Assignee: Alessa. Labels: `track:api`, `ambitious`.

Publish a first metrics table (detection / false positive / time-to-verdict) on the synthetic corpus. May be a script or early `/v1/metrics`; full SIEM + regulatory stay in A6. Must be reproducible from the repo.

### J2: Contract change drill (one additive clinical field)

Assignees: Daniel and Alessa. Labels: `boundary`, `track:joint`.

Propose one additive field under `object.clinical`, bump the patch version if needed, both sides green.

## Milestone: Complete (due 2027-05-31)

### D7: Real Linux VM per tenant, or a documented limit (PR7)

Assignee: Daniel. Labels: `track:saas`, `ambitious`.

Requirement R24. Needs a storage abstraction (`app.storage`) so the folder can be swapped for a VM. Create and destroy the VM, and do file I/O through the VM agent. If it does not fit in time, document the limit honestly.

### D8: Final security review and demo polish

Assignee: Daniel. Labels: `track:saas`.

Checklist:

1. Walk R01–R24 in `saas/README.md` and mark each Done / Deferred with evidence (PR or test name).
2. Confirm R25/R26 stay Deferred (out of TFG).
3. Demo runbook for the SaaS half of J3 (provision, upload, OTP, credits, Host if D5 landed).
4. No secrets in git; `.env.example` complete for every flag you introduced.
5. Short note in `saas/README.md` timeline: what shipped vs honest limits (especially if D7 is documentation-only).

### A6: M4 SIEM-style export and regulatory note

Assignee: Alessa. Labels: `track:api`, `ambitious`.

Clear every `TODO(m4)` in `test_m4_metrics_siem.py`: metrics endpoint (or equivalent), breakdown by `object.kind`, `siem_event` on non-intact verdicts, `docs/regulatory.md` (NIS2/GDPR/health-data framing, academic not legal advice), export artifact for the memoir.

### A7: M5 insider modification case

Assignee: Alessa. Labels: `track:api`, `ambitious`.

Secondary case: unauthorised internal modification by clinical staff role. Document scenario + expected verdicts; automate in tests (may extend M3 insider). Align with joint demo (J3) so the tribunal story is clear.

### J3: Joint demo for the tribunal

Assignees: Daniel and Alessa. Labels: `track:joint`, `ambitious`.

A 10 to 15 minute demo: provision a tenant, upload, baseline, incident drill, verify, report and SIEM snippet, and the SaaS OTP download still working.

### J4: Evaluation pack for the thesis

Assignees: Daniel and Alessa. Labels: `track:joint`.

Fixed commands and the expected tables, for the annex of both theses.
