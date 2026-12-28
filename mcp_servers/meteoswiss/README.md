# MeteoSwiss MCP server

A small [MCP](https://modelcontextprotocol.io) server that exposes the **current measured
weather for locations in Switzerland** as an MCP tool. It uses free open government data
and needs no API keys.

## Tool

### `get_current_weather(location: str) -> WeatherReport`

| Step | Data source |
|---|---|
| 1. Turn the place name (`"Bern"`, `"Zermatt"`, `"Säntis"`, `"Bern - Switzerland"`) into coordinates | [geo.admin.ch SearchServer](https://api3.geo.admin.ch/services/sdiservices.html#search) |
| 2. Look up the altitude of that point | [swisstopo height service](https://api3.geo.admin.ch/services/sdiservices.html#height) |
| 3. Pick the most representative SwissMetNet station: score = distance km + altitude difference / 100 m | [MeteoSwiss station metadata](https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/ogd-smn_meta_stations.csv) |
| 4. Read the station's latest 10-minute measurements (updated every 10 min, UTC) | [MeteoSwiss Open Data, `ogd-smn`](https://opendatadocs.meteoswiss.ch/a-data-groundbased/a1-automatic-weather-stations) |

The result is **structured output**: a JSON schema is published via `tools/list`, and
`structuredContent` holds the data:

```json
{
  "status": "ok",
  "location": {"query": "Zermatt", "name": "Zermatt (VS)", "lat": 46.0175, "lon": 7.7466, "altitude_m": 1617},
  "station": {"abbr": "ZER", "name": "Zermatt", "canton": "VS", "altitude_m": 1638.0, "distance_km": 1.4, "url": "https://www.meteoswiss.admin.ch/..."},
  "observed_at": "2026-12-04T10:00:00Z",
  "data_age_minutes": 12,
  "measurements": {"temperature_c": 3.1, "humidity_pct": 71.0, "wind_speed_kmh": 2.9, "wind_gust_kmh": 6.1, "wind_direction_deg": 220, "precipitation_mm_10min": 0.0, "sunshine_min_10min": 10, "pressure_qff_hpa": 1031.2, "snow_depth_cm": 0, "...": "..."},
  "source": "MeteoSwiss Open Data (SwissMetNet, 10-minute values)"
}
```

Places outside Switzerland, and fuzzy look-alikes such as "Paris" matching the stream
"Ruisseau de Champ-Paris", return `{"status": "error", "message": "..."}`.

## Running it

From the repository root:

```bash
# stdio (default). This is how the summarizer agent uses it: ADK starts the server as a
# subprocess, both locally and inside the Cloud Run container.
uv run python -m mcp_servers.meteoswiss.server

# Streamable HTTP, as a standalone service (endpoint: http://localhost:8081/mcp)
uv run python -m mcp_servers.meteoswiss.server --transport streamable-http --port 8081
```

### With Docker

The image is self-contained (the build context is this folder) and serves Streamable HTTP:

```bash
docker build -t meteoswiss-mcp mcp_servers/meteoswiss
docker run --rm -p 8081:8081 meteoswiss-mcp
```

To let the summarizer agent use the container, set this in `.env` and restart the app:

```bash
METEOSWISS_MCP_URL=http://localhost:8081/mcp
```

Try it interactively with the MCP Inspector:

```bash
npx @modelcontextprotocol/inspector uv run python -m mcp_servers.meteoswiss.server
```

## Use in the agent

[`app/agent_repo/summarizer_agent/meteoswiss_toolset.py`](../../app/agent_repo/summarizer_agent/meteoswiss_toolset.py)
creates the ADK `McpToolset`:

- `METEOSWISS_MCP_URL` empty (default): stdio subprocess.
- `METEOSWISS_MCP_URL=http://localhost:8081/mcp`: connects to a running HTTP server.

The chat backend forwards the tool's `structuredContent` to the browser as a
`{"type": "tool_result", ...}` WebSocket message, and `chat.js` renders it as a weather card.

## Cloud Run

**Option A (default, nothing to do):** the server runs as a stdio subprocess inside the
app container. `deploy/Dockerfile` copies `mcp_servers/`.

**Option B: separate Cloud Run service**, built from this folder's `Dockerfile`.
The HTTP mode is stateless and honours `$PORT`:

```bash
gcloud run deploy meteoswiss-mcp \
  --source mcp_servers/meteoswiss \
  --region europe-west3 \
  --no-allow-unauthenticated

# then set on the app service:
#   METEOSWISS_MCP_URL=https://meteoswiss-mcp-<hash>.europe-west3.run.app/mcp
```

With `--no-allow-unauthenticated`, the app's service account needs `roles/run.invoker`
on the MCP service, and requests must carry an ID token. Either pass it via the
toolset's `header_provider`, or use `--allow-unauthenticated` for a quick test, since
the data is public anyway.

## Data licence

MeteoSwiss and swisstopo open data are free to use with attribution
("Source: MeteoSwiss", "Source: swisstopo"). See the
[MeteoSwiss Open Data terms](https://opendatadocs.meteoswiss.ch/general/terms-of-use).
