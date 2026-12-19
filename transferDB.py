
import os
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()

# Foreign-key dependency order
TABLES = [
    "members",
    "borrowers",
    "contributions",
    "loans",
    "fees",
    "transactions",
    "roll_over",
    "audit_logs",
]

OPTIONAL_TABLES = {"audit_logs"}

CSV_BASE_PATH = Path("static/dbTransfer")


def get_engine():
    connection_string = os.getenv("DATABASE_URL")

    if not connection_string:
        raise RuntimeError("DATABASE_URL not set in .env file")

    return create_engine(connection_string)


def load_csv_files():
    """Load all CSV files before modifying the database."""

    data = {}

    print("\nREADING CSV FILES")
    print("-" * 50)

    for table in TABLES:
        csv_path = CSV_BASE_PATH / f"{table}-data.csv"

        if not csv_path.exists():
            if table in OPTIONAL_TABLES:
                print(f"[SKIP] Optional file not found: {csv_path}")
                continue

            raise FileNotFoundError(
                f"Required CSV file not found: {csv_path}"
            )

        df = pd.read_csv(csv_path)

        data[table] = df

        print(f"[OK] {table}: {len(df)} rows loaded.")

    return data


def prepare_dataframe(table_name, df):
    """
    Convert CSV date and timestamp columns into Python objects
    that PostgreSQL can accept.
    """

    date_columns = {
        "members": ["date_joined"],
        "contributions": ["contribution_date"],
        "loans": ["loan_start_date", "due_date"],
    }

    timestamp_columns = {
        "fees": ["refund_date", "created_at"],
        "transactions": ["created_at"],
        "roll_over": ["rollover_date", "created_at"],
        "audit_logs": ["created_at"],
    }

    # Convert DATE columns
    for column in date_columns.get(table_name, []):
        if column in df.columns:
            parsed = pd.to_datetime(
                df[column], errors="raise"
            )

            df[column] = parsed.map(
                lambda value: (
                    value.date() if pd.notna(value) else None
                )
            )

    # Convert TIMESTAMP columns
    for column in timestamp_columns.get(table_name, []):
        if column in df.columns:
            parsed = pd.to_datetime(
                df[column], errors="raise"
            )

            df[column] = parsed.map(
                lambda value: (
                    value.to_pydatetime()
                    if pd.notna(value)
                    else None
                )
            )

    return df


def ensure_schema_compatibility(conn):
    """
    Preserve the rollover status history contained in the CSV.

    Add these columns to the destination table if they do not
    already exist.
    """

    print("\nCHECKING ROLLOVER TABLE SCHEMA")
    print("-" * 50)

    conn.execute(
        text("""
            ALTER TABLE roll_over
            ADD COLUMN IF NOT EXISTS previous_status VARCHAR(20),
            ADD COLUMN IF NOT EXISTS new_status VARCHAR(20)
        """)
    )

    print("[OK] previous_status column available.")
    print("[OK] new_status column available.")


def clear_destination_tables(conn):
    """Clear all destination tables and restart their sequences."""

    print("\nCLEARING DESTINATION TABLES")
    print("-" * 50)

    table_names = ", ".join(
        f'"{table}"' for table in TABLES
    )

    conn.execute(
        text(f"""
            TRUNCATE TABLE {table_names}
            RESTART IDENTITY
        """)
    )

    print("[OK] Destination tables cleared.")
    print("[OK] Owned ID sequences restarted.")


def migrate_table(conn, table_name, df):
    """Import and verify one CSV table."""

    print(f"\nIMPORTING {table_name.upper()}")
    print("-" * 50)

    df = prepare_dataframe(table_name, df)

    df.to_sql(
        name=table_name,
        con=conn,
        if_exists="append",
        index=False,
        chunksize=5000,
    )

    actual_count = conn.execute(
        text(f'SELECT COUNT(*) FROM "{table_name}"')
    ).scalar()

    expected_count = len(df)

    if actual_count != expected_count:
        raise RuntimeError(
            f"Verification failed for {table_name}: "
            f"expected {expected_count}, found {actual_count}."
        )

    print(
        f"[OK] {actual_count} records imported and verified."
    )


def reset_sequence(conn, table_name):
    """Reset SERIAL/IDENTITY sequence to the highest imported ID."""

    sequence_name = conn.execute(
        text("""
            SELECT pg_get_serial_sequence(:table_name, 'id')
        """),
        {"table_name": table_name},
    ).scalar()

    if not sequence_name:
        print(f"[SKIP] No ID sequence found for {table_name}.")
        return

    result = conn.execute(
        text(f"""
            SELECT
                COALESCE(MAX(id), 1) AS max_id,
                COUNT(*) > 0 AS has_rows
            FROM "{table_name}"
        """)
    ).one()

    conn.execute(
        text("""
            SELECT setval(
                CAST(:sequence_name AS regclass),
                :max_id,
                :has_rows
            )
        """),
        {
            "sequence_name": sequence_name,
            "max_id": result.max_id,
            "has_rows": result.has_rows,
        },
    )

    print(f"[OK] Sequence reset for {table_name}.")


def run_migration():
    print("=" * 55)
    print("STALWART CLUB — FRESH DATABASE MIGRATION")
    print("=" * 55)

    engine = get_engine()

    try:
        # Load every CSV before modifying the database.
        data = load_csv_files()

        print("\nSTARTING FRESH MIGRATION")
        print("=" * 55)

        # All database operations are in one transaction.
        with engine.begin() as conn:

            # 1. Clear existing records.
            clear_destination_tables(conn)

            # 2. Make sure the rollover schema matches the CSV.
            if "roll_over" in data:
                ensure_schema_compatibility(conn)

            # 3. Import all available CSV files.
            for table in TABLES:
                if table not in data:
                    continue

                migrate_table(conn, table, data[table])

            # 4. Reset ID sequences.
            print("\nRESETTING SEQUENCES")
            print("-" * 50)

            for table in data:
                reset_sequence(conn, table)

        # The transaction has committed successfully.
        print("\n" + "=" * 55)
        print("FRESH MIGRATION COMPLETED SUCCESSFULLY")
        print("=" * 55)

        total_records = 0

        for table, df in data.items():
            print(f"{table:<20} {len(df):>10} records")
            total_records += len(df)

        print("-" * 55)
        print(f"TOTAL RECORDS: {total_records}")

    except Exception as e:
        print("\n" + "=" * 55)
        print("MIGRATION FAILED")
        print("=" * 55)
        print(f"Reason: {e}")
        print(
            "The database transaction was rolled back. "
            "Previous committed data should remain intact."
        )

    finally:
        engine.dispose()
        print("\nDatabase connection closed.")


if __name__ == "__main__":
    run_migration()
