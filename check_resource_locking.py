"""Check resource locking, interval boundaries, and database time validation."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from getpass import getpass
from hashlib import sha256
import json
from pathlib import Path
import platform
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import psycopg2

from booking_locked import book_with_resource_lock
from demo_double_booking import START_TIME, END_TIME, inspect_committed_bookings
from setup_database import DATABASE_NAME, connect


PROJECT_DIRECTORY = Path(__file__).resolve().parent


def prepare_checks(password, run_id):
    with closing(connect(password, DATABASE_NAME)) as connection:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT username, user_id FROM public.users "
                    "WHERE username IN ('alice', 'bob');"
                )
                users = dict(cursor.fetchall())
                if set(users) != {"alice", "bob"}:
                    raise RuntimeError("Run setup_database.py to seed alice and bob.")
                resources = {}
                for label in ("identical", "partial", "adjacent", "different_a", "different_b", "invalid"):
                    cursor.execute(
                        "INSERT INTO public.resources (resource_name) VALUES (%s) "
                        "RETURNING resource_id;",
                        (f"Locking {label} {run_id}",),
                    )
                    resources[label] = cursor.fetchone()[0]
                cursor.execute("SELECT version();")
                version = cursor.fetchone()[0]
    return users, resources, version


def attempt_booking(password, request, ready=None):
    user_id, resource_id, start, end = request
    result = {"request": {"user_id": user_id, "resource_id": resource_id,
                          "start_time": start.isoformat(), "end_time": end.isoformat()}}
    try:
        result.update(book_with_resource_lock(password, *request, before_lock=ready))
    except Exception as error:
        result.update(status="technical_error", error_type=type(error).__name__, error=str(error))
    return result


def observe_waiting_clients(connection, pids, guard_pid):
    """Observe actual lock waits while a temporary test transaction holds the row."""
    deadline = monotonic() + 5
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute(
                "SELECT pid, pg_blocking_pids(pid) FROM pg_stat_activity WHERE pid = ANY(%s);",
                (pids,),
            )
            blockers = dict(cursor.fetchall())
            if (len(set(pids)) == 2 and all(blockers.get(pid) for pid in pids)
                    and any(guard_pid in blockers.get(pid, []) for pid in pids)):
                return {"observed": True, "guard_backend_pid": guard_pid,
                        "client_backend_pids": pids, "blocking_pids": blockers}
            sleep(0.05)
    raise TimeoutError("Did not observe both clients waiting for the resource lock.")


def run_pair(password, requests, *, prove_lock_wait=False):
    barrier = Barrier(2)
    ready_pids = Queue()

    def ready(pid):
        ready_pids.put(pid)
        # Both connections are ready before either attempts the resource lock.
        barrier.wait(timeout=10)

    if not prove_lock_wait:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {name: executor.submit(attempt_booking, password, request, ready)
                       for name, request in requests.items()}
            return {name: future.result() for name, future in futures.items()}, None

    # Hold the fresh resource row until both clients are confirmed waiting.
    # Rolling back this guard releases the lock; it does not create a booking.
    resource_ids = {request[1] for request in requests.values()}
    if len(resource_ids) != 1:
        raise ValueError("The lock-wait demonstration needs one shared resource.")
    with closing(connect(password, DATABASE_NAME)) as guard:
        with guard.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '10s';")
            cursor.execute("SELECT pg_backend_pid();")
            guard_pid = cursor.fetchone()[0]
            cursor.execute("SELECT resource_id FROM public.resources WHERE resource_id = %s FOR UPDATE;",
                           (next(iter(resource_ids)),))
            if cursor.fetchone() is None:
                raise LookupError("The demonstration resource does not exist.")
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {name: executor.submit(attempt_booking, password, request, ready)
                       for name, request in requests.items()}
            try:
                pids = [ready_pids.get(timeout=8) for _ in requests]
                observation = observe_waiting_clients(guard, pids, guard_pid)
            except Exception as error:
                observation = {"observed": False, "error_type": type(error).__name__, "error": str(error)}
            finally:
                guard.rollback()
            outcomes = {name: future.result() for name, future in futures.items()}
    return outcomes, observation


def assess_case(password, title, outcomes, resource_ids, expected_statuses, expected_count,
                *, concurrent=False, lock_wait=None):
    rows, pairs = [], []
    for resource_id in sorted(set(resource_ids)):
        verification = inspect_committed_bookings(password, resource_id)
        rows.extend({"resource_id": resource_id, **row} for row in verification["committed_reservations"])
        pairs.extend({"resource_id": resource_id, "reservation_ids": pair}
                     for pair in verification["overlap_pairs"])
    passed = (
        sorted(item["status"] for item in outcomes.values()) == sorted(expected_statuses)
        and len(rows) == expected_count and not pairs
        and {item.get("reservation_id") for item in outcomes.values() if item["status"] == "accepted"}
            == {row["reservation_id"] for row in rows}
    )
    if concurrent:
        passed = passed and all(item.get("backend_pid") for item in outcomes.values())
        passed = passed and len({item.get("backend_pid") for item in outcomes.values()}) == 2
    if lock_wait is not None:
        passed = passed and lock_wait["observed"]
    result = {"passed": bool(passed), "requests": outcomes, "committed_reservations": rows,
              "overlap_pairs": pairs, "expected_statuses": expected_statuses,
              "expected_committed_count": expected_count}
    if lock_wait is not None:
        result["lock_wait_observation"] = lock_wait
    print(f"\n{title}: {'PASS' if passed else 'FAIL'}")
    for name, outcome in outcomes.items():
        print(f"  {name}: {outcome['status']}")
        if outcome["status"] == "technical_error":
            print(f"    {outcome['error_type']}: {outcome['error']}")
    print(f"  Committed reservations: {len(rows)}; overlapping pairs: {len(pairs)}")
    if lock_wait is not None:
        print(f"  Both clients observed waiting for the resource lock: {lock_wait['observed']}")
        if not lock_wait["observed"]:
            print(f"    {lock_wait['error_type']}: {lock_wait['error']}")
    return result


def check_database_constraint(password, user_id, resource_id):
    """Bypass Python validation to check the SQL CHECK constraint itself."""
    attempts = []
    for label, end in (("zero_duration", START_TIME), ("reversed_interval", START_TIME - timedelta(hours=1))):
        try:
            with closing(connect(password, DATABASE_NAME)) as connection:
                with connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "INSERT INTO public.reservations (user_id, resource_id, start_time, end_time) "
                            "VALUES (%s, %s, %s, %s);",
                            (user_id, resource_id, START_TIME, end),
                        )
            attempts.append({"case": label, "passed": False, "status": "invalid_insert_committed"})
        except psycopg2.Error as error:
            correct_constraint = (error.pgcode == "23514"
                                  and error.diag.constraint_name == "reservations_positive_duration")
            attempts.append({"case": label, "passed": correct_constraint, "sqlstate": error.pgcode,
                             "constraint": error.diag.constraint_name, "error": str(error)})
    verification = inspect_committed_bookings(password, resource_id)
    passed = all(item["passed"] for item in attempts) and not verification["committed_reservations"]
    print(f"\nDatabase rejects invalid intervals directly: {'PASS' if passed else 'FAIL'}")
    for item in attempts:
        print(f"  {item['case']}: SQLSTATE {item.get('sqlstate', 'none')}")
    return {"passed": passed, "attempts": attempts, **verification}


def main():
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    report = {
        "run_id": run_id, "purpose": "Correctness checks; not a performance benchmark",
        "started_at_utc": datetime.now(timezone.utc).isoformat(), "database": DATABASE_NAME,
        "isolation_level": "READ COMMITTED", "python_version": platform.python_version(),
        "psycopg2_version": psycopg2.__version__, "cases": {}, "status": "incomplete",
        "source_sha256": {name: sha256((PROJECT_DIRECTORY / name).read_bytes()).hexdigest()
                          for name in ("booking_locked.py", "check_resource_locking.py", "demo_double_booking.py",
                                       "setup_database.py", "schema.sql")},
    }
    password = getpass("PostgreSQL password for postgres: ")
    try:
        users, resources, report["postgresql_version"] = prepare_checks(password, run_id)
        report.update(users=users, resources=resources)
        alice, bob = users["alice"], users["bob"]
        cases = [
            ("identical", "Identical concurrent bookings", {
                "alice": (alice, resources["identical"], START_TIME, END_TIME),
                "bob": (bob, resources["identical"], START_TIME, END_TIME)},
             ["accepted", "rejected_conflict"], 1),
            ("partial", "Partially overlapping concurrent bookings", {
                "alice": (alice, resources["partial"], START_TIME, END_TIME),
                "bob": (bob, resources["partial"], START_TIME + timedelta(minutes=30), END_TIME + timedelta(minutes=30))},
             ["accepted", "rejected_conflict"], 1),
            ("adjacent", "Adjacent concurrent bookings", {
                "alice": (alice, resources["adjacent"], START_TIME, END_TIME),
                "bob": (bob, resources["adjacent"], END_TIME, END_TIME + timedelta(hours=1))},
             ["accepted", "accepted"], 2),
            ("different_resources", "Simultaneous bookings for different resources", {
                "alice": (alice, resources["different_a"], START_TIME, END_TIME),
                "bob": (bob, resources["different_b"], START_TIME, END_TIME)},
             ["accepted", "accepted"], 2),
        ]
        for key, title, requests, expected, count in cases:
            outcomes, observation = run_pair(password, requests, prove_lock_wait=(key == "identical"))
            report["cases"][key] = assess_case(
                password, title, outcomes, [request[1] for request in requests.values()], expected, count,
                concurrent=True, lock_wait=observation,
            )

        invalid_requests = {
            "zero_duration": (alice, resources["invalid"], START_TIME, START_TIME),
            "reversed_interval": (bob, resources["invalid"], END_TIME, START_TIME),
        }
        outcomes = {name: attempt_booking(password, request) for name, request in invalid_requests.items()}
        report["cases"]["invalid_times"] = assess_case(
            password, "Python rejects invalid intervals", outcomes, [resources["invalid"]],
            ["rejected_invalid_time", "rejected_invalid_time"], 0,
        )
        report["cases"]["database_constraint"] = check_database_constraint(password, alice, resources["invalid"])
        passed = all(case["passed"] for case in report["cases"].values())
        report["status"] = "all_checks_passed" if passed else "check_failed"
    except Exception as error:
        report.update(status="technical_error", error_type=type(error).__name__, error=str(error))
        print(f"\nChecks failed: {type(error).__name__}: {error}")

    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    results_directory = PROJECT_DIRECTORY / "results"
    results_directory.mkdir(exist_ok=True)
    report_path = results_directory / f"locking_checks_{run_id}.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nResult: {report['status']}")
    print(f"Evidence saved to: {report_path}")
    return 0 if report["status"] == "all_checks_passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
