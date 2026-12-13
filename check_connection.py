"""Check Python-to-PostgreSQL access without changing the database."""

from getpass import getpass

import psycopg2


def main():
    password = getpass("PostgreSQL password for postgres: ")
    connection = None
    try:
        connection = psycopg2.connect(
            host="localhost",
            port=5432,
            dbname="postgres",
            user="postgres",
            password=password,
            connect_timeout=5,
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database(), current_user, version();")
            database, username, version = cursor.fetchone()
        print("Connection successful.")
        print(f"Database: {database}")
        print(f"User: {username}")
        print(f"Server: {version}")
        return 0
    except psycopg2.Error as error:
        print(f"Connection failed: {error}")
        return 1
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
