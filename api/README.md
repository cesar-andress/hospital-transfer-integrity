> Monorepo package `api/` in `cesar-andress/hospital-transfer-integrity`.  
> Boundary: [`../docs/architecture/BOUNDARY.md`](../docs/architecture/BOUNDARY.md).  
> Scope map: [`../docs/project/ALESSA_SCOPE.md`](../docs/project/ALESSA_SCOPE.md).  
> Start here: [`../docs/GETTING_STARTED.md`](../docs/GETTING_STARTED.md).

# Integrity Verification Service (IVS)

TFG of **Alessa Renata Comparini Ceroni** (`Alcompar77`).

Verifies integrity of clinical data (health records and medical images) after a cyberattack, against a cryptographic trust baseline. Produces verdicts and reports; synthetic EHR/imaging cases; optional insider case; metrics and a short regulatory analysis.

Daniel’s SaaS (`saas/`) is only an HTTP caller. No shared database.

## Status

| Milestone | State |
|-----------|--------|
| M0 health + contract | Done |
| M1 sha256 baseline / verify / report | Done (make durable in issue A1) |
| M2 signatures | Todo — `TODO(m2)` tests |
| M3 EHR/imaging + attacks | Todo — `TODO(m3)` |
| M4 metrics + SIEM + regulatory | Todo — `TODO(m4)` |
| M5 joint demo | Todo — `TODO(m5)` / issues J* |

## Quick start

```bash
cd api
make install
make test
make run
curl -s http://localhost:8090/v1/health
```

Expect many `xfail` rows for M2–M5. M0/M1 must stay green.

## Durable store

Baseline and verifications are stored in SQLite, so they survive a process restart. 

- Default database file: `ivs.db` in the working directory (A1 follow-up: move to `api/data/ivs.sqlite3`)
- Override the path with `IVS_DB_PATH`

To wipe the store, stop the service and delete the file with `rm -f ivs.db`; it is recreated empty on the next start.

## Run with Docker

Build the image and run the container (serves on `:8090`):

```bash
docker build -t ivs ./api
docker run -d --rm -p 8090:8090 --name ivs ivs
curl -s http://localhost:8090/v1/health
```

The container runs as a **non-root** user (`ivs`) and stores the SQLite database at `/data/ivs.sqlite3` (set via `IVS_DB_PATH`). The image ships a `HEALTHCHECK` that polls `/v1/health` with Python (the slim image has no curl); `docker ps` shows the container as `healthy` within ~30 s.

For the joint stack, `docker-compose.joint.yml` mounts a named volume `ivs-data` at `/data`, so baselines and verifications survive `docker compose down` + `up` (without `-v`):

`/v1/health` also returns the active `store` (`sqlite`) and `store_ok` (whether the database answers).

## Authorship

Student TFG: Alessa Renata Comparini Ceroni.  
Tutor scaffold: César Andrés.
