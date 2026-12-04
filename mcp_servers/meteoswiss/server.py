"""MeteoSwiss MCP server – current weather for Swiss locations.

Run it with either transport:

    # stdio (default) – started as a subprocess by an MCP client, e.g. the ADK agent
    python -m mcp_servers.meteoswiss.server

    # Streamable HTTP – standalone service (locally or on Cloud Run, honours $PORT)
    python -m mcp_servers.meteoswiss.server --transport streamable-http --port 8081
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Literal

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from mcp_servers.meteoswiss.meteoswiss_client import (
    LocationNotFoundError,
    MeteoSwissClient,
    NoDataError,
)

# stdout is the MCP channel in stdio mode – log to stderr only.
logging.basicConfig(stream=sys.stderr, level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("meteoswiss_mcp")


# ── Structured tool output ───────────────────────────────────────────────


class ResolvedLocation(BaseModel):
    query: str = Field(description="Location as requested.")
    name: str = Field(description="Matched Swiss place name.")
    lat: float
    lon: float
    altitude_m: float | None = Field(None, description="Terrain altitude of the place (m a.s.l.).")


class WeatherStation(BaseModel):
    abbr: str = Field(description="SwissMetNet station abbreviation, e.g. BER.")
    name: str
    canton: str
    altitude_m: float | None
    distance_km: float = Field(description="Horizontal distance from the requested location.")
    url: str = Field(description="MeteoSwiss station page.")


class Measurements(BaseModel):
    temperature_c: float | None = Field(None, description="Air temperature 2 m above ground (°C).")
    dew_point_c: float | None = Field(None, description="Dew point 2 m above ground (°C).")
    humidity_pct: float | None = Field(None, description="Relative humidity (%).")
    wind_speed_kmh: float | None = Field(None, description="Wind speed, 10-minute mean (km/h).")
    wind_gust_kmh: float | None = Field(None, description="Gust peak, 10-minute max (km/h).")
    wind_direction_deg: float | None = Field(None, description="Wind direction (°, 0 = north).")
    precipitation_mm_10min: float | None = Field(None, description="Precipitation, last 10 min (mm).")
    sunshine_min_10min: float | None = Field(None, description="Sunshine, last 10 min (minutes).")
    global_radiation_wm2: float | None = Field(None, description="Global radiation (W/m²).")
    pressure_qff_hpa: float | None = Field(None, description="Pressure at sea level, QFF (hPa).")
    snow_depth_cm: float | None = Field(None, description="Snow depth (cm).")


class WeatherReport(BaseModel):
    status: Literal["ok", "error"]
    message: str | None = Field(None, description="Error description if status is 'error'.")
    location: ResolvedLocation | None = None
    station: WeatherStation | None = None
    observed_at: str | None = Field(None, description="Measurement time, ISO 8601 UTC.")
    data_age_minutes: int | None = None
    measurements: Measurements | None = None
    source: str = "MeteoSwiss Open Data (SwissMetNet, 10-minute values)"


# ── Server ───────────────────────────────────────────────────────────────


_client_holder: dict[str, MeteoSwissClient] = {}


def _client() -> MeteoSwissClient:
    # One shared client (and cache) per server process.
    if "client" not in _client_holder:
        _client_holder["client"] = MeteoSwissClient()
    return _client_holder["client"]


mcp = MCPServer(
    name="meteoswiss",
    title="MeteoSwiss Current Weather",
    instructions=(
        "Provides current measured weather (temperature, wind, precipitation, …) for "
        "locations in Switzerland, from the nearest MeteoSwiss SwissMetNet station."
    ),
    version="0.1.0",
)


@mcp.tool(
    title="Current weather (MeteoSwiss)",
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, idempotentHint=True),
)
async def get_current_weather(location: str) -> WeatherReport:
    """Get the current measured weather for a location in Switzerland.

    Finds the most representative MeteoSwiss SwissMetNet weather station (close by
    and at a similar altitude) and returns its latest 10-minute measurements (temperature, humidity, wind,
    precipitation, sunshine, pressure, snow depth). Only Swiss locations are supported.

    Args:
        location: Swiss place name, e.g. "Bern", "Zermatt", "Lugano" or "Säntis".
            A country suffix such as "Bern - Switzerland" is accepted.
    """
    logger.info("get_current_weather(location=%r)", location)
    try:
        data = await _client().current_weather(location)
        return WeatherReport(status="ok", **data)
    except (LocationNotFoundError, NoDataError) as e:
        return WeatherReport(status="error", message=str(e))
    except httpx.HTTPError as e:
        logger.warning("MeteoSwiss request failed: %s", e)
        return WeatherReport(status="error", message=f"MeteoSwiss data is unavailable: {e}")


def main() -> None:
    parser = argparse.ArgumentParser(description="MeteoSwiss MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default=os.getenv("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8081")))
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run("stdio")
    else:
        # Stateless + JSON responses: every request is self-contained, so the
        # service scales horizontally on Cloud Run without sticky sessions.
        mcp.run(
            "streamable-http",
            host=args.host,
            port=args.port,
            stateless_http=True,
            json_response=True,
        )


if __name__ == "__main__":
    main()
