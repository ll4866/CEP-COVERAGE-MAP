import math
from collections import deque
from shapely import STRtree
from shapely.geometry import Point

import json
import sqlite3
import math
from pathlib import Path

from shapely.geometry import MultiPoint, mapping
from shapely import concave_hull


# ==========================================
# SETTINGS - CHANGE THESE TO TEST ACCURACY
# ==========================================

DISTANCE_TOLERANCE_M = 1000
# Distance between neighbouring points for clustering.
# Try: 500, 1000, 1500, 2000, 3000

MIN_CLUSTER_POINTS = 20
# Minimum number of distinct coordinates to keep a cluster.
# Try: 10, 20, 50, 100

HULL_RATIO = 0.15
# Controls how tightly the polygon follows the points.
# Lower = tighter and more detailed.
# Higher = smoother and closer to a convex hull.
# Try: 0.10, 0.15, 0.25, 0.40

COORDINATE_PRECISION = 4
# Coordinates are rounded to this many decimal places
# to reduce duplicate and nearly identical points.


# ==========================================
# PATHS
# ==========================================

ROOT = Path(__file__).resolve().parents[1]

DATABASE = ROOT / "data" / "processed" / "cnefe_sp.sqlite"
BASES_FILE = ROOT / "data" / "bases.json"
OUTPUT_FILE = ROOT / "dados.json"

EARTH_RADIUS_M = 6371000


# ==========================================
# DATABASE FUNCTIONS
# ==========================================

def get_base_location(cursor, cep):

    result = cursor.execute(
        """
        SELECT AVG(longitude), AVG(latitude), COUNT(*)
        FROM addresses
        WHERE cep = ?
          AND longitude IS NOT NULL
          AND latitude IS NOT NULL
        """,
        (cep,)
    ).fetchone()

    if not result or result[2] == 0:
        return None

    return [result[0], result[1]]


def get_delivery_points(cursor, ceps):

    points = set()
    matched_ceps = []
    unmatched_ceps = []

    for cep in ceps:

        cursor.execute(
            """
            SELECT longitude, latitude
            FROM addresses
            WHERE cep = ?
              AND longitude IS NOT NULL
              AND latitude IS NOT NULL
            """,
            (cep,)
        )

        found = False

        for longitude, latitude in cursor:

            found = True

            # Remove excessive coordinate precision
            longitude = round(
                float(longitude), COORDINATE_PRECISION
            )
            latitude = round(
                float(latitude), COORDINATE_PRECISION
            )

            points.add((longitude, latitude))

        if found:
            matched_ceps.append(cep)
        else:
            unmatched_ceps.append(cep)

    return list(points), matched_ceps, unmatched_ceps


# ==========================================
# CLUSTERING FUNCTION
# ==========================================


import math
from collections import defaultdict, deque


def cluster_points(points):

    if len(points) < 3:
        return [], len(points)

    CELL_SIZE_M = 200
    EARTH_RADIUS = 6371000

    MIN_SAMPLES = 5

    print(f"Aggregating {len(points):,} addresses into 200m cells...")

    # Project longitude/latitude into approximate metres.
    mean_lat = math.radians(
        sum(lat for lon, lat in points) / len(points)
    )

    cos_lat = math.cos(mean_lat)

    # Aggregate addresses into grid cells.
    cells = defaultdict(lambda: [0.0, 0.0, 0])

    for lon, lat in points:

        x = math.radians(lon) * EARTH_RADIUS * cos_lat
        y = math.radians(lat) * EARTH_RADIUS

        ix = math.floor(x / CELL_SIZE_M)
        iy = math.floor(y / CELL_SIZE_M)

        cells[(ix, iy)][0] += x
        cells[(ix, iy)][1] += y
        cells[(ix, iy)][2] += 1

    print(f"Occupied cells: {len(cells):,}")
    print("Clustering occupied cells...")

    # Calculate the representative coordinate of each cell.
    cell_centers = {}

    for key, values in cells.items():

        x = values[0] / values[2]
        y = values[1] / values[2]

        cell_centers[key] = (x, y)

    # Find neighboring occupied cells efficiently.
    search_radius = math.ceil(DISTANCE_TOLERANCE_M / CELL_SIZE_M)

    neighbor_cache = {}

    def get_neighbors(key):

        if key in neighbor_cache:
            return neighbor_cache[key]

        ix, iy = key
        x1, y1 = cell_centers[key]

        neighbors = []

        for dx in range(-search_radius, search_radius + 1):
            for dy in range(-search_radius, search_radius + 1):

                other = (ix + dx, iy + dy)

                if other not in cell_centers:
                    continue

                x2, y2 = cell_centers[other]

                distance_squared = (
                    (x2 - x1) ** 2 +
                    (y2 - y1) ** 2
                )

                if distance_squared <= DISTANCE_TOLERANCE_M ** 2:
                    neighbors.append(other)

        neighbor_cache[key] = neighbors

        return neighbors

    UNVISITED = -2
    NOISE = -1

    labels = {key: UNVISITED for key in cells}

    cluster_id = 0

    for key in cells:

        if labels[key] != UNVISITED:
            continue

        neighbors = get_neighbors(key)

        if len(neighbors) < MIN_SAMPLES:
            labels[key] = NOISE
            continue

        labels[key] = cluster_id

        queue = deque(
            other for other in neighbors if other != key
        )

        queued = set(queue)

        while queue:

            other = queue.popleft()

            if labels[other] == NOISE:
                labels[other] = cluster_id
                continue

            if labels[other] != UNVISITED:
                continue

            labels[other] = cluster_id

            other_neighbors = get_neighbors(other)

            if len(other_neighbors) >= MIN_SAMPLES:

                for candidate in other_neighbors:

                    if labels[candidate] in (UNVISITED, NOISE):

                        if candidate not in queued:
                            queue.append(candidate)
                            queued.add(candidate)

        cluster_id += 1

        if cluster_id % 10 == 0:
            print(f"Clusters identified: {cluster_id}")

    # Assemble clusters in one pass.
    grouped_cells = defaultdict(list)

    for key, label in labels.items():

        if label >= 0:
            grouped_cells[label].append(key)

    clusters = []

    retained_addresses = 0

    for keys in grouped_cells.values():

        if len(keys) < MIN_CLUSTER_POINTS:
            continue

        cluster = []

        for key in keys:

            x, y = cell_centers[key]

            lon = math.degrees(x / (EARTH_RADIUS * cos_lat))
            lat = math.degrees(y / EARTH_RADIUS)

            cluster.append((lon, lat))

            retained_addresses += cells[key][2]

        clusters.append(cluster)

    excluded_addresses = len(points) - retained_addresses

    print(f"Clusters retained: {len(clusters)}")
    print(f"Occupied cells retained: {sum(len(c) for c in clusters):,}")
    print(f"Addresses represented in retained cells: {retained_addresses:,}")
    print(f"Addresses excluded: {excluded_addresses:,}")

    return clusters, excluded_addresses


# ==========================================
# POLYGON FUNCTION
# ==========================================

def create_polygon(points):

    if len(points) < 3:
        return None

    geometry = MultiPoint(points)

    polygon = concave_hull(
        geometry,
        ratio=HULL_RATIO,
        allow_holes=False
    )

    if polygon.geom_type not in ("Polygon", "MultiPolygon"):
        return None

    if polygon.is_empty or polygon.area == 0:
        return None

    return mapping(polygon)


# ==========================================
# MAIN PROCESS
# ==========================================

def main():

    print("\n======================================")
    print("CEP COVERAGE MAP GENERATOR")
    print("======================================")

    print(f"\nDistance tolerance: {DISTANCE_TOLERANCE_M} m")
    print(f"Minimum cluster points: {MIN_CLUSTER_POINTS}")
    print(f"Hull ratio: {HULL_RATIO}")

    if not DATABASE.exists():
        raise FileNotFoundError(f"Database not found: {DATABASE}")

    if not BASES_FILE.exists():
        raise FileNotFoundError(f"Base configuration not found: {BASES_FILE}")

    with open(BASES_FILE, "r", encoding="utf-8") as file:
        data = json.load(file)

    map_data = {
        "type": "FeatureCollection",
        "features": []
    }

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    try:

        for base in data["bases"]:

            name = base["name"]
            base_cep = str(base["base_cep"]).zfill(8)

            delivery_ceps = sorted(set(
                str(cep).zfill(8)
                for cep in base["ceps"]
            ))

            print(f"\n\nBASE: {name}")
            print("-" * 40)

            # Base location
            base_location = get_base_location(cursor, base_cep)

            if base_location:
                print(f"Base CEP {base_cep}: FOUND")

                map_data["features"].append({
                    "type": "Feature",
                    "properties": {
                        "name": name,
                        "type": "base",
                        "base_cep": base_cep
                    },
                    "geometry": {
                        "type": "Point",
                        "coordinates": base_location
                    }
                })

            else:
                print(f"Base CEP {base_cep}: NOT FOUND")

            # Delivery CEP matching
            points, matched, unmatched = get_delivery_points(
                cursor,
                delivery_ceps
            )

            print(f"Delivery CEPs submitted: {len(delivery_ceps)}")
            print(f"Matched CEPs: {len(matched)}")
            print(f"Unmatched CEPs: {len(unmatched)}")
            print(f"Unique geographical points: {len(points)}")

            # Clustering
            # Clustering
            clusters, noise = cluster_points(points)

            print(f"Clusters identified: {len(clusters)}")
            print(f"Isolated points excluded: {noise}")

            # Keep only the largest coverage cluster
            if clusters:
                clusters = [max(clusters, key=len)]
                print(f"Main coverage selected: {len(clusters[0])} cells")
            else:
                print("No coverage clusters found.")
                
            # Generate one polygon per cluster
            for index, cluster in enumerate(clusters, start=1):

                polygon = create_polygon(cluster)

                if polygon is None:
                    continue

                map_data["features"].append({
                    "type": "Feature",
                    "properties": {
                        "name": name,
                        "type": "coverage",
                        "cluster": index,
                        "cluster_points": len(cluster),
                        "matched_ceps": len(matched),
                        "unmatched_ceps": len(unmatched)
                    },
                    "geometry": polygon
                })

                print(
                    f"Cluster {index}: "
                    f"{len(cluster)} points - polygon created"
                )

            if unmatched:
                print("\nFirst 15 unmatched CEPs:")

                for cep in unmatched[:15]:
                    print(f"  {cep}")

    finally:
        connection.close()

    # Save geographical data
    OUTPUT_FILE.write_text(
        json.dumps(map_data, ensure_ascii=False),
        encoding="utf-8"
    )

    print("\n======================================")
    print("MAP DATA GENERATED")
    print("======================================")
    print(f"Total map features: {len(map_data['features'])}")
    print(f"Output: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
