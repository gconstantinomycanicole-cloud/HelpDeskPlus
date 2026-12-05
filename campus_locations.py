"""Building and destination fields used by ticket and equipment forms."""
import re
from affiliations import FACULTIES, OFFICES

BUILDINGS = ("Acad BLDG", "Tech BLDG", "Admin BLDG", "Civil Tech BLDG", "TE BLDG", "Others")
FIELDS = ("building", "building_other", "destination", "faculty", "office", "custom_unit", "unit")

def location_text(row):
    building = row.get("building", "")
    kind = row.get("destination", "")
    number = row.get("unit", "")
    if building not in BUILDINGS:
        raise ValueError("Choose a building.")
    if building == "Others":
        building = custom_name(row.get("building_other", ""))
    if kind == "Com Lab" and re.fullmatch(r"[0-9]{3}", number):
        return f"{building}, Com Lab {number}"
    if kind not in ("Faculty", "Office"):
        raise ValueError("Select a destination and enter its number. Computer labs use exactly three digits (e.g. 001).")
    name = row.get(kind.lower(), "")
    if name == "Others":
        name = custom_name(row.get("custom_unit", ""))
    elif name not in (FACULTIES if kind == "Faculty" else OFFICES):
        raise ValueError("Choose the faculty or office.")
    if not re.fullmatch(r"[0-9]{3}", number):
        raise ValueError("Use exactly three digits for the unit number.")
    value = f"{building}, {kind}: {name}, Unit {number}"
    if len(value) > 120:
        raise ValueError("Keep the full location within 120 characters.")
    return value

def custom_name(value):
    if not (2 <= len(value) <= 65 and value[0].isalpha() and all(c.isalnum() or c in " -()/'" for c in value)):
        raise ValueError("Specify the location using 2–65 characters, starting with a letter.")
    return value

def location_fields(text):
    building, _, tail = (text or "").partition(", ")
    if not tail:
        return {}
    known = next((b for b in BUILDINGS if b.casefold() == building.casefold()), "Others")
    row = {"building":known, "building_other":building if known == "Others" else ""}
    lab = re.fullmatch(r"Com Lab ([0-9]{1,3})", tail)
    if lab:
        return dict(row,destination="Com Lab",unit=lab[1].zfill(3))
    dest = re.fullmatch(r"(Office|Faculty): (.+), Unit ([0-9]{1,3})", tail)
    if not dest:
        return {}
    kind,name,num = dest.groups()
    listed = name in (FACULTIES if kind == "Faculty" else OFFICES)
    return dict(row,destination=kind,unit=num.zfill(3),custom_unit="" if listed else name,**{kind.lower():name if listed else "Others"})
