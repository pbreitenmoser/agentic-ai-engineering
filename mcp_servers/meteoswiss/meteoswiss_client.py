"""Data access for the MeteoSwiss MCP server.

Uses only free, key-less Swiss federal open data:

* **MeteoSwiss Open Data – SwissMetNet** (collection ``ch.meteoschweiz.ogd-smn``):
  station metadata and the 10-minute measurement files ``*_t_now.csv``
  (updated every 10 minutes, timestamps in UTC).
  Docs: https://opendatadocs.meteoswiss.ch/a-data-groundbased/a1-automatic-weather-stations
* **geo.admin.ch SearchServer**: turns a Swiss place name into coordinates.
  Docs: https://api3.geo.admin.ch/services/sdiservices.html#search
* **swisstopo height service**: terrain altitude of that place, used to pick a
  station at a similar altitude. Docs: https://api3.geo.admin.ch/services/sdiservices.html#height
"""

from __future__ import annotations

import csv
import io
import math
import re
import time
import unicodedata
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import httpx

OGD_SMN_BASE_URL = "https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn"
STATIONS_URL = f"{OGD_SMN_BASE_URL}/ogd-smn_meta_stations.csv"
GEOCODER_URL = "https://api3.geo.admin.ch/rest/services/api/SearchServer"
HEIGHT_URL = "https://api3.geo.admin.ch/rest/services/height"

# Place-like result types of the geocoder (no street addresses / parcels).
_GEOCODER_ORIGINS = "gg25,zipcode,gazetteer,district,kantone"

_STATIONS_TTL_S = 24 * 3600  # station list rarely changes
_MEASUREMENT_TTL_S = 5 * 60  # files are updated every 10 minutes
_MAX_STATION_CANDIDATES = 5  # nearest stations to try if one has no data
_METRES_PER_KM_EQUIV = 100.0  # station ranking: 100 m height difference ~ 1 km
_HTTP_TIMEOUT_S = 15.0

# SwissMetNet parameter short names -> output field names (units in the name).
# Full list: ogd-smn_meta_parameters.csv
MEASUREMENT_FIELDS: dict[str, str] = {
    "tre200s0": "temperature_c",  # air temperature 2 m, current value
    "tde200s0": "dew_point_c",  # dew point 2 m, current value
    "ure200s0": "humidity_pct",  # relative humidity 2 m, current value
    "fu3010z0": "wind_speed_kmh",  # wind speed, 10-min mean
    "fu3010z1": "wind_gust_kmh",  # gust peak (1 s), 10-min maximum
    "dkl010z0": "wind_direction_deg",  # wind direction, 10-min mean
    "rre150z0": "precipitation_mm_10min",  # precipitation, 10-min total
    "sre000z0": "sunshine_min_10min",  # sunshine duration, 10-min total
    "gre000z0": "global_radiation_wm2",  # global radiation, 10-min mean
    "pp0qffs0": "pressure_qff_hpa",  # pressure reduced to sea level
    "htoauts0": "snow_depth_cm",  # snow depth (automatic)
}

# "Bern - Switzerland", "Zürich, Schweiz", "Genève (CH)" -> "Bern", "Zürich", "Genève"
_COUNTRY_SUFFIX = re.compile(
    r"[\s,;/\-–()]*\b(switzerland|schweiz|suisse|svizzera|svizra|ch)\b[\s)]*$",
    re.IGNORECASE,
)


class LocationNotFoundError(ValueError):
    """The location could not be resolved to a place in Switzerland."""


class NoDataError(RuntimeError):
    """No nearby station currently reports measurements."""


@dataclass(frozen=True)
class Station:
    abbr: str
    name: str
    canton: str
    altitude_m: float | None
    lat: float
    lon: float
    url: str


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float
    # Swiss LV03 coordinates (needed by the swisstopo height service)
    lv03_easting: float | None = None
    lv03_northing: float | None = None
    altitude_m: float | None = None


def clean_location_query(location: str) -> str:
    """Strip country suffixes and surrounding noise from a location string."""
    query = location.strip()
    while True:
        stripped = _COUNTRY_SUFFIX.sub("", query).strip(" ,;-–")
        if stripped == query or not stripped:
            return query
        query = stripped


def _fold(text: str) -> str:
    """Case-, accent- and whitespace-insensitive form: 'Zürich ' -> 'zurich'."""
    decomposed = unicodedata.normalize("NFKD", text)
    no_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(no_marks.casefold().split())


# English / foreign names the Swiss geocoder does not know.
_EXONYMS: dict[str, str] = {
    "geneva": "Genève", "geneve": "Genève", "genf": "Genève",
    "lucerne": "Luzern", "basle": "Basel", "bale": "Basel",
    "berne": "Bern", "freiburg": "Fribourg", "saint-gall": "St. Gallen",
}

# Preference among matching geocoder results (lower = better).
_PEAK_TYPES = {"alpiner gipfel", "hauptgipfel", "gipfel", "pass"}


def _match_rank(origin: str, place_type: str) -> int:
    if origin == "gg25":  # municipality
        return 0
    if origin == "gazetteer" and place_type in _PEAK_TYPES:
        return 1
    if origin == "gazetteer" and place_type in {"ort", ""}:
        return 2
    if origin == "zipcode":
        return 3
    if origin in {"district", "kantone"}:
        return 4
    return 5  # field names, buildings, rivers, ...


def _parse_geocoder_result(idx: int, result: dict) -> dict | None:
    """Extract name variants, type, canton and municipalities from a result label.

    Label examples:
      "<b>Zermatt (VS)</b>"                                  (municipality)
      "<b>Zermatt</b> (VS) - Zermatt"                        (settlement)
      "<i>Alpiner Gipfel</i> <b>Säntis</b> (AI) - Schwende-Rüte"
    """
    attrs = result.get("attrs") or {}
    if "lat" not in attrs or "lon" not in attrs:
        return None
    label = attrs.get("label", "")
    bold = re.search(r"<b>(.*?)</b>", label, re.S)
    italic = re.search(r"<i>(.*?)</i>", label, re.S)
    name = (bold.group(1) if bold else re.sub(r"<[^>]+>", "", label)).strip()
    canton_in_name = re.search(r"\(([A-Z, ]+)\)\s*$", name)
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name)  # "Bern (BE)" -> "Bern"
    display = re.sub(r"<i>.*?</i>", "", label, flags=re.S)
    display = re.sub(r"\(\s*\)", "", re.sub(r"<[^>]+>", "", display)).replace("|", " / ")
    display = " ".join(display.split()).strip(" -")
    rest = re.sub(r"<[^>]+>", "", label[bold.end():]) if bold else ""
    canton = re.search(r"\(([A-Z, ]+)\)", rest)
    municipalities = rest.split(" - ", 1)[1] if " - " in rest else ""
    return {
        "idx": idx,
        "origin": attrs.get("origin", ""),
        "type": _fold(italic.group(1)) if italic else "",
        "variants": [_fold(v) for v in name.split("|")],
        "name": _fold(name),
        "canton": (canton_in_name or canton).group(1) if (canton_in_name or canton) else "",
        "municipalities": {_fold(m) for m in municipalities.split(",") if m.strip()},
        "place": Place(
            name=display,
            lat=float(attrs["lat"]),
            lon=float(attrs["lon"]),
            # LV03 in the default response: y = easting, x = northing
            lv03_easting=attrs.get("y"),
            lv03_northing=attrs.get("x"),
        ),
    }


def _best_geocoder_match(query: str, results: list[dict]) -> Place | None:
    """Pick the best result whose *name* matches the query.

    The geocoder does fuzzy full-text search, so "Paris" returns a Swiss stream
    called "Ruisseau de Champ-Paris". We therefore require the place name (or one
    of its '|'-separated language variants) to equal the query or to start with
    it followed by a space ("Matterhorn Mont Cervin", "Rigi Kulm").

    For municipalities the geocoder returns the centroid of the municipal area,
    which can be far from (and far above) the village itself – Zermatt's centroid
    lies at ~2470 m, the village at ~1620 m. If a settlement ("Ort") with the
    same name exists *in that municipality*, its coordinates are used instead.
    """
    q = _fold(query)
    parsed = [c for i, r in enumerate(results) if (c := _parse_geocoder_result(i, r))]
    candidates = []
    for c in parsed:
        if any(v == q for v in c["variants"]):
            exactness = 0
        elif any(v.startswith(q + " ") for v in c["variants"]):
            exactness = 1
        else:
            continue
        candidates.append(((_match_rank(c["origin"], c["type"]), exactness, c["idx"]), c))
    if not candidates:
        return None
    # Type preference first, then exact over prefix match, then geocoder order.
    best = min(candidates, key=lambda item: item[0])[1]

    if best["origin"] == "gg25":
        settlements = [
            c for _, c in candidates
            if c["origin"] == "gazetteer"
            and c["type"] in {"ort", ""}
            and best["name"] in c["municipalities"]
            and (not best["canton"] or c["canton"] == best["canton"])
        ]
        if settlements:
            # Prefer the exactly named settlement ("Zermatt") over "Davos Platz".
            village = min(settlements, key=lambda c: (c["name"] != best["name"], c["idx"]))
            return Place(
                name=best["place"].name,
                lat=village["place"].lat,
                lon=village["place"].lon,
                lv03_easting=village["place"].lv03_easting,
                lv03_northing=village["place"].lv03_northing,
            )
    return best["place"]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two WGS84 points in kilometres."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _to_float(value: str | None) -> float | None:
    if value is None or value.strip() == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _decode(content: bytes) -> str:
    # MeteoSwiss OGD CSV files are Windows-1252 / Latin-1 encoded.
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


class MeteoSwissClient:
    """Async client with small in-process caches (the MCP server is long-lived)."""

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._http = http_client or httpx.AsyncClient(
            timeout=_HTTP_TIMEOUT_S,
            headers={"User-Agent": "agentic-ai-engine-meteoswiss-mcp/0.1"},
            follow_redirects=True,
        )
        self._stations: list[Station] = []
        self._stations_loaded_at = 0.0
        self._measurements: dict[str, tuple[float, dict[str, str]]] = {}

    async def aclose(self) -> None:
        await self._http.aclose()

    # ── Geocoding ────────────────────────────────────────────────────────

    async def geocode(self, location: str) -> Place:
        """Resolve a Swiss place name (town, village, mountain, …) to coordinates."""
        query = clean_location_query(location)
        query = _EXONYMS.get(_fold(query), query)
        if not query:
            raise LocationNotFoundError("Empty location.")
        resp = await self._http.get(
            GEOCODER_URL,
            params={
                "searchText": query,
                "type": "locations",
                "origins": _GEOCODER_ORIGINS,
                # default sr (LV03): attrs contain lat/lon *and* LV03 x/y
                "limit": 50,  # peaks often rank below hamlets/field names
            },
        )
        resp.raise_for_status()
        best = _best_geocoder_match(query, resp.json().get("results") or [])
        if best is None:
            raise LocationNotFoundError(
                f"'{location}' was not found in Switzerland. MeteoSwiss data covers "
                "Swiss locations only."
            )
        return replace(best, altitude_m=await self.altitude(best))

    async def altitude(self, place: Place) -> float | None:
        """Terrain height (m a.s.l.) from the swisstopo height service, or None."""
        if place.lv03_easting is None or place.lv03_northing is None:
            return None
        try:
            resp = await self._http.get(
                HEIGHT_URL,
                params={
                    "easting": place.lv03_easting,
                    "northing": place.lv03_northing,
                    "sr": "21781",
                },
            )
            resp.raise_for_status()
            return float(resp.json()["height"])
        except (httpx.HTTPError, KeyError, ValueError):
            return None  # station choice falls back to horizontal distance

    # ── Stations ─────────────────────────────────────────────────────────

    async def stations(self) -> list[Station]:
        if self._stations and time.monotonic() - self._stations_loaded_at < _STATIONS_TTL_S:
            return self._stations
        resp = await self._http.get(STATIONS_URL)
        resp.raise_for_status()
        rows = csv.DictReader(io.StringIO(_decode(resp.content)), delimiter=";")
        stations: list[Station] = []
        for row in rows:
            lat = _to_float(row.get("station_coordinates_wgs84_lat"))
            lon = _to_float(row.get("station_coordinates_wgs84_lon"))
            if lat is None or lon is None or not row.get("station_abbr"):
                continue
            stations.append(
                Station(
                    abbr=row["station_abbr"].strip(),
                    name=row.get("station_name", "").strip(),
                    canton=row.get("station_canton", "").strip(),
                    altitude_m=_to_float(row.get("station_height_masl")),
                    lat=lat,
                    lon=lon,
                    url=row.get("station_url_en", "").strip(),
                )
            )
        self._stations, self._stations_loaded_at = stations, time.monotonic()
        return stations

    async def nearest_stations(self, place: Place, n: int) -> list[tuple[Station, float]]:
        """The *n* most representative stations, with their horizontal distance (km).

        Ranking score = distance_km + |altitude difference| / 100, i.e. 100 m of
        height difference weighs like 1 km of distance. Without it, Zermatt
        (1620 m) would get the Gornergrat summit station (3130 m, 3.5 km away).
        """
        def score(station: Station, distance_km: float) -> float:
            if place.altitude_m is None or station.altitude_m is None:
                return distance_km
            return distance_km + abs(place.altitude_m - station.altitude_m) / _METRES_PER_KM_EQUIV

        ranked = sorted(
            (
                (s, haversine_km(place.lat, place.lon, s.lat, s.lon))
                for s in await self.stations()
            ),
            key=lambda item: score(*item),
        )
        return ranked[:n]

    # ── Measurements ─────────────────────────────────────────────────────

    async def latest_measurement(self, station_abbr: str) -> dict[str, str] | None:
        """Return the newest row of the station's 10-minute file (raw strings)."""
        abbr = station_abbr.lower()
        cached = self._measurements.get(abbr)
        if cached and time.monotonic() - cached[0] < _MEASUREMENT_TTL_S:
            return cached[1]
        url = f"{OGD_SMN_BASE_URL}/{abbr}/ogd-smn_{abbr}_t_now.csv"
        resp = await self._http.get(url)
        if resp.status_code != 200 or "text/csv" not in resp.headers.get("content-type", "text/csv"):
            return None
        rows = list(csv.DictReader(io.StringIO(_decode(resp.content)), delimiter=";"))
        # Rows are chronological; take the newest one that has a temperature.
        latest = next((r for r in reversed(rows) if (r.get("tre200s0") or "").strip()), None)
        if latest is not None:
            self._measurements[abbr] = (time.monotonic(), latest)
        return latest

    # ── Public API ───────────────────────────────────────────────────────

    async def current_weather(self, location: str) -> dict:
        """Current weather at the SwissMetNet station closest to *location*."""
        place = await self.geocode(location)
        for station, distance_km in await self.nearest_stations(place, _MAX_STATION_CANDIDATES):
            row = await self.latest_measurement(station.abbr)
            if row is None:
                continue
            observed = datetime.strptime(row["reference_timestamp"], "%d.%m.%Y %H:%M").replace(
                tzinfo=UTC
            )
            return {
                "location": {
                    "query": location,
                    "name": place.name,
                    "lat": round(place.lat, 5),
                    "lon": round(place.lon, 5),
                    "altitude_m": round(place.altitude_m) if place.altitude_m is not None else None,
                },
                "station": {
                    "abbr": station.abbr,
                    "name": station.name,
                    "canton": station.canton,
                    "altitude_m": station.altitude_m,
                    "distance_km": round(distance_km, 1),
                    "url": station.url,
                },
                "observed_at": observed.isoformat().replace("+00:00", "Z"),
                "data_age_minutes": int((datetime.now(UTC) - observed).total_seconds() // 60),
                "measurements": {
                    field: _to_float(row.get(param)) for param, field in MEASUREMENT_FIELDS.items()
                },
            }
        raise NoDataError(f"No MeteoSwiss station near '{place.name}' currently reports data.")
