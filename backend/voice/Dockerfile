# ==============================================================================
# MUNIN VOICE - speech to text (Parakeet) and text to speech (Piper), CPU only
# ==============================================================================
# No model files in the image: they are mounted read-only at /models from
# /opt/munin/data/models/voice (downloaded by `deploy.sh voice`).
FROM python:3.12.15-slim

WORKDIR /app

COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

COPY app.py ./

# Not "voice": Debian already has a group of that name, and useradd refuses.
RUN useradd --create-home --uid 1000 munin
USER munin

ENV VOICE_MODELS_DIR=/models \
    VOICE_THREADS=4 \
    VOICE_MAX_AUDIO_S=120

# Loading and warming the models takes a few seconds; start-period covers it.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8095/health', timeout=3)"

EXPOSE 8095
CMD ["uvicorn", "app:create_app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8095"]
