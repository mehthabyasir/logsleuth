# LogSleuth: the demo app, fake database and agent in one container.
# The LLM runs separately (Ollama), reached through OLLAMA_HOST.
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

# Don't run as root inside the container
RUN useradd --create-home sleuth && mkdir -p logs reports && chown -R sleuth /app
USER sleuth

ENV PYTHONUNBUFFERED=1 \
    OLLAMA_HOST=http://ollama:11434 \
    LOGSLEUTH_MODEL=qwen2.5:7b

CMD ["python", "demo.py", "all"]
