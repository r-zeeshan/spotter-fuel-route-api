"""Build data/us_places.csv (city, state, lat, lon) from the Census 2024 place gazetteer.

Usage: python scripts/build_places.py 2024_Gaz_place_national.txt 2024_Gaz_cousubs_national.txt
(places take priority: list them first)
"""
import csv
import re
import sys

SUFFIX = re.compile(
    r"\s+(city and borough|consolidated government.*|metropolitan government.*|unified government.*|"
    r"urban county|city|town|township|village|borough|CDP|CCD|municipality|comunidad|zona urbana|"
    r"plantation|corporation|charter township|unorganized territory|precinct|district|gore|grant|location|purchase)$",
    re.I,
)


def norm(name: str) -> str:
    name = SUFFIX.sub("", name.strip()).split(" (")[0]
    return normalize_city(name)


def normalize_city(name: str) -> str:
    name = re.sub(r"\bSaint(e)?\b", "St", name.strip(), flags=re.I)
    name = re.sub(r"\bMc (?=\w)", "Mc", name, flags=re.I)
    name = re.sub(r"\bFort\b", "Ft", name, flags=re.I)
    name = re.sub(r"\bMount\b", "Mt", name, flags=re.I)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", name.lower().replace("-", " "))).strip()


# Census "internal points" that fall in open water or far from any road (San Francisco's is in the
# Pacific). Found by snapping every place to the road network; replaced with the city centre.
CORRECTIONS = {
    ("san francisco", "CA"): ("37.7749", "-122.4194"),
    ("corpus christi", "TX"): ("27.8006", "-97.3964"),
    ("avondale", "AZ"): ("33.4356", "-112.3496"),
    ("magna", "UT"): ("40.7091", "-112.1016"),
    ("anchorage", "AK"): ("61.2176", "-149.8997"),
    ("juneau", "AK"): ("58.3019", "-134.4197"),
    ("honolulu", "HI"): ("21.3069", "-157.8583"),
}

rows = {}
for path in sys.argv[1:]:
    with open(path, encoding="latin-1") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            r = {k.strip(): v.strip() for k, v in r.items()}
            land = float(r["ALAND"])
            if land == 0:
                continue
            base = SUFFIX.sub("", r["NAME"]).split(" (")[0]
            # aliases: "Nashville-Davidson" -> "Nashville", "Boise City" -> "Boise"
            names = [norm(r["NAME"]), normalize_city(base.split("-")[0]), normalize_city(re.sub(r" City$", "", base))]
            for rank, name in enumerate(dict.fromkeys(names)):
                key = (name, r["USPS"])
                prio = (sys.argv.index(path), rank, -land)  # places > townships, exact > alias, bigger wins
                if name and (key not in rows or prio < rows[key][2]):
                    rows[key] = (r["INTPTLAT"], r["INTPTLONG"], prio)

rows |= CORRECTIONS

with open("data/us_places.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["city", "state", "lat", "lon"])
    for (city, st), (lat, lon, *_) in sorted(rows.items()):
        w.writerow([city, st, lat, lon])
print(len(rows), "places")
