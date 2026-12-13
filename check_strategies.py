"""Correctness checks for the SERIALIZABLE and exclusion-constraint strategies.

Each strategy runs in its own new, temporary database, which is dropped at the
end. The reservation_project database and its saved evidence are never touched.
These are correctness checks, not performance measurements.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from threading import Barrier
from uuid import uuid4

import psycopg2
from psycopg2 import errors, sql


PROJECT_DIRECTORY = Path(__file__).resolve().parent
START = datetime(2030, 1, 1, 10, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
HOUR = timedelta(hours=1)
HALF_HOUR = timedelta(minutes=30)
CONSTRAINT_NAME = "reservations_no_overlap"

# name: (alice interval, bob interval, same resource?, accepted count)
PAIR_CASES = {
    "identical": ((START, END), (START, END), True, 1),
    "partial": ((START, END), (START + HALF_HOUR, END + HALF_HOUR), True, 1),
    "adjacent": ((START, END), (END, END + HOUR), True, 2),
    "different_resources": ((START, END), (START, END), False, 2),
}


def load_strategy(name):
    """Import late so a missing strategy is reported as a failed check."""
    if name == "locking":
        from booking_client import book_with_row_lock
        return book_with_row_lock, []
    if name == "serializable":
        from booking_serializable import book_serializable
        return book_serializable, []
    from booking_exclusion import book_with_exclusion
    return book_with_exclusion, ["exclusion_constraint.sql"]


class Target:
    def __init__(self, host, port, password):
        self.host, self.port, self.password = host, port, password

    def connect(self, database):
        return psycopg2.connect(host=self.host, port=self.port, dbname=database,
                                user="postgres", password=self.password, connect_timeout=5)


def create_database(target, name, extra_sql_files):
    with closing(target.connect("postgres")) as admin:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with closing(target.connect(name)) as connection:
        with connection, connection.cursor() as cursor:
            for file_name in ["schema.sql", "seed.sql", *extra_sql_files]:
                cursor.execute((PROJECT_DIRECTORY / file_name).read_text(encoding="utf-8"))


def drop_database(target, name):
    with closing(target.connect("postgres")) as admin:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def new_resource(checker, label):
    with checker.cursor() as cursor:
        cursor.execute("INSERT INTO public.resources (resource_name) VALUES (%s) RETURNING resource_id;",
                       (f"{label} {uuid4().hex}",))
        return cursor.fetchone()[0]


def committed_state(checker, resource_ids):
    with checker.cursor() as cursor:
        cursor.execute("SELECT reservation_id FROM public.reservations WHERE resource_id = ANY(%s);",
                       (list(resource_ids),))
        rows = {row[0] for row in cursor.fetchall()}
        cursor.execute(
            """
            SELECT COUNT(*) FROM public.reservations a
            JOIN public.reservations b
              ON a.resource_id = b.resource_id AND a.reservation_id < b.reservation_id
            WHERE a.resource_id = ANY(%s)
              AND tstzrange(a.start_time, a.end_time, '[)')
                  && tstzrange(b.start_time, b.end_time, '[)');
            """,
            (list(resource_ids),),
        )
        return rows, cursor.fetchone()[0]


def run_pair(book, connections, requests, **options):
    """Hold both clients at the strategy's critical point, then release them."""
    barrier = Barrier(2)

    def sync_point():
        barrier.wait(timeout=10)

    def attempt(connection, request):
        try:
            return book(connection, *request, sync_point=sync_point, **options)
        except Exception as error:
            barrier.abort()
            connection.rollback()
            return {"status": "technical_error", "error": f"{type(error).__name__}: {error}"}

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(attempt, c, r) for c, r in zip(connections, requests)]
        return [future.result() for future in futures]


def check_pairs(book, connections, checker, users, rounds):
    summary = {}
    for name, (first, second, same_resource, accepted_expected) in PAIR_CASES.items():
        passed_rounds, retries, failures = 0, 0, []
        for _ in range(rounds):
            resource_a = new_resource(checker, name)
            resource_b = resource_a if same_resource else new_resource(checker, name)
            outcomes = run_pair(book, connections, [
                (users["alice"], resource_a, *first), (users["bob"], resource_b, *second)])
            rows, overlaps = committed_state(checker, {resource_a, resource_b})
            accepted = {o["reservation_id"] for o in outcomes if o["status"] == "accepted"}
            expected = ["accepted"] * accepted_expected + ["rejected_conflict"] * (2 - accepted_expected)
            retries += sum(o.get("retries", 0) for o in outcomes)
            if sorted(o["status"] for o in outcomes) == sorted(expected) and rows == accepted and not overlaps:
                passed_rounds += 1
            else:
                failures.append({"outcomes": outcomes, "overlaps": overlaps})
        summary[name] = {"passed": passed_rounds == rounds, "rounds": rounds,
                         "rounds_passed": passed_rounds, "retries": retries, "failures": failures[:2]}
    return summary


def check_sequential(book, connection, checker, users):
    resource = new_resource(checker, "sequential")
    first = book(connection, users["alice"], resource, START, END)
    second = book(connection, users["bob"], resource, START, END)
    rows, overlaps = committed_state(checker, {resource})
    return {"passed": first["status"] == "accepted" and second["status"] == "rejected_conflict"
            and rows == {first["reservation_id"]} and not overlaps}


def check_invalid_intervals(book, connection, checker, users):
    resource = new_resource(checker, "invalid")
    statuses = [book(connection, users["alice"], resource, START, START)["status"],
                book(connection, users["alice"], resource, END, START)["status"]]
    rows, _ = committed_state(checker, {resource})
    return {"passed": statuses == ["rejected_invalid_time"] * 2 and not rows, "statuses": statuses}


def check_unknown_resource(book, connection, checker, users):
    try:
        book(connection, users["alice"], 2_000_000_000, START, END)
        raised = False
    except (LookupError, errors.ForeignKeyViolation):
        raised = True
    follow_up = book(connection, users["alice"], new_resource(checker, "after_error"), START, END)
    return {"passed": raised and follow_up["status"] == "accepted"}


def constraint_present(checker):
    with checker.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM pg_constraint WHERE conname = %s AND contype = 'x';",
                       (CONSTRAINT_NAME,))
        return cursor.fetchone()[0] == 1


def raw_insert(checker, user, resource, start, end):
    with checker.cursor() as cursor:
        cursor.execute("INSERT INTO public.reservations (user_id, resource_id, start_time, end_time) "
                       "VALUES (%s, %s, %s, %s);", (user, resource, start, end))


def check_serializable_specific(book, connections, checker, users, pair_summary):
    resource = new_resource(checker, "bounded")
    outcomes = run_pair(book, connections, [(users["alice"], resource, START, END),
                                            (users["bob"], resource, START, END)], max_attempts=1)
    rows, overlaps = committed_state(checker, {resource})
    statuses = sorted(o["status"] for o in outcomes)
    return {
        "retries_observed": {"passed": pair_summary["identical"]["retries"] > 0,
                             "retries": pair_summary["identical"]["retries"]},
        "retry_limit_respected": {"passed": statuses == ["accepted", "failed_retries_exhausted"]
                                  and len(rows) == 1 and not overlaps, "statuses": statuses},
        "independent_of_constraint": {"passed": not constraint_present(checker)},
    }


def check_exclusion_specific(checker, users):
    """Bypass the Python code to prove the database itself enforces the rule."""
    resource = new_resource(checker, "raw")
    raw_insert(checker, users["alice"], resource, START, END)
    try:
        raw_insert(checker, users["bob"], resource, START + HALF_HOUR, END + HALF_HOUR)
        blocked = False
    except errors.ExclusionViolation as error:
        blocked = error.diag.constraint_name == CONSTRAINT_NAME
    raw_insert(checker, users["bob"], resource, END, END + HOUR)
    rows, overlaps = committed_state(checker, {resource})
    return {"constraint_installed": {"passed": constraint_present(checker)},
            "direct_sql_overlap_blocked": {"passed": blocked and len(rows) == 2 and not overlaps}}


def run_strategy(target, name, rounds):
    result = {"status": "incomplete", "cases": {}}
    database = f"reservation_check_{name}_{uuid4().hex[:8]}"
    created = False
    try:
        book, extra_sql = load_strategy(name)
        create_database(target, database, extra_sql)
        created = True
        with closing(target.connect(database)) as checker, \
                closing(target.connect(database)) as first, closing(target.connect(database)) as second:
            checker.autocommit = True
            with checker.cursor() as cursor:
                cursor.execute("SELECT username, user_id FROM public.users;")
                users = dict(cursor.fetchall())
            pairs = check_pairs(book, [first, second], checker, users, rounds)
            result["cases"].update(pairs)
            result["cases"]["sequential"] = check_sequential(book, first, checker, users)
            result["cases"]["invalid_intervals"] = check_invalid_intervals(book, first, checker, users)
            result["cases"]["unknown_resource"] = check_unknown_resource(book, first, checker, users)
            if name == "serializable":
                result["cases"].update(check_serializable_specific(book, [first, second], checker, users, pairs))
            elif name == "exclusion":
                result["cases"].update(check_exclusion_specific(checker, users))
        result["status"] = "all_checks_passed" if all(c["passed"] for c in result["cases"].values()) else "check_failed"
    except Exception as error:
        result.update(status="technical_error", error=f"{type(error).__name__}: {error}")
    finally:
        if created:
            drop_database(target, database)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strategy", choices=["locking", "serializable", "exclusion", "all"], default="all")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--results-dir", type=Path, default=PROJECT_DIRECTORY / "results")
    args = parser.parse_args()

    password = os.environ.get("PGPASSWORD") or getpass("PostgreSQL password for postgres: ")
    target = Target(args.host, args.port, password)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    names = ["locking", "serializable", "exclusion"] if args.strategy == "all" else [args.strategy]
    report = {"run_id": run_id, "purpose": "Correctness checks; not a performance benchmark",
              "started_at_utc": datetime.now(timezone.utc).isoformat(), "rounds_per_pair_case": args.rounds,
              "python_version": platform.python_version(), "psycopg2_version": psycopg2.__version__,
              "strategies": {}}
    try:
        with closing(target.connect("postgres")) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT version();")
            report["postgresql_version"] = cursor.fetchone()[0]
    except psycopg2.Error as error:
        print(f"Connection failed: {error}")
        return 1

    for name in names:
        outcome = run_strategy(target, name, args.rounds)
        report["strategies"][name] = outcome
        print(f"\n{name}: {outcome['status']}")
        if "error" in outcome:
            print(f"  {outcome['error']}")
        for case, detail in outcome["cases"].items():
            extra = f" ({detail['rounds_passed']}/{detail['rounds']} rounds, {detail['retries']} retries)" \
                if "rounds" in detail else ""
            print(f"  {case}: {'PASS' if detail['passed'] else 'FAIL'}{extra}")

    report["source_sha256"] = {
        path.name: sha256(path.read_bytes()).hexdigest()
        for file_name in ("check_strategies.py", "booking_client.py", "booking_serializable.py", "booking_exclusion.py",
                          "exclusion_constraint.sql", "schema.sql", "seed.sql")
        if (path := PROJECT_DIRECTORY / file_name).exists()
    }
    passed = all(s["status"] == "all_checks_passed" for s in report["strategies"].values())
    report["status"] = "all_checks_passed" if passed else "check_failed"
    report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    args.results_dir.mkdir(parents=True, exist_ok=True)
    report_path = args.results_dir / f"strategy_checks_{run_id}.json"
    report_path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\nResult: {report['status']}\nEvidence saved to: {report_path}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
