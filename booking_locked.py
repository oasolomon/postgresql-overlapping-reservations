"""Protect reservation creation by locking the existing resource row."""

from contextlib import closing

from setup_database import DATABASE_NAME, connect


def book_with_resource_lock(
    password, user_id, resource_id, start_time, end_time, *, before_lock=None
):
    """Check and insert under one resource lock; before_lock is a test hook."""
    if end_time <= start_time:
        return {"status": "rejected_invalid_time", "reservation_id": None}

    with closing(connect(password, DATABASE_NAME)) as connection:
        connection.set_session(isolation_level="READ COMMITTED")
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '10s';")
                cursor.execute("SET LOCAL lock_timeout = '10s';")
                cursor.execute("SELECT pg_backend_pid();")
                backend_pid = cursor.fetchone()[0]
                if before_lock is not None:
                    before_lock(backend_pid)

                # This row exists even when the resource has no reservations.
                cursor.execute(
                    "SELECT resource_id FROM public.resources "
                    "WHERE resource_id = %s FOR UPDATE;",
                    (resource_id,),
                )
                if cursor.fetchone() is None:
                    raise LookupError(f"Unknown resource_id: {resource_id}")

                # A separate statement gets a fresh READ COMMITTED snapshot
                # after any earlier lock holder has committed its reservation.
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

        # Successful exit from 'with connection' commits and releases the lock.
        return {
            "status": "rejected_conflict" if conflict_exists else "accepted",
            "reservation_id": reservation_id,
            "saw_available": not conflict_exists,
            "backend_pid": backend_pid,
        }
