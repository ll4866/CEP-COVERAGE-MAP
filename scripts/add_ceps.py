
import json
from pathlib import Path


MINIMUM_DELIVERIES = 2


def normalize_cep(value):
    digits = "".join(c for c in str(value) if c.isdigit())

    if len(digits) == 7:
        digits = digits.zfill(8)

    if len(digits) != 8:
        return None

    return digits


def paste_list(title):
    print(f"\nPaste {title}.")
    print("When finished, press ENTER, then Ctrl+Z, then ENTER.\n")

    lines = []

    while True:
        try:
            line = input()
            if line.strip():
                lines.append(line.strip())
        except EOFError:
            break

    return lines


# ==========================================
# BASE INFORMATION
# ==========================================

base_name = input("Base name: ").strip()

base_cep = normalize_cep(
    input("CEP of the base location: ")
)

if not base_name:
    raise ValueError("Base name cannot be empty.")

if base_cep is None:
    raise ValueError("Invalid base location CEP.")


# ==========================================
# DELIVERY CEPS
# ==========================================

cep_lines = paste_list("ALL delivery CEPs")

ceps = []
invalid_ceps = []

for line in cep_lines:
    cep = normalize_cep(line)

    if cep is None:
        invalid_ceps.append(line)
    else:
        ceps.append(cep)


# ==========================================
# DELIVERY COUNTS
# ==========================================

count_lines = paste_list(
    "ALL delivery counts, in the same order as the CEPs"
)

if len(ceps) != len(count_lines) + len(invalid_ceps):
    raise ValueError(
        "The number of CEP entries and delivery counts does not match."
    )

if invalid_ceps:
    raise ValueError(
        f"{len(invalid_ceps)} invalid CEP entries found. "
        "Correct the CEP list before saving."
    )

deliveries = []

for cep, count_text in zip(ceps, count_lines):

    try:
        count = int(count_text.replace(".", "").replace(",", ""))
    except ValueError:
        raise ValueError(
            f"Invalid delivery count: {count_text}"
        )

    if count < 0:
        raise ValueError("Delivery counts cannot be negative.")

    deliveries.append({
        "cep": cep,
        "count": count
    })


# ==========================================
# SAVE DATA
# ==========================================

output_file = Path("data/bases.json")
output_file.parent.mkdir(exist_ok=True)

if output_file.exists():
    data = json.loads(
        output_file.read_text(encoding="utf-8")
    )
else:
    data = {
        "period_days": 15,
        "minimum_deliveries": MINIMUM_DELIVERIES,
        "bases": []
    }

base = next(
    (b for b in data["bases"] if b["name"] == base_name),
    None
)

if base is None:
    base = {"name": base_name}
    data["bases"].append(base)

base["base_cep"] = base_cep
base["deliveries"] = deliveries

data["period_days"] = 15
data["minimum_deliveries"] = MINIMUM_DELIVERIES

output_file.write_text(
    json.dumps(data, ensure_ascii=False, indent=2),
    encoding="utf-8"
)


# ==========================================
# RESULTS
# ==========================================

below_minimum = sum(
    d["count"] < MINIMUM_DELIVERIES
    for d in deliveries
)

eligible = sum(
    d["count"] >= MINIMUM_DELIVERIES
    for d in deliveries
)

print("\n======================================")
print("DELIVERY DATA SAVED")
print("======================================")

print(f"Base: {base_name}")
print(f"Base location CEP: {base_cep}")
print(f"CEP entries saved: {len(deliveries)}")
print(f"Total deliveries: {sum(d['count'] for d in deliveries)}")

print(f"Minimum deliveries required: {MINIMUM_DELIVERIES}")
print(f"CEPs eligible for ownership: {eligible}")
print(f"CEPs below minimum: {below_minimum}")

print(f"\nFile: {output_file}")
