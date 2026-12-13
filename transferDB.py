

import os

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

load_dotenv()

# Migration order matters — respect foreign key constraints
TABLES = [
    # "members",
    # "borrowers",
    # "contributions",
    # "loans",
    "fees",
    # "transactions",
    # "audit_logs",
]

CSV_BASE_PATH = "static/dbTransfer"


def get_engine():
    connection_string = os.getenv("DATABASE_URL")
    if not connection_string:
        raise RuntimeError("DATABASE_URL not set in .env file")
    return create_engine(connection_string)


def migrate_table(engine, table_name):
    csv_path = os.path.join(CSV_BASE_PATH, f"{table_name}-data.csv")

    if not os.path.exists(csv_path):
        print(f"  [SKIP] '{csv_path}' not found — skipping {table_name}.")
        return False

    print(f"  Reading {csv_path}...")
    df = pd.read_csv(csv_path)
    print(f"  Loaded {len(df)} rows.")

    try:
        df.to_sql(
            name=table_name, con=engine, if_exists="append", index=False, chunksize=5000
        )
        print(f"  Data uploaded to '{table_name}' successfully.")
        return True

    except SQLAlchemyError as e:
        print(f"  [ERROR] Failed to upload '{table_name}':\n  {e}")
        return False


def reset_sequence(engine, table_name):
    """
    Reset the SERIAL sequence to the current MAX id so future
    inserts don't collide with migrated data.
    """
    sql = text(f"""
        SELECT setval(
            pg_get_serial_sequence('{table_name}', 'id'),
            COALESCE((SELECT MAX(id) FROM {table_name}), 1),
            true
        )
    """)
    try:
        with engine.connect() as conn:
            result = conn.execute(sql)
            new_val = result.scalar()
            conn.commit()
            print(f"  Sequence for '{table_name}' reset to {new_val}.")
    except SQLAlchemyError as e:
        print(f"  [ERROR] Failed to reset sequence for '{table_name}':\n  {e}")


def run_migration():
    print("=" * 50)
    print("STALWART CLUB — DATABASE MIGRATION SCRIPT")
    print("=" * 50)

    engine = get_engine()
    migrated = []
    skipped = []

    for table in TABLES:
        print(f"\n[{table.upper()}]")
        success = migrate_table(engine, table)
        if success:
            migrated.append(table)
        else:
            skipped.append(table)

    print("\n" + "=" * 50)
    print("DATA UPLOAD COMPLETE — RESETTING SEQUENCES")
    print("=" * 50)

    for table in migrated:
        print(f"\n[SEQUENCE] {table}")
        reset_sequence(engine, table)

    engine.dispose()

    print("\n" + "=" * 50)
    print("MIGRATION SUMMARY")
    print("=" * 50)
    print(
        f"  Migrated : {len(migrated)} table(s) — {', '.join(migrated) if migrated else 'none'}"
    )
    print(
        f"  Skipped  : {len(skipped)} table(s) — {', '.join(skipped) if skipped else 'none'}"
    )
    print("  Database connection closed.")
    print("=" * 50)


if __name__ == "__main__":
    run_migration()
