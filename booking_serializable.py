"""Protect reservation creation with SERIALIZABLE transactions and bounded retries."""

import random
import time

from psycopg2 import errors


RETRYABLE_ERRORS = (errors.SerializationFailure, errors.DeadlockDetected)


def book_serializable(
    connection, user_id, resource_id, start_time, end_time,
    *, max_attempts=6, base_delay=0.005, sync_point=None,
):
    """Check and insert in one transaction, retrying the whole transaction.

    The caller owns the connection so a workload client can reuse it.
    sync_point is a test hook that runs after the first availability check.
    """
    if end_time <= start_time:
        return {"status": "rejected_invalid_time", "reservation_id": None,
                "attempts": 0, "retries": 0}

    connection.rollback()
    connection.set_session(isolation_level="SERIALIZABLE", autocommit=False)
    backend_pid = connection.get_backend_pid()

    for attempt in range(1, max_attempts + 1):
        try:
            with connection:  # Commits on success and rolls back on an exception.
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout = '10s';")
                    cursor.execute("SET LOCAL lock_timeout = '10s';")
                    cursor.execute(
                        "SELECT 1 FROM public.resources WHERE resource_id = %s;",
                        (resource_id,),
                    )
                    if cursor.fetchone() is None:
                        raise LookupError(f"Unknown resource_id: {resource_id}")

                    # Strict inequalities allow adjacent [start, end) bookings.
                    cursor.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM public.reservations
                            WHERE resource_id = %s
                              AND start_time < %s AND end_time > %s
                        );
                        """,
                        (resource_id, end_time, start_time),
                    )
                    conflict_exists = cursor.fetchone()[0]

                    if sync_point is not None and attempt == 1:
                        sync_point()

                    reservation_id = None
                    if not conflict_exists:
                        cursor.execute(
                            """
                            INSERT INTO public.reservations
                                (user_id, resource_id, start_time, end_time)
                            VALUES (%s, %s, %s, %s) RETURNING reservation_id;
                            """,
                            (user_id, resource_id, start_time, end_time),
                        )
                        reservation_id = cursor.fetchone()[0]

            # PostgreSQL may raise a serialization failure at COMMIT, so the
            # booking is reported only after the block above has committed.
            return {
                "status": "rejected_conflict" if conflict_exists else "accepted",
                "reservation_id": reservation_id,
                "attempts": attempt,
                "retries": attempt - 1,
                "backend_pid": backend_pid,
            }
        except RETRYABLE_ERRORS:
            if attempt < max_attempts:
                # Random exponential backoff keeps clients from colliding again.
                time.sleep(random.uniform(0, base_delay * 2 ** (attempt - 1)))

    return {"status": "failed_retries_exhausted", "reservation_id": None,
            "attempts": max_attempts, "retries": max_attempts - 1,
            "backend_pid": backend_pid}
