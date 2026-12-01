FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=4180 \
    CLIPFORGE_DATA_DIR=/app/data \
    CLIPFORGE_MEDIA_DIR=/app/media

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg fonts-noto fonts-dejavu-core curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . ./
RUN mkdir -p /app/data /app/media && useradd -m clipforge && chown -R clipforge:clipforge /app
USER clipforge
EXPOSE 4180
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD curl -fsS http://127.0.0.1:4180/health || exit 1
CMD ["python", "app.py"]
