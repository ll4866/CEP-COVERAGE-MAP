
from pathlib import Path
from zipfile import ZipFile
import ijson
import json

PROJECT_DIR = Path(__file__).resolve().parent.parent
ZIP_PATH = PROJECT_DIR / "data" / "source" / "cnefe_sp_2022.zip"

def inspect_dataset():
    if not ZIP_PATH.exists():
        print("Dataset not found.")
        print("Run download_cnefe.py first.")
        return

    with ZipFile(ZIP_PATH, "r") as archive:
        files = archive.namelist()

        print("\nFiles inside ZIP:")
        for name in files:
            print(name)

        geojson_files = [
            name for name in files
            if name.lower().endswith((".geojson", ".json"))
        ]

        if not geojson_files:
            print("\nNo GeoJSON or JSON file found.")
            return

        selected_file = geojson_files[0]

        print(f"\nInspecting: {selected_file}")

        with archive.open(selected_file) as geojson:
            first_feature = next(
                ijson.items(geojson, "features.item"),
                None
            )

        if first_feature is None:
            print("No features found.")
            return

        print("\nFirst address record:")
        print(json.dumps(
            first_feature,
            indent=4,
            ensure_ascii=False,
            default=float
        ))

        print("\nProperty fields:")
        properties = first_feature.get("properties", {})
        for field in properties:
            print(f"- {field}")

        print("\nGeometry:")
        print(first_feature.get("geometry"))

if __name__ == "__main__":
    inspect_dataset()
