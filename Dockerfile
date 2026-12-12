# LogSleuth: web demo + demo app + fake database + agent in one container.
# The LLM runs elsewhere: Groq's API (set GROQ_API_KEY) or Ollama (set OLLAMA_HOST).
# Hugging Face Spaces builds this file and serves port 7860.
FROM python:3.11-slim

# procps provides `ps`, which the check_process tool needs (slim images don't ship it)
RUN apt-get update \
 && apt-get install -y --no-install-recommends procps \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies first: this layer is cached until requirements.txt changes
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Don't run as root inside the container (Hugging Face also runs Spaces as uid 1000)
RUN useradd --create-home --uid 1000 sleuth && mkdir -p logs reports && chown -R sleuth /app
USER sleuth

ENV PYTHONUNBUFFERED=1
EXPOSE 7860

# Default: the web demo. Hosts like Railway pass the port in $PORT; 7860 otherwise.
# For the CLI demo instead: docker run ... python demo.py all
CMD ["sh", "-c", "exec uvicorn web:app --host 0.0.0.0 --port ${PORT:-7860}"]
