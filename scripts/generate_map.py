import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path

from shapely.geometry import (
    Point,
    MultiPoint,
    MultiPolygon,
    Polygon,
    mapping,
    box
)
from shapely import concave_hull, STRtree, make_valid
from shapely.ops import unary_union, voronoi_diagram
from shapely.prepared import prep

# ==========================================
# SETTINGS
# ==========================================

# Controls polygon shape only.
HULL_RATIO = 0.15

# ==========================================
# FINAL COVERAGE CLEANUP
# ==========================================

# Keep the two largest coverage areas per base.
MAX_COVERAGE_AREAS = 2

# Remove narrow extensions and thin connections.
CLEANUP_BUFFER_DEGREES = 0.0015

# Merge practically identical address coordinates.
COORDINATE_PRECISION = 4

# ==========================================
# DELIVERY FREQUENCY AND DISTANCE RULES
# ==========================================

MINIMUM_DELIVERIES_TO_KEEP = 2

LOW_FREQUENCY_MAX_DELIVERIES = 5

LOW_FREQUENCY_MAX_DISTANCE_KM = 25

# 6+ deliveries: no distance restriction.

EARTH_RADIUS_KM = 6371.0088

# SQLite
SQL_CHUNK_SIZE = 800
PROGRESS_EVERY = 100_000

# ==========================================
# FINAL BORDER CEP RECOVERY
# ==========================================

# Only recover address points close to existing coverage.
# Approximately 200 metres at São Paulo's latitude.
BORDER_RECOVERY_MAX_DISTANCE = 0.002

# Small coverage area around each recovered address point.
# Approximately 25-30 metres.
BORDER_RECOVERY_BUFFER = 0.00025

# Paths
ROOT = Path(__file__).resolve().parents[1]

DATABASE = ROOT / "data" / "processed" / "cnefe_sp.sqlite"
BASES_FILE = ROOT / "data" / "bases.json"
OUTPUT_FILE = ROOT / "dados.json"


# ==========================================
# CEP NORMALIZATION
# ==========================================

def normalize_cep(value):

    digits = "".join(
        c for c in str(value)
        if c.isdigit()
    )

    if len(digits) == 7:
        digits = digits.zfill(8)

    if len(digits) != 8:
        return None

    return digits


def get_cep_ranges(assigned_items):
    """
    Group assigned CEPs into 10,000-number blocks.
    Merge consecutive blocks into larger continuous ranges.
    Missing blocks create separate ranges.
    """

    # Identify the 10,000-CEP blocks that contain
    # at least one CEP assigned to this base.
    blocks = set()

    for item in assigned_items:

        cep = normalize_cep(item["cep"])

        if cep is None:
            continue

        block_start = (int(cep) // 10000) * 10000

        blocks.add(block_start)

    if not blocks:
        return []

    # Sort the unique blocks.
    sorted_blocks = sorted(blocks)

    ranges = []

    start = sorted_blocks[0]
    previous = start

    # Merge consecutive 10,000-CEP blocks.
    for block in sorted_blocks[1:]:

        if block == previous + 10000:

            previous = block

        else:

            ranges.append({
                "start": f"{start:08d}",
                "end": f"{previous + 9999:08d}"
            })

            start = block
            previous = block

    # Add the final range.
    ranges.append({
        "start": f"{start:08d}",
        "end": f"{previous + 9999:08d}"
    })

    return ranges

# ==========================================
# DISTANCE CALCULATION
# ==========================================

def haversine_km(lat1, lon1, lat2, lon2):

    lat1 = math.radians(lat1)
    lon1 = math.radians(lon1)

    lat2 = math.radians(lat2)
    lon2 = math.radians(lon2)

    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1

    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1)
        * math.cos(lat2)
        * math.sin(delta_lon / 2) ** 2
    )

    c = 2 * math.asin(math.sqrt(a))

    return EARTH_RADIUS_KM * c


# ==========================================
# DATABASE LOOKUPS
# ==========================================

def get_cep_location(cursor, cep):

    result = cursor.execute(
        """
        SELECT
            AVG(longitude),
            AVG(latitude),
            COUNT(*)
        FROM addresses
        WHERE cep = ?
          AND longitude IS NOT NULL
          AND latitude IS NOT NULL
        """,
        (cep,)
    ).fetchone()

    if not result or not result[2]:
        return None

    return {
        "longitude": float(result[0]),
        "latitude": float(result[1]),
        "addresses": int(result[2])
    }


def get_address_points(cursor, ceps):

    """
    Read all available CNEFE coordinates for assigned CEPs.

    Coordinates are grouped by rounded longitude/latitude.
    Each point retains the CEPs represented at that location.
    """

    coordinate_to_ceps = {}

    rows_read = 0

    ceps = sorted(set(ceps))

    for start in range(0, len(ceps), SQL_CHUNK_SIZE):

        chunk = ceps[start:start + SQL_CHUNK_SIZE]

        placeholders = ",".join(
            "?" for _ in chunk
        )

        query = f"""
            SELECT cep, longitude, latitude
            FROM addresses
            WHERE cep IN ({placeholders})
              AND longitude IS NOT NULL
              AND latitude IS NOT NULL
        """

        cursor.execute(query, chunk)

        while True:

            rows = cursor.fetchmany(50_000)

            if not rows:
                break

            for cep, lon, lat in rows:

                rows_read += 1

                cep = normalize_cep(cep)

                if cep is None:
                    continue

                key = (
                    round(float(lon), COORDINATE_PRECISION),
                    round(float(lat), COORDINATE_PRECISION)
                )

                coordinate_to_ceps.setdefault(
                    key,
                    set()
                ).add(cep)

            if (
                rows_read
                and rows_read % PROGRESS_EVERY < 50_000
            ):

                print(
                    f"    Read {rows_read:,} address records...",
                    flush=True
                )

    points = []

    for (lon, lat), point_ceps in coordinate_to_ceps.items():

        points.append({
            "longitude": lon,
            "latitude": lat,
            "ceps": point_ceps
        })

    return points, rows_read


# ==========================================
# DELIVERY DATA VALIDATION
# ==========================================

def load_delivery_counts(bases):

    counts_by_cep = defaultdict(dict)

    invalid_entries = []

    for base in bases:

        name = base["name"]

        if "deliveries" not in base:

            raise ValueError(
                f"{name}: missing 'deliveries'. "
                "Update bases.json to the required format."
            )

        for item in base["deliveries"]:

            cep = normalize_cep(item.get("cep"))

            if cep is None:

                invalid_entries.append(
                    (name, item.get("cep"))
                )

                continue

            count = item.get("count")

            if (
                isinstance(count, bool)
                or not isinstance(count, int)
                or count < 0
            ):

                raise ValueError(
                    f"Invalid delivery count for "
                    f"{name}, CEP {cep}: {count}"
                )

            counts_by_cep[cep][name] = (
                counts_by_cep[cep].get(name, 0)
                + count
            )

    if invalid_entries:

        print("\nWARNING: Invalid CEP entries:")

        for name, cep in invalid_entries[:20]:
            print(f"    {name}: {cep}")

        print(
            f"    Total invalid entries: "
            f"{len(invalid_entries):,}"
        )

    return counts_by_cep, invalid_entries


# ==========================================
# LOAD PHYSICAL BASE LOCATIONS
# ==========================================

def load_base_locations(cursor, bases):

    """
    Physical base locations are used for:
    - Base markers.
    - The 60 km distance check.

    They do NOT determine coverage ownership.
    """

    base_locations = {}

    for base in bases:

        name = base["name"]

        cep = normalize_cep(
            base.get("base_cep")
        )

        if not cep:

            raise ValueError(
                f"Invalid physical location CEP for {name}."
            )

        location = get_cep_location(cursor, cep)

        if not location:

            raise ValueError(
                f"Could not locate physical CEP "
                f"{cep} for {name}."
            )

        base_locations[name] = location

        print(
            f"{name}: CEP {cep} | "
            f"{location['longitude']:.5f}, "
            f"{location['latitude']:.5f}"
        )

    return base_locations


# ==========================================
# ASSIGN CEP OWNERSHIP BY FREQUENCY
# ==========================================

def assign_cep_ownership(
    cursor,
    counts_by_cep,
    base_locations
):

    """
    OWNERSHIP RULES:

    1. Compare delivery counts across all bases.
    2. Highest count wins.
    3. Tied highest count: leave unassigned.
    4. Highest count below 2: exclude.
    5. Highest count 2-5: require distance <= 60 km.
    6. Highest count 6+: no distance restriction.

    Ownership is decided BEFORE distance filtering.

    A CEP that fails its winning base's distance check
    is excluded entirely, never reassigned.

    Geometry never changes CEP ownership.
    """

    assigned = defaultdict(list)

    low_frequency = []
    tied = []
    distance_filtered = []
    distance_unavailable = []

    location_cache = {}

    for cep, base_counts in sorted(counts_by_cep.items()):

        if not base_counts:
            continue

        highest_count = max(base_counts.values())

        if highest_count < MINIMUM_DELIVERIES_TO_KEEP:

            low_frequency.append({
                "cep": cep,
                "counts": dict(base_counts)
            })

            continue

        winners = sorted(
            name
            for name, count in base_counts.items()
            if count == highest_count
        )

        if len(winners) > 1:

            tied.append({
                "cep": cep,
                "count": highest_count,
                "bases": winners
            })

            continue

        owner = winners[0]

        # Distance check for 2-5 deliveries.
        if (
            MINIMUM_DELIVERIES_TO_KEEP
            <= highest_count
            <= LOW_FREQUENCY_MAX_DELIVERIES
        ):

            if cep not in location_cache:

                location_cache[cep] = get_cep_location(
                    cursor,
                    cep
                )

            cep_location = location_cache[cep]

            if cep_location is None:

                distance_unavailable.append({
                    "cep": cep,
                    "count": highest_count,
                    "base": owner
                })

                continue

            base_location = base_locations[owner]

            distance = haversine_km(
                cep_location["latitude"],
                cep_location["longitude"],
                base_location["latitude"],
                base_location["longitude"]
            )

            if distance > LOW_FREQUENCY_MAX_DISTANCE_KM:

                distance_filtered.append({
                    "cep": cep,
                    "count": highest_count,
                    "base": owner,
                    "distance_km": round(distance, 2)
                })

                continue

        assigned[owner].append({
            "cep": cep,
            "count": highest_count,
            "all_counts": dict(base_counts)
        })

    return (
        assigned,
        low_frequency,
        tied,
        distance_filtered,
        distance_unavailable
    )


# ==========================================
# GEOMETRY HELPERS
# ==========================================

def polygon_only(geometry):

    if geometry is None or geometry.is_empty:
        return []

    if geometry.geom_type == "Polygon":
        return [geometry]

    if geometry.geom_type == "MultiPolygon":
        return list(geometry.geoms)

    if hasattr(geometry, "geoms"):

        result = []

        for part in geometry.geoms:
            result.extend(polygon_only(part))

        return result

    return []


def clean_coverage_geometry(
    geometry,
    max_areas=MAX_COVERAGE_AREAS,
    cleanup_buffer=CLEANUP_BUFFER_DEGREES
):
    """
    Remove small fragments and narrow extensions.
    Keep the two largest disconnected coverage areas.
    Does not change CEP ownership.
    """

    if geometry is None or geometry.is_empty:
        return None

    original_parts = polygon_only(geometry)

    if not original_parts:
        return None

    # Remove narrow extensions and thin connections.
    cleaned = geometry.buffer(-cleanup_buffer)

    if cleaned.is_empty:
        cleaned_parts = original_parts
    else:
        cleaned = cleaned.buffer(cleanup_buffer)

        if not cleaned.is_valid:
            cleaned = make_valid(cleaned)

        cleaned_parts = polygon_only(cleaned)

        if not cleaned_parts:
            cleaned_parts = original_parts

    # Sort by area, largest first.
    cleaned_parts.sort(
        key=lambda polygon: polygon.area,
        reverse=True
    )

    # Keep only the two largest areas.
    selected_parts = cleaned_parts[:max_areas]

    if not selected_parts:
        return None

    # Fill all interior holes using the same base's coverage.
    filled_parts = [
        Polygon(part.exterior)
        for part in selected_parts
    ]

    if len(filled_parts) == 1:
        return filled_parts[0]

    return MultiPolygon(filled_parts)

def make_coverage_geometry(points):

    """
    Create the initial hull using all available address
    coordinates belonging to the base's assigned CEPs.

    No clustering or largest-area selection.
    """

    if len(points) < 3:
        return None

    multipoint = MultiPoint([
        (
            item["longitude"],
            item["latitude"]
        )
        for item in points
    ])

    if multipoint.is_empty:
        return None

    hull = concave_hull(
        multipoint,
        ratio=HULL_RATIO,
        allow_holes=False
    )

    if hull.is_empty:
        return None

    if not hull.is_valid:
        hull = hull.buffer(0)

    parts = polygon_only(hull)

    if not parts:
        return None

    if len(parts) == 1:
        return parts[0]

    return MultiPolygon(parts)


# ==========================================
# BUILD ADDRESS-BASED OWNERSHIP SEEDS
# ==========================================

def build_address_seed_owners(
    points_by_base,
    assigned
):

    """
    Each unique address coordinate becomes a geographical
    reference point for the base owning its CEP.

    If multiple bases have CEPs represented at exactly the
    same rounded coordinate:

    - Compare their highest delivery frequencies.
    - The base with the highest frequency owns that point.
    - If the highest frequencies are tied, the point is
      marked unassigned for manual review.

    This is NOT based on physical base locations.
    """

    coordinate_candidates = defaultdict(dict)

    for name, points in points_by_base.items():

        counts_by_cep = {
            item["cep"]: item["count"]
            for item in assigned.get(name, [])
        }

        for point in points:

            coordinate = (
                point["longitude"],
                point["latitude"]
            )

            highest_count_here = max(
                (
                    counts_by_cep.get(cep, 0)
                    for cep in point["ceps"]
                ),
                default=0
            )

            if highest_count_here <= 0:
                continue

            previous = coordinate_candidates[
                coordinate
            ].get(name, 0)

            coordinate_candidates[
                coordinate
            ][name] = max(
                previous,
                highest_count_here
            )

    seed_owners = {}

    tied_coordinates = 0

    for coordinate, base_counts in coordinate_candidates.items():

        highest_count = max(base_counts.values())

        winners = [
            name
            for name, count in base_counts.items()
            if count == highest_count
        ]

        if len(winners) > 1:

            seed_owners[coordinate] = None

            tied_coordinates += 1

        else:

            seed_owners[coordinate] = winners[0]

    return seed_owners, tied_coordinates


# ==========================================
# ADDRESS-BASED VORONOI PARTITION
# ==========================================

def build_non_overlapping_coverage(
    base_hulls,
    seed_owners,
    names
):
    """
    Divide the combined coverage area using delivery-address
    coordinates as Voronoi reference points.

    Physical base locations do not determine coverage ownership.
    """

    if not base_hulls:
        raise ValueError("No initial coverage hulls are available.")

    combined_coverage = unary_union(
        list(base_hulls.values())
    )

    if not combined_coverage.is_valid:
        combined_coverage = make_valid(combined_coverage)

    coverage_parts = polygon_only(combined_coverage)

    if not coverage_parts:
        raise ValueError("Combined coverage geometry is empty.")

    combined_coverage = unary_union(coverage_parts)

    coordinates = list(seed_owners.keys())

    if not coordinates:
        raise ValueError(
            "No address coordinates are available for the partition."
        )

    # Do not allow seeds belonging to bases without a hull
    # to take territory away from bases that have a hull.
    active_coordinates = [
        coordinate
        for coordinate in coordinates
        if seed_owners[coordinate] in base_hulls
    ]

    if not active_coordinates:
        raise ValueError("No usable address seeds belong to active bases.")

    seed_points = [
        Point(lon, lat)
        for lon, lat in active_coordinates
    ]

    print(f"\nUnique active address-coordinate seeds: {len(seed_points):,}")
    print("Creating address-based Voronoi territories...")

    if len(seed_points) == 1:
        owner = seed_owners[active_coordinates[0]]

        final_polygons = {
            name: None for name in names
        }

        final_polygons[owner] = combined_coverage

        return final_polygons, 0

    minx, miny, maxx, maxy = combined_coverage.bounds

    span = max(maxx - minx, maxy - miny, 0.01)
    margin = span * 0.1 + 0.01

    envelope = box(
        minx - margin,
        miny - margin,
        maxx + margin,
        maxy + margin
    )

    diagram = voronoi_diagram(
        MultiPoint(seed_points),
        envelope=envelope,
        edges=False
    )

    print(f"Voronoi cells generated: {len(diagram.geoms):,}")

    tree = STRtree(seed_points)

    cells_by_base = {
        name: [] for name in names
    }

    unassigned_cells = 0
    processed_cells = 0

    # Process each Voronoi cell exactly once.
    for cell in diagram.geoms:

        if cell.is_empty:
            continue

        if not cell.is_valid:
            cell = make_valid(cell)

        cell_parts = polygon_only(cell)

        if not cell_parts:
            continue

        for part in cell_parts:

            if part.is_empty:
                continue

            representative = part.representative_point()

            seed_index = int(
                tree.nearest(representative)
            )

            coordinate = active_coordinates[seed_index]
            owner = seed_owners[coordinate]

            if owner is None:
                unassigned_cells += 1

            elif owner in cells_by_base:
                cells_by_base[owner].append(part)

        processed_cells += 1

        if processed_cells % 10_000 == 0:
            print(
                f"    Processed {processed_cells:,} "
                "Voronoi cells...",
                flush=True
            )

    print("\nCombining address territories by base...")

    final_polygons = {}

    for name in names:

        owned_cells = cells_by_base[name]

        if not owned_cells:
            final_polygons[name] = None
            print(f"{name}: no address territory available")
            continue

        valid_parts = []

        for cell in owned_cells:

            if not cell.is_valid:
                cell = make_valid(cell)

            valid_parts.extend(polygon_only(cell))

        if not valid_parts:
            final_polygons[name] = None
            print(f"{name}: no valid polygon cells remain")
            continue

        territory = unary_union(valid_parts)

        if not territory.is_valid:
            territory = make_valid(territory)

        final_geometry = territory.intersection(
            combined_coverage
        )

        if not final_geometry.is_valid:
            final_geometry = make_valid(final_geometry)

        final_geometry = clean_coverage_geometry(
            final_geometry
        )

        if final_geometry is None or final_geometry.is_empty:
            final_polygons[name] = None
            print(f"{name}: no polygon area remains after cleanup")
            continue

        final_polygons[name] = final_geometry

        remaining_parts = len(
            polygon_only(final_geometry)
        )

        print(
            f"{name}: {remaining_parts} large coverage area(s)"
        )

    return final_polygons, unassigned_cells


# ==========================================
# FINAL BORDER CEP RECOVERY
# ==========================================

# ==========================================
# FINAL BORDER CEP RECOVERY
# ==========================================

def recover_uncovered_border_ceps(
    final_polygons,
    points_by_base,
    assigned,
    seed_owners,
    names
):
    """
    Optimized final border recovery.

    - Preserves existing CEP ownership.
    - Uses spatial filtering before exact distance checks.
    - Collects patches in batches.
    - Performs geometry unions once per base.
    - Protects previously occupied coverage.
    """

    print("\n======================================")
    print("FINAL BORDER CEP RECOVERY")
    print("======================================")

    from time import perf_counter

    start_time = perf_counter()

    # Combine existing coverage once.
    occupied_parts = [
        polygon
        for polygon in final_polygons.values()
        if polygon is not None and not polygon.is_empty
    ]

    if not occupied_parts:
        print("No existing coverage available.")
        return final_polygons

    occupied = unary_union(occupied_parts)

    if not occupied.is_valid:
        occupied = make_valid(occupied)

    recovered_counts = defaultdict(int)

    for name in names:

        base_start = perf_counter()

        points = points_by_base.get(name, [])

        if not points:
            continue

        owned_ceps = {
            item["cep"]
            for item in assigned.get(name, [])
        }

        # Prepare existing coverage for faster point tests.
        prepared_occupied = prep(occupied)

        # Broad spatial filter: only points within
        # the maximum recovery distance are considered.
        nearby_geometry = occupied.buffer(
            BORDER_RECOVERY_MAX_DISTANCE
        )

        candidate_buffers = []

        for point_data in points:

            coordinate = (
                point_data["longitude"],
                point_data["latitude"]
            )

            # Preserve existing address ownership.
            if seed_owners.get(coordinate) != name:
                continue

            if not point_data["ceps"].intersection(owned_ceps):
                continue

            point = Point(*coordinate)

            # Already covered by an existing base.
            if prepared_occupied.covers(point):
                continue

            # Fast preliminary spatial filter.
            if not nearby_geometry.covers(point):
                continue

            # Exact distance check: preserve the original rule.
            if occupied.distance(point) > BORDER_RECOVERY_MAX_DISTANCE:
                continue

            candidate_buffers.append(
                point.buffer(BORDER_RECOVERY_BUFFER)
            )

            recovered_counts[name] += 1

        if not candidate_buffers:
            print(
                f"{name}: 0 border address points recovered "
                f"({perf_counter() - base_start:.2f}s)"
            )
            continue

        # Combine all candidate patches in one operation.
        recovery_geometry = unary_union(candidate_buffers)

        # Remove any portion already occupied by another base.
        recovery_geometry = recovery_geometry.difference(occupied)

        if recovery_geometry.is_empty:
            recovered_counts[name] = 0
            continue

        if not recovery_geometry.is_valid:
            recovery_geometry = make_valid(recovery_geometry)

        # Merge recovered coverage with this base.
        current = final_polygons.get(name)

        if current is not None and not current.is_empty:

            final_geometry = unary_union([
                current,
                recovery_geometry
            ])

        else:

            final_geometry = recovery_geometry

        # Smooth only once, after all patches are merged.
        final_geometry = (
            final_geometry
            .buffer(0.0005)
            .buffer(-0.0005)
        )

        if not final_geometry.is_valid:
            final_geometry = make_valid(final_geometry)

        final_polygons[name] = unary_union(
            polygon_only(final_geometry)
        )

        # Update occupied coverage once per base.
        # This protects recovered areas from later bases.
        occupied = unary_union([
            occupied,
            recovery_geometry
        ])

        if not occupied.is_valid:
            occupied = make_valid(occupied)

        print(
            f"{name}: "
            f"{recovered_counts[name]:,} "
            f"border address points recovered "
            f"({perf_counter() - base_start:.2f}s)"
        )

    print(
        f"\nBorder recovery completed in "
        f"{perf_counter() - start_time:.2f} seconds."
    )

    return final_polygons

# ==========================================
# FINAL ENCLOSED COVERAGE CORRECTION
# ==========================================

def correct_enclosed_coverage(final_polygons, names):
    """
    Final geometry-only correction.

    Find disconnected coverage areas completely enclosed
    inside another base's polygon exterior.

    Remove the enclosed area from its current base
    and transfer it to the surrounding base.

    Does not change CEP ownership or delivery statistics.
    """

    print("\n======================================")
    print("FINAL ENCLOSED COVERAGE CORRECTION")
    print("======================================")

    # Work from a snapshot so transfers do not affect
    # the detection of other enclosed areas.
    original_polygons = dict(final_polygons)

    # Keep the polygon pieces that remain with each base.
    kept_parts = {
        name: []
        for name in names
    }

    # Areas transferred to another base.
    transfers = defaultdict(list)

    # Build the exterior shells of every base polygon.
    # Using the exterior shell means interior holes do
    # not prevent us from detecting enclosed coverage.
    shells_by_base = {}

    for name in names:

        geometry = original_polygons.get(name)

        shells = []

        if geometry is not None and not geometry.is_empty:

            for part in polygon_only(geometry):

                if not part.is_valid:
                    part = make_valid(part)

                for valid_part in polygon_only(part):

                    shell = Polygon(
                        valid_part.exterior
                    )

                    if not shell.is_empty:
                        shells.append(shell)

        shells_by_base[name] = shells

    total_transferred = 0

    # Examine every disconnected polygon piece.
    for source_name in names:

        geometry = original_polygons.get(source_name)

        if geometry is None or geometry.is_empty:
            continue

        for part in polygon_only(geometry):

            if part.is_empty:
                continue

            possible_owners = []

            # Check whether another base completely
            # surrounds this polygon piece.
            for target_name in names:

                if target_name == source_name:
                    continue

                for target_shell in shells_by_base[target_name]:

                    if target_shell.covers(part):

                        possible_owners.append({
                            "name": target_name,
                            "area": target_shell.area
                        })

            if not possible_owners:

                # Not completely enclosed:
                # preserve its original ownership.
                kept_parts[source_name].append(part)

                continue

            # If multiple shells contain the area,
            # choose the smallest enclosing shell.
            possible_owners.sort(
                key=lambda item: item["area"]
            )

            target_name = possible_owners[0]["name"]

            transfers[target_name].append(part)

            total_transferred += 1

            print(
                f"Transferred enclosed area: "
                f"{source_name} -> {target_name}"
            )

    # Rebuild every base's geometry.
    for name in names:

        final_parts = (
            kept_parts[name]
            + transfers[name]
        )

        if not final_parts:

            final_polygons[name] = None

            continue

        final_geometry = unary_union(final_parts)

        if not final_geometry.is_valid:
            final_geometry = make_valid(final_geometry)

        final_polygons[name] = unary_union(
            polygon_only(final_geometry)
        )

    print(
        f"\nTotal enclosed areas transferred: "
        f"{total_transferred:,}"
    )

    print("Enclosed coverage correction completed.")

    return final_polygons

# ==========================================
# MAIN
# ==========================================

def main():

    print("\n======================================")
    print("GENERATING CEP COVERAGE MAP")
    print("======================================")

    if not DATABASE.exists():

        raise FileNotFoundError(
            f"Database not found: {DATABASE}"
        )

    if not BASES_FILE.exists():

        raise FileNotFoundError(
            f"bases.json not found: {BASES_FILE}"
        )

    with open(
        BASES_FILE,
        "r",
        encoding="utf-8"
    ) as file:

        data = json.load(file)

    bases = data["bases"]

    if not bases:
        raise ValueError("No bases found.")

    names = [
        base["name"]
        for base in bases
    ]

    if len(names) != len(set(names)):

        raise ValueError(
            "Duplicate base names found in bases.json."
        )

    period_days = data.get("period_days", 15)

    print("\nSETTINGS")

    print(f"Delivery period: {period_days} days")

    print(
        f"Minimum deliveries to keep: "
        f"{MINIMUM_DELIVERIES_TO_KEEP}"
    )

    print(
        f"Distance filter: "
        f"{MINIMUM_DELIVERIES_TO_KEEP}-"
        f"{LOW_FREQUENCY_MAX_DELIVERIES} deliveries "
        f"must be within "
        f"{LOW_FREQUENCY_MAX_DISTANCE_KM} km"
    )

    print("6+ deliveries: no distance restriction")

    print("CEP ownership: highest delivery frequency")

    print("Clustering: DISABLED")

    print(f"Concave hull ratio: {HULL_RATIO}")

    print(
        "Overlap prevention: delivery-address "
        "coordinate territories"
    )

    print(
        f"Maximum coverage areas per base: "
        f"{MAX_COVERAGE_AREAS}"
    )

    print(
        f"Cleanup buffer: {CLEANUP_BUFFER_DEGREES}"
    )
    # --------------------------------------
    # 1. READ DELIVERY COUNTS
    # --------------------------------------

    print("\n1. READING DELIVERY COUNTS")

    counts_by_cep, invalid_entries = load_delivery_counts(
        bases
    )

    print(
        f"Unique CEPs in input: "
        f"{len(counts_by_cep):,}"
    )

    # --------------------------------------
    # 2. CONNECT TO DATABASE
    # --------------------------------------

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    try:

        # ----------------------------------
        # 3. LOAD PHYSICAL BASE LOCATIONS
        # ----------------------------------

        print(
            "\n2. LOADING PHYSICAL BASE LOCATIONS"
        )

        base_locations = load_base_locations(
            cursor,
            bases
        )

        # ----------------------------------
        # 4. ASSIGN CEP OWNERSHIP AND FILTER
        # ----------------------------------

        print(
            "\n3. ASSIGNING CEP OWNERSHIP "
            "AND APPLYING FILTERS"
        )

        (
            assigned,
            low_frequency,
            tied,
            distance_filtered,
            distance_unavailable
        ) = assign_cep_ownership(
            cursor,
            counts_by_cep,
            base_locations
        )

        # Record the final owner of each assigned CEP.
        assigned_owner_by_cep = {
            item["cep"]: name
            for name, items in assigned.items()
            for item in items
        }

        assigned_total = sum(
            len(items)
            for items in assigned.values()
        )

        print(
            f"\nCEPs assigned to a base: "
            f"{assigned_total:,}"
        )

        print(
            f"CEPs below minimum frequency: "
            f"{len(low_frequency):,}"
        )

        print(
            f"CEPs tied between bases: "
            f"{len(tied):,}"
        )

        print(
            f"CEPs excluded by distance: "
            f"{len(distance_filtered):,}"
        )

        print(
            f"CEPs excluded because distance "
            f"could not be checked: "
            f"{len(distance_unavailable):,}"
        )

        for name in names:

            print(
                f"    {name}: "
                f"{len(assigned.get(name, [])):,} "
                "assigned CEPs"
            )

        # ----------------------------------
        # 5. READ ALL ASSIGNED CEP COORDINATES
        # ----------------------------------

        print(
            "\n4. READING ALL ASSIGNED CEP COORDINATES"
        )

        points_by_base = {}
        included_ceps_by_base = {}
        removed_ceps_by_base = {}
        database_stats_by_base = {}

        unmatched = []

        for name in names:

            assigned_items = assigned.get(name, [])

            assigned_ceps = {
                item["cep"]
                for item in assigned_items
            }

            print(
                f"\n{name}: "
                f"{len(assigned_ceps):,} assigned CEPs"
            )

            if not assigned_ceps:

                points_by_base[name] = []

                included_ceps_by_base[name] = set()

                removed_ceps_by_base[name] = set()

                database_stats_by_base[name] = {
                    "address_records": 0,
                    "unique_coordinates": 0
                }

                continue

            address_points, address_records = get_address_points(
                cursor,
                assigned_ceps
            )

            represented_ceps = set()

            for point in address_points:

                represented_ceps.update(
                    point["ceps"]
                )

            missing_ceps = (
                assigned_ceps - represented_ceps
            )

            assigned_item_lookup = {
                item["cep"]: item
                for item in assigned_items
            }

            for cep in sorted(missing_ceps):

                item = assigned_item_lookup.get(cep)

                unmatched.append({
                    "cep": cep,
                    "owner": name,
                    "count": (
                        item["count"]
                        if item
                        else 0
                    )
                })

            points_by_base[name] = address_points

            included_ceps_by_base[name] = represented_ceps

            removed_ceps_by_base[name] = missing_ceps

            database_stats_by_base[name] = {
                "address_records": address_records,
                "unique_coordinates": len(address_points)
            }

            print(
                f"    Address records read: "
                f"{address_records:,}"
            )

            print(
                f"    Unique coordinates: "
                f"{len(address_points):,}"
            )

            print(
                f"    CEPs represented: "
                f"{len(represented_ceps):,}"
            )

            print(
                f"    CEPs not found in database: "
                f"{len(missing_ceps):,}"
            )

        # ----------------------------------
        # 6. BUILD INITIAL COVERAGE HULLS
        # ----------------------------------

        print(
            "\n5. BUILDING INITIAL COVERAGE POLYGONS"
        )

        base_hulls = {}

        for name in names:

            selected_points = points_by_base[name]

            if len(selected_points) < 3:

                print(
                    f"WARNING: {name} has fewer than "
                    "3 unique coordinates. "
                    "No initial polygon created."
                )

                continue

            hull = make_coverage_geometry(
                selected_points
            )

            if hull is None:

                print(
                    f"WARNING: Could not create coverage "
                    f"geometry for {name}."
                )

                continue

            base_hulls[name] = hull

            print(
                f"{name}: initial coverage created from "
                f"{len(selected_points):,} coordinates | "
                f"{len(polygon_only(hull)):,} polygon part(s)"
            )

        if not base_hulls:

            raise ValueError(
                "No coverage polygons could be created."
            )

        # ----------------------------------
        # 7. CREATE ADDRESS-BASED OWNERSHIP
        # ----------------------------------

        print(
            "\n6. PREPARING ADDRESS-BASED TERRITORIES"
        )

        seed_owners, tied_coordinates = (
            build_address_seed_owners(
                points_by_base,
                assigned
            )
        )

        print(
            f"Unique address coordinates: "
            f"{len(seed_owners):,}"
        )

        print(
            f"Coordinates tied between bases: "
            f"{tied_coordinates:,}"
        )

        # ----------------------------------
        # 8. PREVENT POLYGON OVERLAP
        # ----------------------------------

        print(
            "\n7. PREVENTING OVERLAPPING COVERAGE"
        )

        final_polygons, unassigned_cells = (
            build_non_overlapping_coverage(
                base_hulls,
                seed_owners,
                names
            )
        )

        # ----------------------------------
        # 8.5. FINAL BORDER CEP RECOVERY
        # ----------------------------------

        final_polygons = recover_uncovered_border_ceps(
            final_polygons,
            points_by_base,
            assigned,
            seed_owners,
            names
        )

        # ----------------------------------
        # 8.6. FINAL ENCLOSED COVERAGE CORRECTION
        # ----------------------------------

        final_polygons = correct_enclosed_coverage(
            final_polygons,
            names
        )

        if not any(
            polygon is not None
            and not polygon.is_empty
            for polygon in final_polygons.values()
        ):

            raise ValueError(
                "No final coverage polygons remain."
            )

        # ----------------------------------
        # 9. WRITE GEOJSON
        # ----------------------------------

        print(
            "\n8. WRITING GEOJSON"
        )

        features = []

        for name in names:

            polygon = final_polygons.get(name)

            if polygon is None or polygon.is_empty:
                continue

            included = included_ceps_by_base[name]

            removed = removed_ceps_by_base[name]

            polygon_part_count = len(
                polygon_only(polygon)
            )

            # --------------------------------------
            # DELIVERY STATISTICS
            # --------------------------------------

            # Lower limit: packages from CEPs currently
            # assigned to this base.
            total_packages = sum(
                item["count"]
                for item in assigned.get(name, [])
            )

            # Find CEPs originally listed under this base
            # but assigned to a different base.
            ceps_not_from_base = {
                cep
                for cep, base_counts in counts_by_cep.items()
                if (
                    name in base_counts
                    and assigned_owner_by_cep.get(cep) is not None
                    and assigned_owner_by_cep[cep] != name
                )
            }

            # Count the packages originally reported by this base
            # for those CEPs.
            packages_from_other_base_ceps = sum(
                counts_by_cep[cep][name]
                for cep in ceps_not_from_base
            )

            # Upper limit: current total plus packages from
            # CEPs assigned to other bases.
            actual_total_packages = (
                total_packages
                + packages_from_other_base_ceps
            )

            # Daily averages.
            estimated_packages_per_day = (
                total_packages / period_days
                if period_days > 0
                else 0
            )

            actual_packages_per_day = (
                actual_total_packages / period_days
                if period_days > 0
                else 0
            )

            estimated_packages_per_day = (
                total_packages / period_days
                if period_days > 0
                else 0
            )

            features.append({
                "type": "Feature",

                "properties": {
                    "name": name,
                    "type": "coverage",

                    "cep_count": len(included),

                    "ceps_included": len(included),

                    "cep_ranges": get_cep_ranges(assigned.get(name, [])),

                    "ceps_removed": len(removed),

                    "address_point_count": len(
                        points_by_base[name]
                    ),

                    "cluster_count": polygon_part_count,

                    "polygon_part_count": polygon_part_count,

                    # No artificial two-area limit.
                    "max_coverage_areas": MAX_COVERAGE_AREAS,
                    
                    "minimum_deliveries": (
                        MINIMUM_DELIVERIES_TO_KEEP
                    ),

                    "low_frequency_max_deliveries": (
                        LOW_FREQUENCY_MAX_DELIVERIES
                    ),

                    "low_frequency_max_distance_km": (
                        LOW_FREQUENCY_MAX_DISTANCE_KM
                    ),

                    "period_days": period_days,

                    # Package range
                    "total_packages": total_packages,

                    "actual_total_packages": actual_total_packages,

                    "packages_from_other_base_ceps": (
                        packages_from_other_base_ceps
                    ),

                    "ceps_not_from_base": len(
                        ceps_not_from_base
                    ),

                    # Daily package range
                    "estimated_packages_per_day": round(
                        estimated_packages_per_day,
                        2
                    ),

                    "actual_packages_per_day": round(
                        actual_packages_per_day,
                        2
                    ),

                    "data_period": "2026-11-15 to 2026-11-30",
                },

                "geometry": mapping(polygon)
            })

            print(
                f"{name}: coverage | "
                f"{len(included):,} included CEPs | "
                f"{len(removed):,} not found in database | "
                f"{polygon_part_count:,} displayed area(s)"
            )

        # ----------------------------------
        # 10. ADD PHYSICAL BASE MARKERS
        # ----------------------------------

        print(
            "\n9. ADDING BASE MARKERS"
        )

        for name, location in base_locations.items():

            features.append({
                "type": "Feature",

                "properties": {
                    "name": name,
                    "type": "base"
                },

                "geometry": mapping(
                    Point(
                        location["longitude"],
                        location["latitude"]
                    )
                )
            })

        # ----------------------------------
        # 11. SAVE GEOJSON
        # ----------------------------------

        geojson = {
            "type": "FeatureCollection",
            "features": features
        }

        with open(
            OUTPUT_FILE,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                geojson,
                file,
                ensure_ascii=False
            )

        # ----------------------------------
        # 12. FINAL DIAGNOSTICS
        # ----------------------------------

        print(
            "\n======================================"
        )

        print("MAP GENERATION COMPLETE")

        print(
            "======================================"
        )

        print(
            f"Delivery period: {period_days} days"
        )

        print(
            f"Minimum deliveries to keep: "
            f"{MINIMUM_DELIVERIES_TO_KEEP}"
        )

        print(
            f"Distance limit for "
            f"{MINIMUM_DELIVERIES_TO_KEEP}-"
            f"{LOW_FREQUENCY_MAX_DELIVERIES} deliveries: "
            f"{LOW_FREQUENCY_MAX_DISTANCE_KM} km"
        )

        print(
            "6+ deliveries: no distance restriction"
        )

        print(
            f"Input CEPs: {len(counts_by_cep):,}"
        )

        print(
            f"Assigned CEPs: {assigned_total:,}"
        )

        print(
            f"Low-frequency CEPs: {len(low_frequency):,}"
        )

        print(
            f"Tied CEPs: {len(tied):,}"
        )

        print(
            f"Distance-filtered CEPs: "
            f"{len(distance_filtered):,}"
        )

        print(
            f"Distance unavailable: "
            f"{len(distance_unavailable):,}"
        )

        print(
            f"Unmatched CEPs: {len(unmatched):,}"
        )

        print(
            f"Tied address coordinates: "
            f"{tied_coordinates:,}"
        )

        print(
            f"Unassigned Voronoi cells: "
            f"{unassigned_cells:,}"
        )

        print(
            f"Coverage polygons created: "
            f"{sum(1 for p in final_polygons.values() if p is not None)}"
        )

        print(
            f"Base markers: {len(base_locations)}"
        )

        print("\nRESULT BY BASE")

        for name in names:

            assigned_count = len(
                assigned.get(name, [])
            )

            included_count = len(
                included_ceps_by_base[name]
            )

            removed_count = len(
                removed_ceps_by_base[name]
            )

            stats = database_stats_by_base[name]

            print(f"\n{name}")

            print(
                f"    Assigned by frequency and filters: "
                f"{assigned_count:,}"
            )

            print(
                f"    Represented in database: "
                f"{included_count:,}"
            )

            print(
                f"    Not found in database: "
                f"{removed_count:,}"
            )

            print(
                f"    Address records: "
                f"{stats['address_records']:,}"
            )

            print(
                f"    Unique coordinates: "
                f"{stats['unique_coordinates']:,}"
            )

            polygon = final_polygons.get(name)

            if polygon is not None:

                print(
                    f"    Displayed polygon areas: "
                    f"{len(polygon_only(polygon)):,}"
                )

        print(
            f"\nSaved to: {OUTPUT_FILE}"
        )

        # ----------------------------------
        # 13. TIE REPORT
        # ----------------------------------

        if tied:

            print("\nCEPs REQUIRING TIE REVIEW")

            for item in tied[:50]:

                print(
                    f"{item['cep']} | "
                    f"{item['count']} deliveries | "
                    f"{', '.join(item['bases'])}"
                )

        # ----------------------------------
        # 14. LOW-FREQUENCY REPORT
        # ----------------------------------

        if low_frequency:

            print("\nSAMPLE LOW-FREQUENCY CEPs")

            for item in low_frequency[:20]:

                print(
                    f"{item['cep']} | "
                    f"{item['counts']}"
                )

        # ----------------------------------
        # 15. DISTANCE-FILTERED REPORT
        # ----------------------------------

        if distance_filtered:

            print("\nSAMPLE DISTANCE-FILTERED CEPs")

            for item in distance_filtered[:50]:

                print(
                    f"{item['cep']} | "
                    f"{item['base']} | "
                    f"{item['count']} deliveries | "
                    f"{item['distance_km']} km"
                )

        # ----------------------------------
        # 16. DISTANCE-UNAVAILABLE REPORT
        # ----------------------------------

        if distance_unavailable:

            print(
                "\nCEPs EXCLUDED: DISTANCE UNAVAILABLE"
            )

            for item in distance_unavailable[:30]:

                print(
                    f"{item['cep']} | "
                    f"{item['base']} | "
                    f"{item['count']} deliveries"
                )

        # ----------------------------------
        # 17. UNMATCHED CEP REPORT
        # ----------------------------------

        if unmatched:

            print("\nSAMPLE UNMATCHED CEPs")

            for item in unmatched[:30]:

                print(
                    f"{item['cep']} | "
                    f"{item['owner']} | "
                    f"{item['count']} deliveries"
                )

        print("\nIMPORTANT")

        print(
            "CEP ownership is determined exclusively "
            "by highest delivery frequency."
        )

        print(
            "CEPs with only 1 delivery are excluded."
        )

        print(
            "CEPs with 2-5 deliveries must be within "
            f"{LOW_FREQUENCY_MAX_DISTANCE_KM} km "
            "of their winning base."
        )

        print(
            "CEPs with 6 or more deliveries are kept "
            "regardless of distance."
        )

        print(
            "A distance-filtered CEP is never reassigned."
        )

        print(
            "Tied highest-frequency CEPs remain unassigned."
        )

        print(
            "No clustering or largest-cluster selection "
            "is applied."
        )

        print(
            "All available CNEFE coordinates for assigned "
            "CEPs are used as address reference points."
        )

        print(
            "Coverage overlap is resolved using the "
            "ownership of delivery-address coordinates."
        )

        print(
            "Physical base locations do not determine "
            "coverage boundaries."
        )

        print(
            "No maximum polygon-area limit is applied."
        )

        print(
            "Tied address coordinates are left unassigned."
        )

    finally:

        connection.close()


if __name__ == "__main__":
    main()