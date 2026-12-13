"""Protect reservation creation with a PostgreSQL exclusion constraint."""

import random
import time

from psycopg2 import errors


CONSTRAINT_NAME = "reservations_no_overlap"


def book_with_exclusion(
    connection, user_id, resource_id, start_time, end_time,
    *, max_attempts=6, base_delay=0.005, sync_point=None,
):
    """Insert directly and let the database reject an overlapping booking.

    There is no availability check to race with. Two simultaneous conflicting
    inserts can wait on each other, so PostgreSQL may abort one as a deadlock;
    that transaction is retried and then sees the committed booking.
    The caller owns the connection so a workload client can reuse it.
    sync_point is a test hook that runs before the first INSERT.
    """
    if end_time <= start_time:
        return {"status": "rejected_invalid_time", "reservation_id": None,
                "attempts": 0, "retries": 0}

    connection.rollback()
    connection.set_session(isolation_level="READ COMMITTED", autocommit=False)
    backend_pid = connection.get_backend_pid()

    for attempt in range(1, max_attempts + 1):
        outcome = {"attempts": attempt, "retries": attempt - 1, "backend_pid": backend_pid}
        try:
            with connection:  # Commits on success and rolls back on an exception.
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '10s';")
                    cursor.execute("SET LOCAL lock_timeout = '10s';")
                    if sync_point is not None and attempt == 1:
                        sync_point()
                    cursor.execute(
                        """
                        INSERT INTO public.reservations
                            (user_id, resource_id, start_time, end_time)
                        VALUES (%s, %s, %s, %s) RETURNING reservation_id;
                        """,
                        (user_id, resource_id, start_time, end_time),
                    )
                    reservation_id = cursor.fetchone()[0]
            return {"status": "accepted", "reservation_id": reservation_id, **outcome}
        except errors.ExclusionViolation as error:
            if error.diag.constraint_name != CONSTRAINT_NAME:
                raise
            return {"status": "rejected_conflict", "reservation_id": None, **outcome}
        except errors.DeadlockDetected:
            if attempt < max_attempts:
                time.sleep(random.uniform(0, base_delay * 2 ** (attempt - 1)))

    return {"status": "failed_retries_exhausted", "reservation_id": None,
            "attempts": max_attempts, "retries": max_attempts - 1,
            "backend_pid": backend_pid}
