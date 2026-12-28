# MeteoSwiss MCP server – standalone container (Streamable HTTP, endpoint /mcp).
#
# Self-contained: the build context is this folder.
#
#   docker build -t meteoswiss-mcp mcp_servers/meteoswiss
#   docker run --rm -p 8081:8081 meteoswiss-mcp
FROM python:3.15.2-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8081

RUN useradd --create-home --uid 1000 user

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

# The server uses absolute imports (mcp_servers.meteoswiss.*).
COPY --chown=user . ./mcp_servers/meteoswiss/

USER user

# Cloud Run overrides PORT.
EXPOSE 8081

CMD ["python", "-m", "mcp_servers.meteoswiss.server", "--transport", "streamable-http"]
