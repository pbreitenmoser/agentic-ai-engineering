---
title: Summary Critic
emoji: 🧐
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
short_description: A2A agent that evaluates summaries (LLM-as-a-judge)
---

# Summary Critic: an external A2A agent

The Summary Critic evaluates a summary against its source text and returns a critique:

- **Scores (1–5):** faithfulness, coverage, conciseness and clarity, each with a comment.
- **Issues:** major or minor, each quoting the affected passage of the summary.
- **Strengths** and **suggestions** for a revised version.
- **Verdict:** `approve` or `revise`, plus an overall score (the mean of the four scores).

The verdict is computed in code, not by the model. A summary is approved if
1. every score is at least 3,
2. faithfulness is at least 4 (if a source text was given), and
3. there is no major issue.

The agent is built with the [A2A Python SDK](https://github.com/a2aproject/a2a-python) (`a2a-sdk`, protocol 0.3, JSON-RPC over HTTP). It runs as its own service, separate from the main app. In the main app:

- The **Wiki Report** team calls it after the summarizer, as a quality check. On the verdict `revise`, the summarizer revises once and the critic checks again.
- The chat UI lists it as the agent **Summary Critic** (an ADK `RemoteA2aAgent`).

| File | Content |
|---|---|
| `server.py` | Agent card, A2A JSON-RPC app (Starlette), bearer-token check, `/health` |
| `executor.py` | `AgentExecutor`: A2A message → critique task with an artifact |
| `critic.py` | The prompt, the structured output schema (Pydantic) and the Gemini call |
| `Dockerfile`, `requirements.txt` | Self-contained image; the build context is this folder |

## Protocol

| Endpoint | |
|---|---|
| `GET /.well-known/agent-card.json` | Agent card (public) |
| `POST /` | A2A JSON-RPC: `message/send`, `message/stream`, `tasks/get` |
| `GET /health` | Liveness check (public) |

**Input.** Send one of two kinds of message:
- a data part `{"summary": "...", "source": "...", "question": "...", "guidelines": "..."}`, where only `summary` is required;
- plain text that contains the source text and the summary.

**Output.** A completed task with the artifact `critique`. It holds a data part with the critique as JSON and a text part with the same content as markdown.

**Authentication.** If `A2A_API_KEY` is set, every request except the agent card and `/health` needs the header `Authorization: Bearer <A2A_API_KEY>`. The agent card then declares this in `securitySchemes`.

## Configuration

| Variable | Default | |
|---|---|---|
| `GOOGLE_API_KEY` | – | Gemini Developer API key ([Google AI Studio](https://aistudio.google.com/apikey)); use this on Hugging Face |
| `GOOGLE_GENAI_USE_ENTERPRISE` | – | `true`: use Vertex AI (Gemini Enterprise Agent Platform) with ADC instead of the API key, together with `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION` |
| `A2A_API_KEY` | – | Bearer token clients must send. **Set it whenever the agent is public.** |
| `CRITIC_MODEL` | `gemini-3.5-flash` | Gemini model |
| `PORT` | `7860` | Listen port (Cloud Run sets `8080`) |
| `PUBLIC_URL` | taken from the request | Base URL written into the agent card. Only needed if the host or proxy headers are wrong. |

## Run locally

Run it from the repository root, with the main project's environment and its `.env` (Vertex AI):

```bash
PORT=8090 A2A_API_KEY=dev-key uv run --env-file .env python -m a2a_servers.summary_critic.server
curl -s localhost:8090/.well-known/agent-card.json
```

Then start the main app with the critic configured, in `.env` or the environment:

```bash
SUMMARY_CRITIC_A2A_URL=http://localhost:8090
SUMMARY_CRITIC_A2A_API_KEY=dev-key
```

## Run with Docker

```bash
docker build -t summary-critic a2a_servers/summary_critic

# With a Gemini API key:
docker run --rm -p 7860:7860 \
  -e GOOGLE_API_KEY="$GOOGLE_API_KEY" -e A2A_API_KEY=dev-key summary-critic

# With Vertex AI and your local gcloud credentials (ADC):
docker run --rm -p 7860:7860 \
  -v "$HOME/.config/gcloud:/home/user/.config/gcloud:ro" \
  -e GOOGLE_GENAI_USE_ENTERPRISE=true \
  -e GOOGLE_CLOUD_PROJECT=<project-id> -e GOOGLE_CLOUD_LOCATION=europe-west3 \
  -e A2A_API_KEY=dev-key summary-critic
```

The main app then uses `SUMMARY_CRITIC_A2A_URL=http://localhost:7860`.

## Deploy to Hugging Face Spaces

You need a Hugging Face account and a Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey). On Hugging Face the container has no Google Cloud credentials, so it uses the API key instead of Vertex AI.

### 1. Create an access token and log in

1. Create a token with the **Write** role at https://huggingface.co/settings/tokens.
2. Log in with it:

```bash
uvx --from huggingface_hub hf auth login
```

`uvx` runs the `hf` CLI without installing it into the project. You can also use `pip install -U huggingface_hub`.

### 2. Create the Space

Create it as a public Docker Space. Make it **public** so the main app can reach it without a Hugging Face token; `A2A_API_KEY` (step 3) protects it.

```bash
uvx --from huggingface_hub hf repos create <your-hf-user>/summary-critic \
  --type space --sdk docker --public
```

You can also create it in the web UI: **New Space**, SDK **Docker**, template **Blank**, hardware **CPU basic** (free).

### 3. Set the secrets

```bash
export GOOGLE_API_KEY=...                         # Gemini API key
export A2A_API_KEY=$(openssl rand -hex 32)        # store this key, the main app needs it
uvx --from huggingface_hub hf spaces secrets add <your-hf-user>/summary-critic \
  -s GOOGLE_API_KEY -s A2A_API_KEY
# optional: a different model
uvx --from huggingface_hub hf spaces variables add <your-hf-user>/summary-critic \
  -e CRITIC_MODEL=gemini-3.5-flash
```

You can also set them in the web UI under **Settings → Variables and secrets**. Use **secrets** for the two keys: they are passed to the container as environment variables and are never shown again.

### 4. Upload the code

Upload the contents of this folder to the root of the Space repo. The upload starts the build.

```bash
uvx --from huggingface_hub hf upload <your-hf-user>/summary-critic \
  a2a_servers/summary_critic . --type space --exclude "__pycache__/*" \
  --commit-message "Deploy Summary Critic"
uvx --from huggingface_hub hf spaces wait <your-hf-user>/summary-critic   # until RUNNING
uvx --from huggingface_hub hf spaces logs <your-hf-user>/summary-critic   # if the build fails
```

The `README.md` header above is the Space configuration: `sdk: docker` and `app_port: 7860`. If you prefer git, clone `https://huggingface.co/spaces/<your-hf-user>/summary-critic`, copy the files of this folder into it, then commit and push. Git asks for your user name and uses the access token as the password.

### 5. Test the deployed agent

The Space is served at `https://<your-hf-user>-summary-critic.hf.space`. Lowercase the name, and replace `_` and `.` with `-`.

```bash
URL=https://<your-hf-user>-summary-critic.hf.space
curl -s $URL/health
curl -s $URL/.well-known/agent-card.json      # "url" must be the https URL above
curl -s $URL/ -H "Authorization: Bearer $A2A_API_KEY" -H "Content-Type: application/json" -d '{
  "jsonrpc": "2.0", "id": 1, "method": "message/send",
  "params": {"message": {"role": "user", "messageId": "m1", "kind": "message", "parts": [
    {"kind": "data", "data": {
      "source": "The Rhine rises in the Swiss Alps and flows into the North Sea after about 1,230 km.",
      "summary": "The Rhine rises in the French Alps and flows into the Baltic Sea."}}]}}}'
```

The answer is a task with `"state": "completed"`. Its artifact `critique` should have the verdict `revise`.

### 6. Connect the main app

Locally, add these lines to `.env`. On Cloud Run, set them in `deploy/service.yaml`; the API key belongs in Secret Manager.

```bash
SUMMARY_CRITIC_A2A_URL=https://<your-hf-user>-summary-critic.hf.space
SUMMARY_CRITIC_A2A_API_KEY=<the A2A_API_KEY from step 3>
```

After a restart, the agent list shows **Summary Critic**, and the Wiki Report team runs five steps instead of four.

### Notes

- **Sleep:** a free Space sleeps after 48 hours without requests, and the first request wakes it, which takes a while. If the critic is not reachable, the Wiki Report team goes on without the quality check and says so in the chat.
- **Data on the free tier:** on the free tier of the Gemini API, Google may use prompts and answers to improve its products. Use a paid key, or Vertex AI on Cloud Run, for confidential texts.
- **Updates:** run the `hf upload` command from step 4 again.

## Deploy to Cloud Run (alternative)

```bash
gcloud run deploy summary-critic --source a2a_servers/summary_critic --region europe-west3 \
  --allow-unauthenticated \
  --set-env-vars GOOGLE_GENAI_USE_ENTERPRISE=true,GOOGLE_CLOUD_PROJECT=<project-id>,GOOGLE_CLOUD_LOCATION=europe-west3 \
  --set-secrets A2A_API_KEY=summary-critic-api-key:latest
```

The service account needs the role `roles/aiplatform.user`. Cloud Run sets `PORT=8080`, which the server uses.
