"""Download official DWD station KMZ files and produce forecast JSON."""
import io
import json
import math
import shutil
import zipfile
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

STATIONS = ("10326", "10320", "10325", "10426", "10324", "K1524", "K9097")
BASE = "https://opendata.dwd.de/weather/local_forecasts/mos/MOSMIX_L/single_stations"
KML = "http://www.opengis.net/kml/2.2"
DWD = "https://opendata.dwd.de/weather/lib/gml/mosmix/1.0"
NS = {"k": KML, "d": DWD}

def now():
    return datetime.now(timezone.utc).isoformat()

def num(s):
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None

def convert(v, factor=1, offset=0):
    return round(v * factor + offset, 2) if v is not None else None

def humidity(t, td):
    if t is None or td is None:
        return None
    return round(min(100, max(0, 100 * math.exp(17.62 * td / (243.12 + td) - 17.62 * t / (243.12 + t)))), 1)

def parse(raw, station):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        member = next(n for n in archive.namelist() if n.lower().endswith(".kml"))
        root = ET.fromstring(archive.read(member))
    # Normalize namespace prefixes/URIs; DWD uses both http and https variants.
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
        node.attrib = {k.rsplit("}", 1)[-1]: v for k, v in node.attrib.items()}
    issue = root.findtext(".//IssueTime")
    times = [n.text for n in root.findall(".//ForecastTimeSteps/TimeStep")]
    placemark = root.find(".//Placemark")
    if placemark is None or not times or not issue:
        raise ValueError("Incomplete DWD product")
    actual_id = placemark.findtext("name")
    if actual_id != station:
        raise ValueError(f"Unexpected station: {actual_id}")
    name = placemark.findtext("description") or station
    coords = (placemark.findtext("Point/coordinates") or "").split(",")
    series = {}
    for f in placemark.findall(".//Forecast"):
        key = f.get("elementName")
        values = (f.findtext("value") or "").split()
        if len(values) == len(times):
            series[key] = [num(v) for v in values]
    if "TTT" not in series or not any(v is not None for v in series["TTT"]):
        raise ValueError("Temperature forecast absent")
    def get(key, i):
        return series[key][i] if key in series else None
    hours = []
    for i, t in enumerate(times):
        temp = convert(get("TTT", i), offset=-273.15)
        dew = convert(get("Td", i), offset=-273.15)
        rain = get("RR1c", i)
        if rain is None:
            rain = get("RR1", i)
        hours.append(dict(time=t, temp=temp, dew=dew, humidity=humidity(temp, dew),
                          wind=convert(get("FF", i), 3.6), gust=convert(get("FX1", i), 3.6),
                          direction=get("DD", i), rain=rain, cloud=get("N", i),
                          pressure=convert(get("PPPP", i), .01)))
    if not any(datetime.fromisoformat(x["time"].replace("Z", "+00:00")) > datetime.now(timezone.utc) and x["temp"] is not None for x in hours):
        raise ValueError("No future forecast")
    return dict(station=name, id=station, elevation=num(coords[2]) if len(coords)>2 else None,
                issue=issue, fetched=now(), hours=hours, source="DWD MOSMIX-L")

def fetch(station):
    url = f"{BASE}/{station}/kml/MOSMIX_L_LATEST_{station}.kmz"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Weather-Monitor/1.0"})
        with urllib.request.urlopen(req, timeout=40) as response:
            result = parse(response.read(), station)
        Path(f"site/data/{station}.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
        print(f"OK {station}: {result['station']} {result['issue']}", flush=True)
        return station
    except Exception as exc:
        print(f"ERROR {station}: {exc}", flush=True)
        return None

if __name__ == "__main__":
    Path("site/data").mkdir(parents=True, exist_ok=True)
    shutil.copyfile("index.html", "site/index.html")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(fetch, STATIONS))
    if "10326" not in results:
        raise SystemExit("Bielefeld forecast missing; do not deploy incomplete default dashboard")
    print(f"{sum(x is not None for x in results)}/{len(STATIONS)} stations ready")
