# Preventing Overlapping Reservations in PostgreSQL

CSCI 765 project, Fall 2026, Solomon Owusu-Ansah.

Compares three ways to enforce one rule under concurrency: committed reservations for the
same resource must not overlap. Intervals are half-open `[start, end)`.

## Files

| File | Purpose |
|---|---|
| `schema.sql`, `seed.sql` | Tables (users, resources, reservations), keys, CHECK constraint, sample rows |
| `setup_database.py`, `check_connection.py` | Create and check the local demo database |
| `booking.py`, `demo_double_booking.py` | Unprotected check-then-insert and the reproduced double booking |
| `booking_locked.py`, `check_resource_locking.py` | First row-locking version and its two-client checks |
| `booking_client.py` | Row locking (`SELECT ... FOR UPDATE`) on a caller-owned connection |
| `booking_serializable.py` | SERIALIZABLE check and insert, whole-transaction retry on 40001 or deadlock, at most 6 attempts |
| `booking_exclusion.py`, `exclusion_constraint.sql` | GiST exclusion constraint (btree_gist); 23P01 is a conflict |
| `check_strategies.py` | Correctness checks for all three strategies in temporary databases |
| `run_experiment.py`, `test_run_experiment.py` | Multi-process workload runner with per-run audit, and its 22 database-free tests |
| `csci765_pg.pbs` | CCAST Prime (OpenPBS) job: private temporary PostgreSQL on node-local disk, then checks and experiment; `MODE=full` is the official run |
| `make_figures.py` | Figures 1-3 (data model, schedules, correctness checks) from the saved JSON evidence |
| `make_results_figures.py` | Results figures from the official experiment CSV |
| `make_evidence_figures.py` | Correctness-check matrix for all three strategies from the CCAST strategy-checks JSON |

## Evidence (`results/`)

- `double_booking_20261104T053056Z_255e6180.json`: unprotected race reproduced (1 overlapping pair).
- `double_booking_20261213T184602Z_2fd51f4f.json`: the same demo rerun on Dec 13 (screenshot in the report).
- `locking_checks_20261104T064042Z_e651c26f.json`: original row-locking checks passed.
- `ccast_full_815147/`: official experiment on CCAST Prime (job 815147, PostgreSQL 18.7): strategy
  checks `all_checks_passed`; 54 runs of 60,000 requests, status `completed_clean`, 0 overlaps,
  0 technical errors. Source SHA-256 hashes in the JSON match these files.
  In this public copy, the CCAST username in `job.log` paths and in `csci765_pg.pbs` is replaced
  by `<user>` / `$USER`; nothing else is changed.

## Reproduce

```text
python check_strategies.py                          # correctness checks, temporary databases
python run_experiment.py --requests 60000           # experiment locally
qsub -v MODE=full csci765_pg.pbs                    # official run on CCAST Prime (16 cores, 50 check rounds)
python make_figures.py results figures
python make_results_figures.py results/ccast_full_815147/experiment_20261123T211253Z_71ac965f_runs.csv figures_results
```

Scripts read the PostgreSQL password from `PGPASSWORD` or prompt for it. Never add the
exclusion constraint to the local `reservation_project` database; it holds the demo's
intentional double booking. The experiment and checks create and drop their own databases.

AI assistance: OpenAI Codex and Claude helped write and debug this code; see the report's
AI disclosure.
