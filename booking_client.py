"""Booking operations that reuse a caller-owned connection during experiments.

booking.py and booking_locked.py stay unchanged because saved evidence logs
record their hashes. They open a new connection per request, which would add
connection time to every latency measurement.
"""


def _check_then_insert(connection, user_id, resource_id, start_time, end_time, lock_resource, sync_point):
    if end_time <= start_time:
        return {"status": "rejected_invalid_time", "reservation_id": None,
                "attempts": 0, "retries": 0}

    connection.rollback()
    connection.set_session(isolation_level="READ COMMITTED", autocommit=False)
    backend_pid = connection.get_backend_pid()

    with connection:  # Commits on success and rolls back on an exception.
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '10s';")
            cursor.execute("SET LOCAL lock_timeout = '10s';")
            if sync_point is not None:
                sync_point()
            if lock_resource:
                cursor.execute(
                    "SELECT resource_id FROM public.resources "
                    "WHERE resource_id = %s FOR UPDATE;",
                    (resource_id,),
                )
                if cursor.fetchone() is None:
                    raise LookupError(f"Unknown resource_id: {resource_id}")

            # This separate statement gets a fresh READ COMMITTED snapshot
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

    return {"status": "rejected_conflict" if conflict_exists else "accepted",
            "reservation_id": reservation_id, "attempts": 1, "retries": 0,
            "backend_pid": backend_pid}


def book_with_row_lock(connection, user_id, resource_id, start_time, end_time, *, sync_point=None):
    """Lock the resource row, then check and insert in one transaction."""
    return _check_then_insert(connection, user_id, resource_id, start_time, end_time, True, sync_point)


def book_unprotected(connection, user_id, resource_id, start_time, end_time, *, sync_point=None):
    """Unsafe control used to prove the experiment's audit detects double bookings."""
    return _check_then_insert(connection, user_id, resource_id, start_time, end_time, False, sync_point)
