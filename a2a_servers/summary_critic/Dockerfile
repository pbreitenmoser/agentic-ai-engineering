# Summary Critic – external A2A agent.
#
# Self-contained: the build context is this folder, so it can be pushed as-is
# to a Hugging Face Docker Space (or built for Cloud Run).
#
#   docker build -t summary-critic a2a_servers/summary_critic
#   docker run --rm -p 7860:7860 -e GOOGLE_API_KEY=... -e A2A_API_KEY=... summary-critic
FROM python:3.15.2-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=7860

# Hugging Face Spaces run the container as user ID 1000: create that user and
# run as it everywhere, so local runs behave the same.
RUN useradd --create-home --uid 1000 user

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

# The code is the Python package "summary_critic" (relative imports).
COPY --chown=user . ./summary_critic/

USER user

# 7860 is the default port of Hugging Face Spaces; Cloud Run overrides PORT.
EXPOSE 7860

CMD ["python", "-m", "summary_critic.server"]
