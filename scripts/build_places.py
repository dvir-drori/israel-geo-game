#!/usr/bin/env python3
"""Build data/places.json for the game.

Sources
  * OpenStreetMap through the Overpass API (ODbL): settlements, streams, points of interest.
  * The CBS settlements file on data.gov.il: populations that OSM is missing.

Only the standard library is used, so the GitHub Action needs no install step.

  python scripts/build_places.py                 # fetch everything and write data/places.json
  python scripts/build_places.py --cache DIR     # keep raw responses in DIR and reuse them
"""
import argparse
import heapq
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

OVERPASS = "https://overpass-api.de/api/interpreter"
DATAGOV = "https://data.gov.il/api/3/action/"
CBS_PACKAGE = "localities-in-israel"
USER_AGENT = "israel-geo-game-build/1.0"
OUT = Path(__file__).resolve().parent.parent / "data" / "places.json"

AREA = 'area["ISO3166-1"="IL"][admin_level=2]->.a;'
QUERIES = {
    "border": '[out:json][timeout:180];relation["ISO3166-1"="IL"][admin_level=2];out geom;',
    "settlements": f'[out:json][timeout:240];{AREA}'
        'nwr[place~"^(city|town|village|hamlet)$"]["name:he"](area.a);out center tags;',
    "outlines": f'[out:json][timeout:300];{AREA}'
        'way[place~"^(city|town|village|hamlet)$"]["name:he"](area.a);out tags geom;'
        'relation[place~"^(city|town|village|hamlet)$"]["name:he"](area.a);out geom;'
        'relation[boundary=administrative][admin_level~"^(8|9|10)$"]["name:he"](area.a);out geom;',
    "streams": f'[out:json][timeout:300];{AREA}'
        'way[waterway~"^(river|stream)$"]["name:he"](area.a);out tags geom;'
        'relation[waterway~"^(river|stream)$"]["name:he"](area.a);out geom;',
    "poi": f'[out:json][timeout:300];{AREA}('
        'nwr[natural~"^(peak|spring|valley)$"]["name:he"](area.a);'
        'nwr[historic~"^(archaeological_site|castle|fort)$"]["name:he"](area.a);'
        'nwr[tourism~"^(attraction|viewpoint)$"]["name:he"](area.a);'
        'nwr[place=island]["name:he"](area.a);'
        'nwr[geological]["name:he"](area.a););out center tags;',
}

EASY, MEDIUM, HARD = 1, 2, 3
MIN_PER_TIER = 40
EASY_STREAMS = 15
SIMPLIFY_KM = 0.1       # Douglas-Peucker tolerance
GAP_KM = 3.0            # bridge holes between pieces of the same stream (reservoirs, culverts)

# Very well known sites, always "easy". Each entry lists spellings that OSM may use.
FAMOUS = [
    ["פסגת החרמון בישראל", "הר חרמון", "החרמון"], ["הר תבור"], ["הר מירון"], ["קרן הכרמל"], ["הר ארבל"],
    ["הר בנטל"], ["מצדה"], ["מכתש רמון"], ["המכתש הגדול"], ["המכתש הקטן"], ["עמק החולה"],
    ["תל מגידו", "גן לאומי תל מגידו"], ["תל חצור"], ["נמל קיסריה", "גן לאומי קיסריה"], ["מבצר נמרוד"],
    ["כוכב הירדן"], ["עבדת"], ["עין עבדת"], ["בית גוברין"], ["ראש הנקרה"], ["הר הזיתים"],
    ["הגנים הבהאים", "הגנים הבהאיים"],
]

# Names that say what a thing is but not which one.
GENERIC = set("""
תצפית מצפור מצפה מעיין מעין עין באר בור בורות חורבה חורבות חרבה חורבת עתיקות עתיק עתיקה אתר ארכאולוגי ארכיאולוגי
מבצר מצודה מצד טירה תל גבעה הר פסגה עמק נחל אי מערה מערות מערת קבר קברים קברי מפל בריכה ברכה ברכת גת גתות יקב
בית בד כנסת כנסיה כנסייה מסגד מגדל שמירה אנדרטה פסל מוזיאון גן לאומי פארק יער נוף נופים נקודת נקודה ים הים
פינת חי לול כניסה יציאה חניון מנזר טחנה טחנת קמח שרידים שרידי מבנה מבנים רומי רומית רומאי צלבני ביזנטי ביזנטית
תחנה תחנת רכבת גשר אמת אמה מים המים מקווה פילבוקס עמדה עמדת בונקר מוצב ישן ישנה המעיין התצפית המצפור המצפה
הגבעה הר גיאולוגי גיאולוגית תופעה סלע סלעים מחצבה מאובן מאובנים צפון דרום מזרח מערב צפוני דרומי מזרחי מערבי
ספריית ספריה שביל ישראל סדק סדקים דולינה קמט דייק שכבה שכבות גיר קיר אמוניט אמוניטים אומניטים מאובני ציורי ציור
חרוטות חריטות קבורה נקרופוליס טומולוס טומולוסים רוגם רוגמים מחצבות תאטרון תיאטרון אמפיתאטרון סביל ארמון חווה חוות
חקלאית חקלאי קדום קדומה קדומים פסיפס כתובת אבן מיל נבטי נבטית של ריסוק בסיס פינתי מנהלה משוכללת אגם מאגר מרפסת
פרטי פרטית מדרגות טנק סורי כתישה מרחצאות רומיים שער שוק מרכז מבקרים סקייטפארק מרינה מזרקה מזרקת פארק מים ואש הארכאולוגי בריכות מעיינות עיינות עינות מפלים מצוק צוק
""".split())


# ---------------------------------------------------------------- fetching

def http_json(url, data=None, tries=14, what=""):
    """GET/POST with patient retries: the public Overpass server often answers 429/502/504."""
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=360) as r:
                payload = json.load(r)
            # Overpass reports a timeout or lack of memory as 200 + "remark"
            if "runtime error" in str(payload.get("remark", "")):
                raise ValueError(payload["remark"])
            return payload
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as e:
            if attempt == tries:
                raise SystemExit(f"{what}: gave up after {tries} attempts: {e}")
            wait = min(20 * attempt, 120)
            print(f"  {what}: {e}; retry {attempt}/{tries - 1} in {wait}s", flush=True)
            time.sleep(wait)


def cached(cache, name, fetch):
    path = cache / f"{name}.json" if cache else None
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    print(f"fetching {name} ...", flush=True)
    data = fetch()
    if path:
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def fetch_overpass(name):
    body = urllib.parse.urlencode({"data": QUERIES[name]}).encode()
    elements = http_json(OVERPASS, body, what=name)["elements"]
    if not elements:
        raise SystemExit(f"{name}: Overpass returned nothing")
    time.sleep(5)
    return elements


def fetch_cbs():
    """Newest yearly settlements file that has a population column."""
    pkg = http_json(DATAGOV + "package_show?id=" + CBS_PACKAGE, tries=4, what="cbs")["result"]
    years = []
    for r in pkg["resources"]:
        m = re.search(r"20\d\d", r["name"])
        if m and r.get("datastore_active"):
            years.append((int(m.group()), r["id"]))
    for year, rid in sorted(years, reverse=True):
        rows = http_json(f"{DATAGOV}datastore_search?resource_id={rid}&limit=10000", tries=4, what=f"cbs {year}")["result"]["records"]
        cols = list(rows[0]) if rows else []
        pop = next((c for c in cols if "אוכלוסי" in c and ("סך" in c or "סה" in c)), None)
        name = next((c for c in cols if c.strip() == "שם יישוב"), None)
        code = next((c for c in cols if c.strip() == "סמל יישוב"), None)
        coord = next((c for c in cols if "קואורדינטות" in c), None)
        if pop and name and code:
            return {"year": year, "rows": [
                {"name": str(r[name]).strip(), "code": str(r[code]).strip(), "pop": to_int(r[pop]),
                 "itm": str(r.get(coord) or "")} for r in rows]}
    raise SystemExit("cbs: no yearly file with a population column")


# ---------------------------------------------------------------- text

FINALS = str.maketrans("ךםןףץ", "כמנפצ")


def norm(s):
    """Same normalisation as norm() in index.html."""
    s = re.sub(r"[\u0591-\u05C7]", "", s)
    s = re.sub(r"['\"׳״`’‘]", "", s)
    s = re.sub(r"[-–—־_.,]", " ", s).translate(FINALS)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"[הא](?= |$)", "", s)
    return re.sub(r"[יו ]", "", s)


def light(s):
    """Same spelling, ignoring only hyphens, spaces and the style of quote marks."""
    s = re.sub(r"[׳`’‘]", "'", s).replace("״", '"')
    return re.sub(r"[\-–—־\s]", "", s)


def lev(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def clean(s):
    s = re.sub(r"[\u0591-\u05BD\u05BF-\u05C7\u200e\u200f\u202a-\u202e]", "", s or "")
    s = re.sub(r"[׳`’‘]", "'", s.replace("\u05be", "-"))
    return re.sub(r"\s+", " ", re.sub(r"[״“”]", '"', s)).strip()


def to_int(v):
    s = re.sub(r"[,\s]", "", str(v if v is not None else ""))
    return int(float(s)) if re.fullmatch(r"\d+(\.\d+)?", s) else None


def alts(tags):
    out = []
    for key in ("alt_name:he", "old_name:he", "short_name:he"):
        out += [clean(x) for x in tags.get(key, "").split(";")]
    return [a for a in out if a]


def usable(name):
    return len(name) >= 2 and not re.search(r"[()\[\]/;\d]|^\"|^.?ישוב בדואי$", name) and bool(re.search(r"[א-ת]", name))


def is_generic(name):
    words = re.split(r"[\s\-]+", name)
    return all(len(w) < 2 or w in GENERIC or (w[0] == "ה" and w[1:] in GENERIC) for w in words)


# ---------------------------------------------------------------- geometry

def km(a, b):
    dlat, dlon = math.radians(b[0] - a[0]), math.radians(b[1] - a[1])
    h = math.sin(dlat / 2) ** 2 + math.cos(math.radians(a[0])) * math.cos(math.radians(b[0])) * math.sin(dlon / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def itm_to_wgs(e, n):
    """Israeli Transverse Mercator to WGS84. Good to ~100 m, enough to tell settlements apart."""
    a, f = 6378137.0, 1 / 298.257222101
    e2 = f * (2 - f)
    k0, lat0, lon0 = 1.0000067, math.radians(31.7343936111), math.radians(35.2045169444)

    def arc(p):
        return a * ((1 - e2 / 4 - 3 * e2 ** 2 / 64) * p - (3 * e2 / 8 + 3 * e2 ** 2 / 32) * math.sin(2 * p)
                    + (15 * e2 ** 2 / 256) * math.sin(4 * p))
    x, target = (e - 219529.584) / k0, arc(lat0) + (n - 626907.39) / k0
    p = lat0
    for _ in range(6):
        p += (target - arc(p)) / a
    s, c, t = math.sin(p), math.cos(p), math.tan(p)
    nu = a / math.sqrt(1 - e2 * s * s)
    rho = a * (1 - e2) / (1 - e2 * s * s) ** 1.5
    lat = p - t * x * x / (2 * rho * nu)
    lon = lon0 + (x / nu - x ** 3 / (6 * nu ** 3) * (nu / rho + 2 * t * t)) / c
    return math.degrees(lat), math.degrees(lon)


def point_of(el):
    c = el.get("center", el)
    return (c["lat"], c["lon"])


def make_inside(border):
    """Even-odd test against every segment of the country boundary."""
    segs = []
    for rel in border:
        for m in rel.get("members", []):
            if m["type"] == "way" and m.get("role") in ("outer", "inner", ""):
                g = [(p["lat"], p["lon"]) for p in m.get("geometry", []) if p]
                segs += zip(g, g[1:])
    if len(segs) < 100:
        raise SystemExit("border: no usable geometry")

    rows = defaultdict(list)      # segments by 0.01 degree latitude band
    for seg in segs:
        lo, hi = sorted((seg[0][0], seg[1][0]))
        for band in range(int(lo * 100), int(hi * 100) + 1):
            rows[band].append(seg)

    def inside(pt):
        y, x = pt
        hit = False
        for (y1, x1), (y2, x2) in rows[int(y * 100)]:
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                hit = not hit
        return hit
    return inside


def simplify(line, tol):
    """Douglas-Peucker in a local flat projection (km)."""
    k = math.cos(math.radians(line[0][0])) * 111.32
    pts = [(p[1] * k, p[0] * 110.57) for p in line]
    keep, stack = {0, len(pts) - 1}, [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        (x1, y1), (x2, y2) = pts[i], pts[j]
        dx, dy = x2 - x1, y2 - y1
        d2 = dx * dx + dy * dy
        best, at = tol, None
        for m in range(i + 1, j):
            px, py = pts[m]
            t = max(0, min(1, ((px - x1) * dx + (py - y1) * dy) / d2)) if d2 else 0
            d = math.hypot(px - x1 - t * dx, py - y1 - t * dy)
            if d > best:
                best, at = d, m
        if at is not None:
            keep.add(at)
            stack += [(i, at), (at, j)]
    return [line[i] for i in sorted(keep)]


def main_stem(ways):
    """Join all pieces that carry one stream name and return the longest continuous course.

    Pieces are cut where they touch, small gaps are bridged, loops are dropped (minimum
    spanning tree), and the longest path of the biggest remaining tree is the stream.
    Side branches with the same name and namesakes elsewhere in the country fall away.
    """
    uses = Counter(p for w in ways for p in set(w))
    edges = []
    for w in ways:
        start = 0
        for i in range(1, len(w)):
            if i == len(w) - 1 or uses[w[i]] > 1:
                piece = w[start:i + 1]
                if piece[0] != piece[-1]:
                    edges.append((sum(km(a, b) for a, b in zip(piece, piece[1:])), piece))
                start = i
    parent = {}

    def find(v):
        parent.setdefault(v, v)
        while parent[v] != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v
    tree = defaultdict(list)

    def link(length, piece):
        a, b = piece[0], piece[-1]
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        parent[ra] = rb
        tree[a].append((b, length, piece))
        tree[b].append((a, length, piece[::-1]))
    for length, piece in sorted(edges, key=lambda e: e[0]):
        link(length, piece)
    nodes = list(tree)
    gaps = []
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            if abs(a[0] - b[0]) < 0.03 and abs(a[1] - b[1]) < 0.035 and find(a) != find(b):
                d = km(a, b)
                if d <= GAP_KM:
                    gaps.append((d, [a, b]))
    for length, piece in sorted(gaps, key=lambda e: e[0]):
        link(length, piece)

    def farthest(src):
        dist, prev, heap = {src: 0.0}, {}, [(0.0, src)]
        while heap:
            d, v = heapq.heappop(heap)
            for u, length, piece in tree[v]:
                if u not in dist:
                    dist[u] = d + length
                    prev[u] = (v, piece)
                    heapq.heappush(heap, (dist[u], u))
        end = max(dist, key=dist.get)
        return end, dist[end], prev, dist
    best, seen = (0.0, []), set()
    for v in nodes:
        if v in seen:
            continue
        a, _, _, reached = farthest(v)
        seen |= set(reached)
        b, length, prev, _ = farthest(a)
        if length > best[0]:
            line, cur = [], b
            while cur != a:
                cur, piece = prev[cur]
                line = piece[:-1] + line if line else piece[:]
            best = (length, line)
    return best


def rings_of(el):
    """Closed rings (outer and inner) of a way or multipolygon, or None when it does not close."""
    if el["type"] == "way":
        parts = [el.get("geometry", [])]
    else:
        parts = [m.get("geometry", []) for m in el.get("members", [])
                 if m["type"] == "way" and m.get("role") in ("outer", "inner", "")]
    parts = [[(p["lat"], p["lon"]) for p in g if p] for g in parts]
    parts, rings = [g for g in parts if len(g) > 1], []
    while parts:
        ring = parts.pop()
        while ring[0] != ring[-1]:
            for i, g in enumerate(parts):
                if ring[-1] in (g[0], g[-1]):
                    ring = ring + (g if g[0] == ring[-1] else g[::-1])[1:]
                    parts.pop(i)
                    break
            else:
                return None
        rings.append(ring)
    return rings or None


def ring_km2(ring):
    k = math.cos(math.radians(ring[0][0])) * 111.32 * 110.57
    return abs(sum(a[1] * b[0] - b[1] * a[0] for a, b in zip(ring, ring[1:]))) / 2 * k


def in_rings(pt, rings):
    y, x = pt
    return sum((a[0] > y) != (b[0] > y) and x < (b[1] - a[1]) * (y - a[0]) / (b[0] - a[0]) + a[1]
               for r in rings for a, b in zip(r, r[1:])) % 2 == 1


def make_area_finder(outlines):
    """Return find(name, alternative names, point) -> simplified outline of that settlement.

    The municipal border is preferred, being the largest outline that carries the exact name.
    Joint councils (קדימה - צורן) are used only for a place that has no outline of its own.
    """
    shapes = []
    for el in outlines:
        name, rings = clean(el["tags"]["name:he"]), rings_of(el)
        if not rings or name.startswith("מועצה אזורית"):
            continue
        plain = re.sub(r"\(.*?\)", "", name).strip()
        parts = {norm(x) for x in [plain] + re.split(r"\s*-\s*", plain)} - {""}
        lats = [p[0] for r in rings for p in r]
        shapes.append((light(name), norm(name), plain, parts, rings, max(map(ring_km2, rings)), min(lats), max(lats)))

    def find(name, alt, pt):
        keys = {norm(n) for n in [name] + alt}
        best = None
        for lt, key, plain, parts, rings, size, lo, hi in shapes:
            if not lo - 0.01 < pt[0] < hi + 0.01:
                continue
            holds = in_rings(pt, rings)
            if lt == light(name) and (holds or min(km(pt, p) for r in rings for p in r) < 0.5):
                rank = 3
            elif holds and key in keys:
                rank = 2
            elif holds and (name.startswith(plain + " ")
                            or any(p in keys or len(p) > 2 and any(lev(p, k) <= 1 for k in keys) for p in parts)):
                rank = 1
            else:
                continue
            if best is None or (rank, size) > best[0]:
                best = ((rank, size), rings)
        if not best:
            return None
        (_, size), rings = best
        out = []
        for r in rings:
            short = simplify(r, 0.05 if size > 5 else 0.02)
            if len(short) > 3 and (ring_km2(r) > 0.02 or len(rings) == 1):
                out.append([[round(p[0], 4), round(p[1], 4)] for p in short])
        return out or None
    return find


def midpoint(line):
    half = sum(km(a, b) for a, b in zip(line, line[1:])) / 2
    for a, b in zip(line, line[1:]):
        d = km(a, b)
        if d >= half and d:
            t = half / d
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        half -= d
    return line[-1]


# ---------------------------------------------------------------- builders

def item(name, alt, kind, pt, tier, **extra):
    seen, keep = {norm(name)}, []
    for a in alt:
        if usable(a) and norm(a) not in seen:
            seen.add(norm(a))
            keep.append(a)
    out = {"name": name, "alt": keep, "type": kind, "lat": round(pt[0], 5), "lon": round(pt[1], 5)}
    out.update({k: v for k, v in extra.items() if v is not None})
    out["tier"] = tier
    return out


def build_settlements(elements, cbs, inside, area_of):
    groups = defaultdict(list)
    for el in elements:
        name = clean(el["tags"]["name:he"])
        pt = point_of(el)
        if usable(name) and inside(pt):
            groups[norm(name)].append((name, pt, el))
    # A place is usually mapped twice, as a node and as an outline. The node marks the centre.
    rank = {"node": 0, "way": 1, "relation": 2}

    by_code, by_name = {}, defaultdict(list)
    for r in cbs["rows"]:
        itm = r["itm"]
        r["pt"] = itm_to_wgs(int(itm[:-6]), int(itm[-6:])) if re.fullmatch(r"\d{12}", itm) else None
        by_code[r["code"]] = r
        # "ניר דוד (תל עמל)", "בנימינה-גבעת עדה*": also index the part before the bracket or hyphen
        plain = re.sub(r"\(.*?\)|\*", "", r["name"]).strip()
        r["keys"] = {norm(r["name"]), norm(plain), norm(re.split(r"\s*-\s*", plain)[0])} - {""}
        for k in r["keys"]:
            by_name[k].append(r)

    def same_place(a, b):
        """norm() is loose (יבנה and בניה, 5 km apart, collapse to one key), so ask for more."""
        d = km(a[1], b[1])
        qa, qb = a[2]["tags"].get("wikidata"), b[2]["tags"].get("wikidata")
        return d < 6 and light(a[0]) == light(b[0]) or d < 2.5 and not (qa and qb and qa != qb)

    def cbs_row(name, pt, els):
        key = norm(name)
        for el in els:
            row = by_code.get(el["tags"].get("ref:IL:cbs", ""))
            if row:
                return row
        for k in [key] + [norm(a) for el in els for a in alts(el["tags"])]:
            rows = [r for r in by_name.get(k, []) if r["pt"] is None or km(r["pt"], pt) < 10]
            exact = [r for r in rows if light(r["name"]) == light(name)]
            rows = exact or [r for r in rows if r["pt"] and km(r["pt"], pt) < 2.5]
            if rows:
                return max(rows, key=lambda r: r["pop"] or 0)
        # Transliteration differences (איכסל / אכסאל, עיבלין / אעבלין): accept only next door
        near = [r for r in cbs["rows"] if r["pt"] and r["pop"] and km(r["pt"], pt) < 2.5
                and (any(len(k) > 3 and lev(k, key) <= 1 for k in r["keys"])
                or name.startswith(r["name"] + " "))]
        return min(near, key=lambda r: km(r["pt"], pt)) if near else None

    out, fixed, filled, dropped = [], [], 0, 0
    for key, group in groups.items():
        # Same name, different place: keep the cluster that looks most important.
        clusters = []
        for g in sorted(group, key=lambda g: rank[g[2]["type"]]):
            home = next((c for c in clusters if same_place(c[0], g)), None)
            if home:
                home.append(g)
            else:
                clusters.append([g])
        best = defaultdict(list)
        for c in clusters:
            els = [g[2] for g in c]
            osm = max((p for p in (to_int(e["tags"].get("population")) for e in els) if p), default=None)
            row = cbs_row(c[0][0], c[0][1], els)
            best[light(c[0][0])].append((osm, row, c, els))
        dropped += len(clusters) - len(best)
        for same in best.values():
            osm, row, c, els = max(same, key=lambda b: (b[1]["pop"] or 0 if b[1] else 0, b[0] or 0, len(b[2])))
            pop = osm
            if row and row["pop"]:
                if osm is None:
                    pop, filled = row["pop"], filled + 1
                elif not 0.5 < osm / row["pop"] < 2:    # stale or mistyped OSM value
                    pop = row["pop"]
                    fixed.append(f"{c[0][0]} {osm}->{pop}")
            tier = EASY if (pop or 0) > 50000 else MEDIUM if (pop or 0) >= 5000 else HARD
            alt = [a for e in els for a in alts(e["tags"])]
            out.append(item(c[0][0], alt, "settlement", c[0][1], tier, pop=pop, area=area_of(c[0][0], alt, c[0][1])))
    print(f"settlements: {len(out)}, population from CBS {cbs['year']}: {filled}, "
          f"still unknown: {sum('pop' not in p for p in out)}, namesakes dropped: {dropped}")
    print(f"  with an outline: {sum('area' in p for p in out)}; without: "
          + ", ".join(p["name"] for p in out if "area" not in p))
    print("  OSM populations replaced (off by 2x or more): " + "; ".join(fixed))
    return out


def build_streams(elements, inside):
    def stream_key(name):
        return norm(re.sub(r"^נחל ה", "נחל ", name))
    groups, names, alt = defaultdict(dict), defaultdict(Counter), defaultdict(list)
    way_key = {el["id"]: stream_key(clean(el["tags"]["name:he"])) for el in elements if el["type"] == "way"}
    for el in elements:
        name = clean(el["tags"]["name:he"])
        if not usable(name) or is_generic(name):
            continue
        key = stream_key(name)
        names[key][name] += 1
        alt[key] += alts(el["tags"])
        if el["type"] == "way":
            parts = [(el["id"], el.get("geometry", []))]
        else:
            # Relations sometimes list other streams as members; skip ways that have their own name.
            parts = [(m["ref"], m.get("geometry", [])) for m in el.get("members", [])
                     if m["type"] == "way" and m.get("role") in ("", "main_stream")
                     and way_key.get(m["ref"], key) == key]
        for ref, geom in parts:
            line = [(p["lat"], p["lon"]) for p in geom if p]
            if len(line) > 1:
                groups[key][ref] = (name, line)
    courses = []
    for key, ways in groups.items():
        length, line = main_stem([w for _, w in ways.values()])
        if length < 1:
            continue
        on_line = set(line)
        name = max(names[key], key=lambda n: sum(len(on_line & set(w)) for m, w in ways.values() if m == n))
        courses.append((key, name, length, line))
        # A different spelling far away is a different stream, not a duplicate.
        for other in names[key]:
            if light(other) != light(name):
                length2, line2 = main_stem([w for m, w in ways.values() if m == other])
                if length2 >= 1 and min(km(p, q) for p in line2[::5] for q in line[::5]) > 5:
                    courses.append((key, other, length2, line2))
    streams = []
    for key, name, length, line in courses:
        short = simplify(line, SIMPLIFY_KM)
        ins = [inside(p) for p in short]
        within = sum(km(a, b) for a, b, p, q in zip(short, short[1:], ins, ins[1:]) if p and q)
        if within < min(10, 0.3 * length):
            continue
        mid = midpoint(line)
        if not inside(mid):     # cross-border streams: mark the nearest spot inside the country
            mid = min((p for p, ok in zip(short, ins) if ok), key=lambda p: km(p, mid))
        streams.append((length, name, alt[key], mid, short))
    streams.sort(key=lambda s: -s[0])
    out = []
    for i, (length, name, a, mid, short) in enumerate(streams):
        tier = EASY if i < EASY_STREAMS else MEDIUM if length >= 15 else HARD
        out.append(item(name, a, "stream", mid, tier, len_km=round(length, 1),
                        line=[[round(p[0], 4), round(p[1], 4)] for p in short]))
    print(f"streams: {len(out)}; longest: " + ", ".join(f"{s[1]} {s[0]:.0f}" for s in streams[:EASY_STREAMS]))
    return out


def poi_kind(t):
    if t.get("place") == "island":
        return "island"
    if "geological" in t or t.get("natural") == "valley":
        return "valley"
    if t.get("natural") in ("peak", "spring"):
        return t["natural"]
    if t.get("historic") in ("castle", "fort"):
        return "castle"
    if t.get("historic") == "archaeological_site":
        return "archaeology"
    return t.get("tourism", "attraction")


def build_poi(elements, inside, taken):
    famous = {norm(s): i for i, names in enumerate(FAMOUS) for s in names}
    groups = defaultdict(list)
    for el in elements:
        t = el["tags"]
        name, pt = clean(t["name:he"]), point_of(el)
        # attraction=* marks rides and zoo enclosures, which nobody can find on a satellite image
        if not usable(name) or is_generic(name) or "attraction" in t or "zoo" in t or not inside(pt):
            continue
        groups[norm(name)].append((name, pt, el))
    out, hit = [], {}
    for key, group in groups.items():
        wiki = lambda g: "wikidata" in g[2]["tags"] or "wikipedia" in g[2]["tags"]
        # Two different places with one name and nothing to tell them apart is an unfair question.
        noted = [g for g in group if wiki(g)]
        pool = noted or group
        if any(km(pool[0][1], g[1]) > 3 for g in pool) and key not in famous:
            continue
        if key in taken and key not in famous:
            continue
        name, pt, el = pool[0]
        tier = MEDIUM if noted else HARD
        if key in famous:
            tier = EASY
            if famous[key] in hit:
                continue
            hit[famous[key]] = name
        out.append(item(name, [a for g in pool for a in alts(g[2]["tags"])], poi_kind(el["tags"]), pt, tier))
    print(f"points of interest: {len(out)}; famous found {len(hit)}/{len(FAMOUS)}: " + ", ".join(hit.values()))
    print("  famous not in the data: " + ", ".join(n[0] for i, n in enumerate(FAMOUS) if i not in hit))
    return out


def report(places):
    kinds = sorted({p["type"] for p in places})
    print(f"\n{'':14}{'easy':>7}{'medium':>8}{'hard':>7}{'total':>8}")
    count = Counter((p["type"], p["tier"]) for p in places)
    for k in kinds:
        row = [count[k, t] for t in (EASY, MEDIUM, HARD)]
        print(f"{k:14}{row[0]:>7}{row[1]:>8}{row[2]:>7}{sum(row):>8}")
    totals = [sum(p["tier"] == t for p in places) for t in (EASY, MEDIUM, HARD)]
    print(f"{'total':14}{totals[0]:>7}{totals[1]:>8}{totals[2]:>7}{sum(totals):>8}")
    if min(totals) < MIN_PER_TIER:
        raise SystemExit(f"a tier has fewer than {MIN_PER_TIER} places; {OUT.name} was not written")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, help="directory for raw responses (for development)")
    cache = ap.parse_args().cache
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
    raw = {name: cached(cache, name, lambda n=name: fetch_overpass(n)) for name in QUERIES}
    cbs = cached(cache, "cbs", fetch_cbs)

    inside = make_inside(raw["border"])
    places = build_settlements(raw["settlements"], cbs, inside, make_area_finder(raw["outlines"]))
    places += build_streams(raw["streams"], inside)
    places += build_poi(raw["poi"], inside, {norm(p["name"]) for p in places})
    places.sort(key=lambda p: (p["tier"], p["type"], p["name"], p["lat"]))
    report(places)

    OUT.parent.mkdir(exist_ok=True)
    body = ",\n".join(json.dumps(p, ensure_ascii=False, separators=(",", ":")) for p in places)
    OUT.write_text("[\n" + body + "\n]\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.2f} MB)")


if __name__ == "__main__":
    main()
