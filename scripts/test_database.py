
from pathlib import Path
import sqlite3

PROJECT_DIR = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_DIR / "data" / "processed" / "cnefe_sp.sqlite"

connection = sqlite3.connect(DB_PATH)
cursor = connection.cursor()

# Count all records
cursor.execute("SELECT COUNT(*) FROM addresses")
print("Total records:", f"{cursor.fetchone()[0]:,}")

# Show five sample addresses
cursor.execute("""
    SELECT cep, locality, street_address, longitude, latitude
    FROM addresses
    LIMIT 5
""")

print("\nSample addresses:")
for row in cursor.fetchall():
    print(row)

# Test a CEP search
test_cep = input("\nEnter an 8-digit CEP to test: ").strip()

cursor.execute("""
    SELECT cep, locality, street_address, longitude, latitude
    FROM addresses
    WHERE cep = ?
    LIMIT 10
""", (test_cep,))

results = cursor.fetchall()

print(f"\nResults for CEP {test_cep}:")
for row in results:
    print(row)

print("Number of results:", len(results))

connection.close()
