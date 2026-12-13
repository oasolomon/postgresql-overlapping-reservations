"""Create and seed the reservation project database without deleting data."""

from contextlib import closing
from getpass import getpass
from pathlib import Path

import psycopg2
from psycopg2 import sql


DATABASE_NAME = "reservation_project"
PROJECT_DIRECTORY = Path(__file__).resolve().parent


def connect(password, database_name):
    return psycopg2.connect(
        host="localhost",
        port=5432,
        dbname=database_name,
        user="postgres",
        password=password,
        connect_timeout=5,
    )


def create_database(password):
    # PostgreSQL requires CREATE DATABASE to run outside a transaction.
    with closing(connect(password, "postgres")) as connection:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s;",
                (DATABASE_NAME,),
            )
            if cursor.fetchone() is None:
                cursor.execute(
                    sql.SQL("CREATE DATABASE {}").format(
                        sql.Identifier(DATABASE_NAME)
                    )
                )
                print(f"Created database: {DATABASE_NAME}")
            else:
                print(f"Using existing database: {DATABASE_NAME}")


def initialize_tables(password, schema_sql, seed_sql):
    with closing(connect(password, DATABASE_NAME)) as connection:
        # The schema and seed inserts commit together, or roll back on failure.
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(schema_sql)
                cursor.execute(seed_sql)
                cursor.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM public.users),
                        (SELECT COUNT(*) FROM public.resources),
                        (SELECT COUNT(*) FROM public.reservations);
                    """
                )
                counts = cursor.fetchone()
        return counts


def main():
    try:
        # Load both files before making any database changes.
        schema_sql = (PROJECT_DIRECTORY / "schema.sql").read_text(encoding="utf-8")
        seed_sql = (PROJECT_DIRECTORY / "seed.sql").read_text(encoding="utf-8")
        password = getpass("PostgreSQL password for postgres: ")
        create_database(password)
        users, resources, reservations = initialize_tables(
            password, schema_sql, seed_sql
        )
    except (OSError, psycopg2.Error) as error:
        print(f"Setup failed: {error}")
        return 1

    print("Setup completed successfully.")
    print(f"Database: {DATABASE_NAME}")
    print(f"Users: {users}")
    print(f"Resources: {resources}")
    print(f"Reservations: {reservations}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
