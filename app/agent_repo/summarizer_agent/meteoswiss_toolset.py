"""ADK McpToolset for the custom MeteoSwiss MCP server (mcp_servers/meteoswiss)."""

import os
import sys
from pathlib import Path

from google.adk.tools.mcp_tool import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import (
    StdioConnectionParams,
    StreamableHTTPConnectionParams,
)
from mcp import StdioServerParameters

from app import config

# Repository root (contains the mcp_servers package); /app inside the container.
_PROJECT_ROOT = Path(__file__).resolve().parents[3]

# The stdio subprocess only inherits a minimal environment (PATH, HOME, ...).
# Pass through network settings so outbound HTTPS keeps working behind proxies.
_PASSTHROUGH_ENV = (
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
    "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "LOG_LEVEL",
)


def create_meteoswiss_toolset() -> McpToolset:
    """Connect via Streamable HTTP if METEOSWISS_MCP_URL is set, else via stdio."""
    if config.METEOSWISS_MCP_URL:
        connection_params = StreamableHTTPConnectionParams(
            url=config.METEOSWISS_MCP_URL,
            timeout=15.0,
        )
    else:
        connection_params = StdioConnectionParams(
            server_params=StdioServerParameters(
                command=sys.executable,
                args=["-m", "mcp_servers.meteoswiss.server"],
                cwd=str(_PROJECT_ROOT),
                env={k: os.environ[k] for k in _PASSTHROUGH_ENV if k in os.environ},
            ),
            timeout=15.0,  # process start-up incl. imports
        )
    return McpToolset(
        connection_params=connection_params,
        tool_filter=["get_current_weather"],
    )


meteoswiss_toolset = create_meteoswiss_toolset()
