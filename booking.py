"""Reservation operations used by the project demonstrations."""

from contextlib import closing

from setup_database import DATABASE_NAME, connect


def book_without_locking(
    password, user_id, resource_id, start_time, end_time, *, after_check_barrier=None
):
    """An intentionally unsafe check-then-insert transaction.

    The optional barrier is a demonstration hook: it lets both clients finish
    their availability checks before either inserts. It is not a benchmark.
    """
    with closing(connect(password, DATABASE_NAME)) as connection:
        connection.set_session(isolation_level="READ COMMITTED")
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '10s';")
                cursor.execute("SET LOCAL lock_timeout = '10s';")
                cursor.execute("SELECT pg_backend_pid();")
                backend_pid = cursor.fetchone()[0]

                # Strict inequalities allow adjacent [start, end) bookings.
                cursor.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM public.reservations
                        WHERE resource_id = %s
                          AND start_time < %s
                          AND end_time > %s
                    );
                    """,
                    (resource_id, end_time, start_time),
                )
                conflict_exists = cursor.fetchone()[0]

                if after_check_barrier is not None:
                    after_check_barrier.wait(timeout=15)

                reservation_id = None
                if not conflict_exists:
                    cursor.execute(
                        """
                        INSERT INTO public.reservations
                            (user_id, resource_id, start_time, end_time)
                        VALUES (%s, %s, %s, %s)
                        RETURNING reservation_id;
                        """,
                        (user_id, resource_id, start_time, end_time),
                    )
                    reservation_id = cursor.fetchone()[0]

        # The transaction has committed before we report an accepted booking.
        return {
            "status": "rejected_conflict" if conflict_exists else "accepted",
            "reservation_id": reservation_id,
            "saw_available": not conflict_exists,
            "backend_pid": backend_pid,
        }
