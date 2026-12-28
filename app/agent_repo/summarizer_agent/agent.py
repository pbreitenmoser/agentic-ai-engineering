"""Summarizer agent – summarizes texts and uploaded documents."""

from google.adk.agents import LlmAgent
from google.adk.tools import load_artifacts, url_context
from google.adk.tools.load_web_page import load_web_page
from google.adk.tools.google_search_tool import GoogleSearchTool

from app import config
from app.agent_repo.summarizer_agent.meteoswiss_toolset import meteoswiss_toolset
from app.agent_repo.summarizer_agent.prompt import SUMMARIZER_AGENT_INSTRUCTION
from app.agent_repo.summarizer_agent.state_callbacks import LAST_RESPONSE, record_summary


summarizer_agent = LlmAgent(
    name="summarizer_agent",
    model=config.DEFAULT_LLM_MODEL,
    description="Agent that summarizes texts and uploaded documents.",
    instruction=SUMMARIZER_AGENT_INSTRUCTION,
    # Session state: the final response is stored under LAST_RESPONSE; the callback
    # accumulates the summaries of the session in ``summaries`` (app/context/state).
    output_key=LAST_RESPONSE,
    after_agent_callback=record_summary,
    tools=[
        # Uploaded binary files (e.g. PDFs) are stored as artifacts by the
        # SaveFilesAsArtifactsPlugin; load_artifacts lets the model read them.
        load_artifacts,
        # Google Search grounding for background info and fact checks.
        # Built-in tools can't be combined with function tools on Gemini < 3;
        # bypass_multi_tools_limit makes ADK wrap search in a sub-agent so it
        # works with any configured DEFAULT_LLM_MODEL.
        GoogleSearchTool(bypass_multi_tools_limit=True),
        # Two ways to read a specific web page, kept side by side for comparison:
        # - url_context: Gemini built-in; Google fetches the URL server-side
        #   (HTML, PDF, images). Needs a Gemini 3+ model when combined with
        #   function tools such as load_artifacts / load_web_page.
        url_context,
        # - load_web_page: ADK's built-in function tool
        #   (google.adk.tools.load_web_page). Unlike url_context it runs in this
        #   process: ADK fetches the page and passes the extracted text to the model.
        #   Requires beautifulsoup4 + lxml (see pyproject.toml).
        load_web_page,
        # Custom MCP server (mcp_servers/meteoswiss): get_current_weather for
        # Swiss locations mentioned in summarized content. Its results are also
        # forwarded to the chat UI as weather cards (see agent_team_handler).
        meteoswiss_toolset,
    ],
)
