"""Compare sequential requests with a deliberately synchronized unsafe race."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from getpass import getpass
from hashlib import sha256
import json
from pathlib import Path
import platform
from threading import Barrier
from uuid import uuid4

import psycopg2

from booking import book_without_locking
from setup_database import DATABASE_NAME, connect


PROJECT_DIRECTORY = Path(__file__).resolve().parent
START_TIME = datetime(2030, 1, 1, 10, tzinfo=timezone.utc)
END_TIME = START_TIME + timedelta(hours=1)


def prepare_demo(password, run_id):
    """Create fresh demo resources so reruns preserve earlier reservations."""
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
                for scenario in ("sequential", "concurrent"):
                    cursor.execute(
                        "INSERT INTO public.resources (resource_name) VALUES (%s) "
                        "RETURNING resource_id;",
                        (f"Demo {scenario} {run_id}",),
                    )
                    resources[scenario] = cursor.fetchone()[0]
                cursor.execute("SELECT version();")
                server_version = cursor.fetchone()[0]
    return users, resources, server_version


def request_booking(password, user_id, resource_id, barrier=None):
    try:
        return book_without_locking(
            password, user_id, resource_id, START_TIME, END_TIME,
            after_check_barrier=barrier,
        )
    except Exception as error:
        # Release the other client if this one fails before reaching the barrier.
        if barrier is not None:
            barrier.abort()
        return {"status": "technical_error", "error_type": type(error).__name__,
                "error": str(error)}


def inspect_committed_bookings(password, resource_id):
    """Use a fresh connection and range overlap to verify committed data."""
    with closing(connect(password, DATABASE_NAME)) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT reservation_id, user_id, start_time, end_time "
                "FROM public.reservations WHERE resource_id = %s "
                "ORDER BY reservation_id;",
                (resource_id,),
            )
            rows = [
                {"reservation_id": row[0], "user_id": row[1],
                 "start_time": row[2].isoformat(), "end_time": row[3].isoformat()}
                for row in cursor.fetchall()
            ]
            cursor.execute(
                """
                SELECT a.reservation_id, b.reservation_id
                FROM public.reservations AS a
                JOIN public.reservations AS b
                  ON a.resource_id = b.resource_id
                 AND a.reservation_id < b.reservation_id
                WHERE a.resource_id = %s
                  AND tstzrange(a.start_time, a.end_time, '[)')
                      && tstzrange(b.start_time, b.end_time, '[)');
                """,
                (resource_id,),
            )
            pairs = cursor.fetchall()
    return {"committed_reservations": rows, "overlap_pairs": pairs}


def print_scenario(name, scenario):
    print(f"\n{name}")
    for username, outcome in scenario["requests"].items():
        print(f"  {username}: {outcome['status']}")
        if outcome["status"] == "technical_error":
            print(f"    {outcome['error_type']}: {outcome['error']}")
    print(f"  Committed reservations: {len(scenario['committed_reservations'])}")
    print(f"  Overlapping pairs: {len(scenario['overlap_pairs'])}")


def main():
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    report = {
        "run_id": run_id,
        "purpose": "Controlled correctness demonstration; not a performance benchmark",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "database": DATABASE_NAME,
        "isolation_level": "READ COMMITTED",
        "start_time": START_TIME.isoformat(),
        "end_time": END_TIME.isoformat(),
        "python_version": platform.python_version(),
        "psycopg2_version": psycopg2.__version__,
        "source_sha256": {
            name: sha256((PROJECT_DIRECTORY / name).read_bytes()).hexdigest()
            for name in ("demo_double_booking.py", "booking.py", "setup_database.py", "schema.sql")
        },
        "status": "incomplete",
    }
    password = getpass("PostgreSQL password for postgres: ")
    try:
        users, resources, report["postgresql_version"] = prepare_demo(password, run_id)
        report["resources"] = resources
        report["users"] = users

        sequential = {"requests": {
            name: request_booking(password, users[name], resources["sequential"])
            for name in ("alice", "bob")
        }}
        sequential.update(inspect_committed_bookings(password, resources["sequential"]))
        report["sequential"] = sequential
        print_scenario("Sequential requests", sequential)

        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {
                name: executor.submit(
                    request_booking, password, users[name], resources["concurrent"], barrier
                ) for name in ("alice", "bob")
            }
            concurrent = {"requests": {name: future.result() for name, future in futures.items()}}
        concurrent.update(inspect_committed_bookings(password, resources["concurrent"]))
        report["concurrent"] = concurrent
        print_scenario("Concurrent requests with both checks completed before insertion", concurrent)

        sequential_ok = (
            sequential["requests"]["alice"]["status"] == "accepted"
            and sequential["requests"]["bob"]["status"] == "rejected_conflict"
            and len(sequential["committed_reservations"]) == 1
            and len(sequential["overlap_pairs"]) == 0
        )
        outcomes = list(concurrent["requests"].values())
        concurrent_ok = (
            all(item["status"] == "accepted" and item.get("saw_available") for item in outcomes)
            and len({item.get("backend_pid") for item in outcomes}) == 2
            and len(concurrent["committed_reservations"]) == 2
            and len(concurrent["overlap_pairs"]) == 1
        )
        report["checks"] = {"sequential_control_passed": sequential_ok,
                            "concurrent_race_verified": concurrent_ok}
        report["status"] = "race_reproduced" if sequential_ok and concurrent_ok else "unexpected_result"
    except Exception as error:
        report["status"] = "technical_error"
        report["error_type"] = type(error).__name__
        report["error"] = str(error)
        print(f"\nDemo failed: {type(error).__name__}: {error}")

    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    results_directory = PROJECT_DIRECTORY / "results"
    results_directory.mkdir(exist_ok=True)
    report_path = results_directory / f"double_booking_{run_id}.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nResult: {report['status']}")
    print(f"Evidence saved to: {report_path}")
    return 0 if report["status"] == "race_reproduced" else 1


if __name__ == "__main__":
    raise SystemExit(main())
