
import json
from pathlib import Path

base_name = input("Base name (e.g. ATB): ").strip()

base_cep = "".join(
    c for c in input("CEP of the base location: ").strip()
    if c.isdigit()
)

if len(base_cep) != 8:
    raise ValueError("The base location CEP must contain 8 digits.")

print("\nPaste the delivery CEP list below.")
print("When finished, press ENTER, then Ctrl+Z, then ENTER.\n")

lines = []

while True:
    try:
        lines.append(input())
    except EOFError:
        break

ceps = []

for line in lines:
    digits = "".join(c for c in line if c.isdigit())
    if len(digits) == 8:
        ceps.append(digits)

ceps = sorted(set(ceps))

output_file = Path("data/bases.json")
output_file.parent.mkdir(exist_ok=True)

if output_file.exists():
    data = json.loads(output_file.read_text(encoding="utf-8"))
else:
    data = {"bases": []}

base = next(
    (b for b in data["bases"] if b["name"] == base_name),
    None
)

if base is None:
    base = {"name": base_name}
    data["bases"].append(base)

base["base_cep"] = base_cep
base["ceps"] = ceps

output_file.write_text(
    json.dumps(data, ensure_ascii=False, indent=2),
    encoding="utf-8"
)

print(f"\nSaved base: {base_name}")
print(f"Base location CEP: {base_cep}")
print(f"Delivery CEPs: {len(ceps)}")
print(f"File: {output_file}")
