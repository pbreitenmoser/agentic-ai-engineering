"""Summarizer agent – summarizes texts and uploaded documents."""

from google.adk.agents import LlmAgent
from google.adk.tools import load_artifacts, url_context
from google.adk.tools.load_web_page import load_web_page
from google.adk.tools.google_search_tool import GoogleSearchTool

from app import config
from app.agent_repo.summarizer_agent.prompt import SUMMARIZER_AGENT_INSTRUCTION


summarizer_agent = LlmAgent(
    name="summarizer_agent",
    model=config.DEFAULT_LLM_MODEL,
    description="Agent that summarizes texts and uploaded documents.",
    instruction=SUMMARIZER_AGENT_INSTRUCTION,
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
        # - load_web_page: function tool; this app fetches the URL itself
        #   (requests + BeautifulSoup) and passes the extracted text to the model.
        load_web_page,
    ],
)
