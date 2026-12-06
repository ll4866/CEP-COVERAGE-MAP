
import sqlite3
from pathlib import Path


# ==========================================
# SETTINGS
# ==========================================

ROOT = Path(__file__).resolve().parents[1]

SOURCE_DATABASE = (
    ROOT / "data" / "processed" / "cnefe_sp.sqlite"
)

SPATIAL_DATABASE = (
    ROOT / "data" / "processed" / "cnefe_spatial.sqlite"
)


# ==========================================
# BUILD SPATIAL INDEX
# ==========================================

def main():

    if not SOURCE_DATABASE.exists():
        raise FileNotFoundError(SOURCE_DATABASE)

    if SPATIAL_DATABASE.exists():
        raise FileExistsError(
            f"Spatial index already exists: {SPATIAL_DATABASE}\n"
            "Remove it only if you intend to rebuild it."
        )

    print("=" * 50)
    print("BUILDING CEP SPATIAL INDEX")
    print("=" * 50)

    print("\nSource database:")
    print(SOURCE_DATABASE)

    print("\nDestination:")
    print(SPATIAL_DATABASE)

    conn = sqlite3.connect(str(SPATIAL_DATABASE))

    try:

        # The spatial database is a rebuildable index.
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")

        # Attach the original database.
        # We only read from this database; no writes are performed.
        conn.execute(
            "ATTACH DATABASE ? AS source",
            (str(SOURCE_DATABASE),)
        )

        # Create R-tree spatial index.
        conn.execute("""
            CREATE VIRTUAL TABLE address_rtree
            USING rtree(
                id,
                min_lon,
                max_lon,
                min_lat,
                max_lat
            )
        """)

        print("\nLoading address coordinates...")
        print("This may take several minutes.")

        # Insert all address coordinates into the R-tree.
        conn.execute("""
            INSERT INTO address_rtree
            SELECT
                id,
                longitude,
                longitude,
                latitude,
                latitude
            FROM source.addresses
            WHERE longitude IS NOT NULL
              AND latitude IS NOT NULL
        """)

        print("\nChecking index...")

        indexed_count = conn.execute("""
            SELECT COUNT(*)
            FROM address_rtree
        """).fetchone()[0]

        print(f"Indexed coordinates: {indexed_count:,}")

        conn.execute("DETACH DATABASE source")

        print("\nSpatial index created successfully.")

    finally:
        conn.close()

    print("\nIndex file:")
    print(SPATIAL_DATABASE)

    print("\n" + "=" * 50)
    print("COMPLETED")
    print("=" * 50)


if __name__ == "__main__":
    main()
