"""Compare reservation strategies under controlled concurrent workloads.

Every run uses a new temporary database cloned from a prefilled template, and
all temporary databases are dropped afterward. The reservation_project database
is never touched. Results apply only to the tested workloads and hardware.
"""

import argparse
from bisect import bisect_left
from collections import defaultdict
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
from getpass import getpass
from hashlib import sha256
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import platform
import random
from statistics import median
from time import perf_counter
from uuid import uuid4

import psycopg2
from psycopg2 import sql

from booking_client import book_unprotected, book_with_row_lock
from booking_exclusion import book_with_exclusion
from booking_serializable import book_serializable


PROJECT_DIRECTORY = Path(__file__).resolve().parent
STRATEGIES = {"locking": book_with_row_lock, "serializable": book_serializable,
              "exclusion": book_with_exclusion, "unprotected": book_unprotected}
DEFAULT_STRATEGIES = ["locking", "serializable", "exclusion"]
WORKLOADS = ["spread", "concentrated"]

RESOURCE_COUNT = 100
CONCENTRATED_RESOURCES = 3
USER_COUNT = 8
PREFILL_PER_RESOURCE = 50  # Keeps tables from being unrealistically tiny.
HORIZON_START = datetime(2031, 1, 1, tzinfo=timezone.utc)
SLOTS_PER_REQUEST = 2  # Keeps contention similar when the request count changes.
SLOT = timedelta(minutes=30)
RUN_TIMEOUT_SECONDS = 600


def horizon_slots(request_count):
    return request_count * SLOTS_PER_REQUEST


def generate_requests(workload, count, seed, resource_count=RESOURCE_COUNT):
    """Return (index, user_index, resource_index, start, end) tuples."""
    if workload not in WORKLOADS:
        raise ValueError(f"Unknown workload: {workload}")
    rng = random.Random(f"{workload}:{count}:{seed}")
    targets = CONCENTRATED_RESOURCES if workload == "concentrated" else resource_count
    requests = []
    for index in range(count):
        start = HORIZON_START + SLOT * rng.randrange(horizon_slots(count))
        requests.append((index, index % USER_COUNT, rng.randrange(targets), start,
                         start + SLOT * rng.randint(1, 4)))
    return requests


def partition_requests(requests, clients):
    return [requests[client::clients] for client in range(clients)]


def build_plan(strategies, workloads, client_counts, repeats):
    """Rotate strategy order each repeat so no strategy always runs first."""
    plan = []
    for repeat in range(repeats):
        shift = repeat % len(strategies)
        order = strategies[shift:] + strategies[:shift]
        for workload in workloads:
            for clients in client_counts:
                plan.extend({"repeat": repeat, "workload": workload, "clients": clients, "strategy": strategy}
                            for strategy in order)
    return plan


def percentile(values, fraction):
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(math.ceil(round(fraction * len(ordered), 9)) - 1, 0)]


def summarize_run(records, elapsed_seconds):
    counts = defaultdict(int)
    for item in records:
        counts[item["status"]] += 1
    latencies = [item["latency_ms"] for item in records]
    return {
        "requests": len(records),
        "accepted": counts["accepted"],
        "rejected_conflict": counts["rejected_conflict"],
        "failed_retries_exhausted": counts["failed_retries_exhausted"],
        "technical_errors": counts["technical_error"],
        "retries": sum(item["retries"] for item in records),
        "elapsed_seconds": elapsed_seconds,
        "throughput_rps": len(records) / elapsed_seconds,
        "accepted_per_second": counts["accepted"] / elapsed_seconds,
        "latency_ms_median": percentile(latencies, 0.50),
        "latency_ms_p95": percentile(latencies, 0.95),
    }


def audit_run(requests, records, committed):
    """Compare what clients were told with what the database committed.

    requests maps index to (resource_id, start, end). committed holds
    (reservation_id, resource_id, start, end) rows from the workload period.
    """
    by_resource = defaultdict(list)
    for _, resource_id, start, end in committed:
        by_resource[resource_id].append((start, end))

    overlap_pairs = 0
    for intervals in by_resource.values():
        intervals.sort()
        for position, (_, end) in enumerate(intervals):
            for other_start, _ in intervals[position + 1:]:
                if other_start >= end:
                    break
                overlap_pairs += 1

    # For each sorted start, keep the latest end seen so far for fast overlap lookups.
    lookup = {}
    for resource_id, intervals in by_resource.items():
        latest_ends, latest = [], None
        for _, end in intervals:
            latest = end if latest is None or end > latest else latest
            latest_ends.append(latest)
        lookup[resource_id] = ([start for start, _ in intervals], latest_ends)

    false_rejections = 0
    for item in records:
        if item["status"] == "rejected_conflict":
            resource_id, start, end = requests[item["index"]]
            starts, latest_ends = lookup.get(resource_id, ([], []))
            earlier = bisect_left(starts, end)
            if earlier == 0 or latest_ends[earlier - 1] <= start:
                false_rejections += 1

    reported = {item["reservation_id"] for item in records if item["status"] == "accepted"}
    stored = {row[0] for row in committed}
    audit = {"overlap_pairs": overlap_pairs, "false_rejections": false_rejections,
             "lost_bookings": len(reported - stored), "unreported_bookings": len(stored - reported)}
    audit["passed"] = not any(audit.values())
    return audit


def connect(target, database):
    return psycopg2.connect(host=target["host"], port=target["port"], dbname=database,
                            user="postgres", password=target["password"], connect_timeout=10)


def admin_execute(target, statement):
    with closing(connect(target, "postgres")) as connection:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(statement)


def drop_database(target, name):
    admin_execute(target, sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def create_template(target, name, extra_sql_files):
    admin_execute(target, sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with closing(connect(target, name)) as connection:
        with connection, connection.cursor() as cursor:
            for file_name in ["schema.sql", "seed.sql", *extra_sql_files]:
                cursor.execute((PROJECT_DIRECTORY / file_name).read_text(encoding="utf-8"))
            cursor.execute("INSERT INTO public.users (username) SELECT 'client_' || n "
                           "FROM generate_series(1, %s) AS n;", (USER_COUNT,))
            cursor.execute("INSERT INTO public.resources (resource_name) SELECT 'Experiment room ' || n "
                           "FROM generate_series(1, %s) AS n;", (RESOURCE_COUNT,))
            # These bookings predate the workload period, so they cannot conflict.
            cursor.execute(
                """
                INSERT INTO public.reservations (user_id, resource_id, start_time, end_time)
                SELECT (SELECT MIN(user_id) FROM public.users), r.resource_id,
                       TIMESTAMPTZ '2029-01-01 00:00+00' + n * INTERVAL '1 hour',
                       TIMESTAMPTZ '2029-01-01 00:30+00' + n * INTERVAL '1 hour'
                FROM public.resources AS r CROSS JOIN generate_series(0, %s) AS n;
                """,
                (PREFILL_PER_RESOURCE - 1,),
            )
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE;")


def client_worker(target, database, strategy, items, barrier, output):
    """Run one client's requests over one reused connection."""
    connection = None
    try:
        book = STRATEGIES[strategy]
        connection = connect(target, database)
        barrier.wait(timeout=60)
        started = perf_counter()
        records = []
        for index, user_id, resource_id, start, end in items:
            request_started = perf_counter()
            error = None
            try:
                outcome = book(connection, user_id, resource_id, start, end)
            except Exception as failure:
                outcome = {"status": "technical_error", "reservation_id": None, "retries": 0}
                error = f"{type(failure).__name__}: {failure}"
                try:
                    connection.rollback()
                except psycopg2.Error:
                    connection = connect(target, database)
            records.append({"index": index, "status": outcome["status"],
                            "reservation_id": outcome["reservation_id"], "retries": outcome.get("retries", 0),
                            "latency_ms": (perf_counter() - request_started) * 1000, "error": error})
        # All clients start at the barrier, so the slowest client sets run time.
        output.put({"records": records, "elapsed": perf_counter() - started})
    except BaseException as failure:
        barrier.abort()
        output.put({"fatal": f"{type(failure).__name__}: {failure}"})
    finally:
        if connection is not None:
            connection.close()


def execute_run(target, template, run, requests, run_database, context):
    admin_execute(target, sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
        sql.Identifier(run_database), sql.Identifier(template)))
    processes = []
    try:
        with closing(connect(target, run_database)) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT user_id FROM public.users ORDER BY user_id LIMIT %s;", (USER_COUNT,))
            user_ids = [row[0] for row in cursor.fetchall()]
            cursor.execute("SELECT resource_id FROM public.resources ORDER BY resource_id LIMIT %s;", (RESOURCE_COUNT,))
            resource_ids = [row[0] for row in cursor.fetchall()]
        mapped = [(i, user_ids[u], resource_ids[r], s, e) for i, u, r, s, e in requests]
        admin_execute(target, "CHECKPOINT;")  # Start each run from a similar I/O state.

        barrier = context.Barrier(run["clients"])
        output = context.Queue()
        for items in partition_requests(mapped, run["clients"]):
            process = context.Process(target=client_worker,
                                      args=(target, run_database, run["strategy"], items, barrier, output))
            process.start()
            processes.append(process)
        results = [output.get(timeout=RUN_TIMEOUT_SECONDS) for _ in processes]
        for process in processes:
            process.join(timeout=30)
        fatal = [item["fatal"] for item in results if "fatal" in item]
        if fatal:
            raise RuntimeError(f"Client failed: {fatal[0]}")

        records = [record for item in results for record in item["records"]]
        with closing(connect(target, run_database)) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT reservation_id, resource_id, start_time, end_time "
                           "FROM public.reservations WHERE start_time >= %s;", (HORIZON_START,))
            committed = cursor.fetchall()
        lookup = {i: (resource, start, end) for i, _, resource, start, end in mapped}
        summary = summarize_run(records, max(item["elapsed"] for item in results))
        errors = sorted({record["error"] for record in records if record["error"]})[:3]
        return {**run, **summary, "audit": audit_run(lookup, records, committed), "error_samples": errors}
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
        drop_database(target, run_database)


def run_is_clean(run):
    """Giving up after the retry limit is a measured outcome, not a harness fault."""
    return run["audit"]["passed"] and not run["technical_errors"]


def aggregate(runs):
    groups = defaultdict(list)
    for run in runs:
        groups[(run["workload"], run["clients"], run["strategy"])].append(run)
    rows = []
    for (workload, clients, strategy), items in sorted(groups.items()):
        throughput = [item["throughput_rps"] for item in items]
        rows.append({
            "workload": workload, "clients": clients, "strategy": strategy, "repeats": len(items),
            "throughput_rps_median": median(throughput), "throughput_rps_min": min(throughput),
            "throughput_rps_max": max(throughput),
            "latency_ms_median": median(item["latency_ms_median"] for item in items),
            "latency_ms_p95": median(item["latency_ms_p95"] for item in items),
            "accepted_median": median(item["accepted"] for item in items),
            "rejected_median": median(item["rejected_conflict"] for item in items),
            "retries_median": median(item["retries"] for item in items),
            "gave_up_total": sum(item["failed_retries_exhausted"] for item in items),
            "technical_errors_total": sum(item["technical_errors"] for item in items),
            "overlap_pairs_total": sum(item["audit"]["overlap_pairs"] for item in items),
            "audits_passed": sum(item["audit"]["passed"] for item in items),
        })
    return rows


def write_csv(path, rows):
    if rows:
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def save_report(path, report):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strategies", nargs="+", choices=list(STRATEGIES), default=DEFAULT_STRATEGIES)
    parser.add_argument("--workloads", nargs="+", choices=WORKLOADS, default=WORKLOADS)
    parser.add_argument("--clients", nargs="+", type=int, default=[1, 4, 8])
    parser.add_argument("--requests", type=int, default=3000, help="total requests per run")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--seed", type=int, default=765)
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--results-dir", type=Path, default=PROJECT_DIRECTORY / "results")
    args = parser.parse_args()

    password = os.environ.get("PGPASSWORD") or getpass("PostgreSQL password for postgres: ")
    target = {"host": args.host, "port": args.port, "password": password}
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    prefix = f"reservation_exp_{run_id[-8:]}"
    templates = {"plain": f"{prefix}_plain", "exclusion": f"{prefix}_exclusion"}
    args.results_dir.mkdir(parents=True, exist_ok=True)
    report_path = args.results_dir / f"experiment_{run_id}.json"

    plan = build_plan(args.strategies, args.workloads, args.clients, args.repeats)
    report = {
        "run_id": run_id, "status": "incomplete",
        "purpose": "Controlled comparison; conclusions are limited to these workloads and this computer",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "config": {"strategies": args.strategies, "workloads": args.workloads, "clients": args.clients,
                   "requests_per_run": args.requests, "repeats": args.repeats, "seed": args.seed,
                   "resources": RESOURCE_COUNT, "concentrated_resources": CONCENTRATED_RESOURCES,
                   "prefill_per_resource": PREFILL_PER_RESOURCE, "horizon_slots": horizon_slots(args.requests)},
        "environment": {"python_version": platform.python_version(), "psycopg2_version": psycopg2.__version__,
                        "platform": platform.platform(), "cpu_count": os.cpu_count()},
        "source_sha256": {name: sha256((PROJECT_DIRECTORY / name).read_bytes()).hexdigest()
                          for name in ("run_experiment.py", "booking_client.py", "booking_serializable.py",
                                       "booking_exclusion.py", "exclusion_constraint.sql", "schema.sql", "seed.sql")},
        "runs": [],
    }
    try:
        with closing(connect(target, "postgres")) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT version();")
            report["environment"]["postgresql_version"] = cursor.fetchone()[0]
            for setting in ("shared_buffers", "synchronous_commit", "fsync", "max_connections"):
                cursor.execute(sql.SQL("SHOW {}").format(sql.Identifier(setting)))
                report["environment"][setting] = cursor.fetchone()[0]
    except psycopg2.Error as error:
        print(f"Connection failed: {error}")
        return 1

    context = mp.get_context("spawn")
    try:
        create_template(target, templates["plain"], [])
        if "exclusion" in args.strategies:
            create_template(target, templates["exclusion"], ["exclusion_constraint.sql"])
        for number, run in enumerate(plan, 1):
            # The same requests are reused across strategies and client counts.
            requests = generate_requests(run["workload"], args.requests, args.seed + run["repeat"])
            template = templates["exclusion" if run["strategy"] == "exclusion" else "plain"]
            result = execute_run(target, template, run, requests, f"{prefix}_run_{number}", context)
            report["runs"].append(result)
            save_report(report_path, report)
            print(f"[{number}/{len(plan)}] r{run['repeat']} {run['workload']:<12} {run['clients']} clients "
                  f"{run['strategy']:<12} {result['throughput_rps']:8.1f} req/s  p95 {result['latency_ms_p95']:7.2f} ms  "
                  f"retries {result['retries']:4d}  gave up {result['failed_retries_exhausted']}  "
                  f"errors {result['technical_errors']}  "
                  f"audit {'PASS' if result['audit']['passed'] else 'FAIL'}", flush=True)
        clean = all(run_is_clean(r) for r in report["runs"])
        report["status"] = "completed_clean" if clean else "completed_with_failures"
    except Exception as error:
        report.update(status="technical_error", error=f"{type(error).__name__}: {error}")
        print(f"Experiment stopped: {report['error']}")
    finally:
        for name in templates.values():
            drop_database(target, name)

    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    summary = aggregate(report["runs"])
    report["summary"] = summary
    save_report(report_path, report)
    write_csv(report_path.with_name(f"experiment_{run_id}_runs.csv"),
              [{k: v for k, v in run.items() if k not in ("audit", "error_samples")}
               | {f"audit_{k}": v for k, v in run["audit"].items()} for run in report["runs"]])
    write_csv(report_path.with_name(f"experiment_{run_id}_summary.csv"), summary)
    print(f"\nResult: {report['status']}\nEvidence saved to: {report_path}")
    return 0 if report["status"] == "completed_clean" else 1


if __name__ == "__main__":
    raise SystemExit(main())
