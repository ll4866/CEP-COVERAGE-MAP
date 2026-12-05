
from pathlib import Path
from zipfile import ZipFile
import sqlite3
import ijson
import re

# --------------------------------------------------
# PATHS
# --------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parent.parent

ZIP_PATH = PROJECT_DIR / "data" / "source" / "cnefe_sp_2022.zip"

OUTPUT_DIR = PROJECT_DIR / "data" / "processed"
DB_PATH = OUTPUT_DIR / "cnefe_sp.sqlite"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Number of records inserted per batch
BATCH_SIZE = 10000


# --------------------------------------------------
# DATABASE
# --------------------------------------------------

def create_database():

    if not ZIP_PATH.exists():
        print("ERROR: IBGE ZIP file not found.")
        return

    if DB_PATH.exists():
        print("A database already exists:")
        print(DB_PATH)
        print("Delete it manually if you want to rebuild it.")
        return

    print("Creating São Paulo CEP database...")
    print("This may take some time.")

    connection = sqlite3.connect(DB_PATH)
    cursor = connection.cursor()

    # Improve bulk insertion performance
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA temp_store=MEMORY")

    cursor.execute("""
        CREATE TABLE addresses (

            id INTEGER PRIMARY KEY,

            address_code TEXT,
            cep TEXT,

            municipality_code TEXT,
            sector_code TEXT,

            locality TEXT,
            street_address TEXT,
            complement TEXT,

            block_number TEXT,
            face_number TEXT,

            geocode_quality TEXT,

            establishment TEXT,
            special_type TEXT,
            species_code TEXT,

            longitude REAL,
            latitude REAL
        )
    """)

    connection.commit()

    # --------------------------------------------------
    # PROCESS GEOJSON DIRECTLY FROM ZIP
    # --------------------------------------------------

    total_records = 0
    records_with_cep = 0
    records_with_coordinates = 0
    records_with_valid_cep = 0

    batch = []

    insert_query = """
        INSERT INTO addresses (
            address_code,
            cep,
            municipality_code,
            sector_code,
            locality,
            street_address,
            complement,
            block_number,
            face_number,
            geocode_quality,
            establishment,
            special_type,
            species_code,
            longitude,
            latitude
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    try:

        with ZipFile(ZIP_PATH, "r") as archive:

            geojson_files = [
                name for name in archive.namelist()
                if name.lower().endswith((".json", ".geojson"))
            ]

            if not geojson_files:
                raise ValueError("No GeoJSON file found inside ZIP.")

            geojson_name = geojson_files[0]

            print(f"Reading: {geojson_name}")

            with archive.open(geojson_name) as geojson:

                # Read one feature at a time
                features = ijson.items(
                    geojson,
                    "features.item"
                )

                for feature in features:

                    total_records += 1

                    properties = feature.get("properties") or {}

                    geometry = feature.get("geometry") or {}
                    coordinates = geometry.get("coordinates") or []

                    # CEP
                    raw_cep = properties.get("CEP")

                    cep = (
                        str(raw_cep).strip()
                        if raw_cep is not None
                        else None
                    )

                    if cep:
                        records_with_cep += 1

                    if cep and re.fullmatch(r"\d{8}", cep):
                        records_with_valid_cep += 1

                    # Coordinates: GeoJSON uses longitude first
                    longitude = None
                    latitude = None

                    if (
                        geometry.get("type") == "Point"
                        and len(coordinates) >= 2
                    ):
                        longitude = float(coordinates[0])
                        latitude = float(coordinates[1])

                        records_with_coordinates += 1

                    # Prepare database record
                    record = (

                        properties.get("COD_UNICO_ENDERECO"),
                        cep,

                        properties.get("COD_MUNICIPIO"),
                        properties.get("COD_SETOR"),

                        properties.get("DSC_LOCALIDADE"),
                        properties.get("LOGRAD_NUM"),
                        properties.get("COMPLEMENTO"),

                        str(properties.get("NUM_QUADRA", "")),
                        str(properties.get("NUM_FACE", "")),

                        str(properties.get("NV_GEO_COORD", "")),

                        properties.get("DSC_ESTABELECIMENTO"),
                        str(properties.get("COD_TIPO_ESPECI", "")),
                        properties.get("COD_ESPECIE"),

                        longitude,
                        latitude
                    )

                    batch.append(record)

                    # Insert records in batches
                    if len(batch) >= BATCH_SIZE:

                        cursor.executemany(
                            insert_query,
                            batch
                        )

                        connection.commit()

                        batch.clear()

                        print(
                            f"\rProcessed: {total_records:,} addresses",
                            end="",
                            flush=True
                        )

                # Insert remaining records
                if batch:

                    cursor.executemany(
                        insert_query,
                        batch
                    )

                    connection.commit()

                    batch.clear()

        print("\nCreating database indexes...")

        # Search by CEP
        cursor.execute("""
            CREATE INDEX idx_addresses_cep
            ON addresses(cep)
        """)

        # Search by municipality
        cursor.execute("""
            CREATE INDEX idx_addresses_municipality
            ON addresses(municipality_code)
        """)

        # Combined CEP and municipality search
        cursor.execute("""
            CREATE INDEX idx_addresses_cep_municipality
            ON addresses(cep, municipality_code)
        """)

        connection.commit()

        # Final statistics
        print("\n================================")
        print("DATABASE CREATED SUCCESSFULLY")
        print("================================")

        print(f"Total addresses: {total_records:,}")
        print(f"Records with CEP: {records_with_cep:,}")
        print(f"Valid 8-digit CEPs: {records_with_valid_cep:,}")
        print(f"Records with coordinates: {records_with_coordinates:,}")

        print(f"\nDatabase saved at:\n{DB_PATH}")

    except Exception:

        connection.rollback()
        print("\nERROR: Processing failed.")
        print("Check the error message below.")
        raise

    finally:

        connection.close()


if __name__ == "__main__":
    create_database()
