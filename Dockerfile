# Claims Copilot: API + officer workbench in one container.
# Needs a PostgreSQL database (DATABASE_URL) and the env vars in .env.example.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Tesseract for OCR of scanned documents, libmagic for upload type sniffing.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng libmagic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend backend
COPY frontend frontend

# Claim files contain personal data: mount a persistent volume at /data/files.
ENV STORAGE_DIR=/data/files PORT=8000
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /data/files \
    && chown -R app:app /data /app
USER app

WORKDIR /app/backend
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/health', timeout=4)"

CMD ["sh", "scripts/start.sh"]
