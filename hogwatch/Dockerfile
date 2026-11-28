FROM python:3.12-slim

WORKDIR /app

# system deps for pillow
RUN apt-get update && apt-get install -y --no-install-recommends \
    libjpeg62-turbo zlib1g && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV DATA_DIR=/data
ENV AUTH_USER_HEADER=X-Forwarded-User
ENV AUTH_REQUIRED=false
ENV TARGET_RELEASE_WEIGHT_G=1000
ENV OVERWINTER_WEIGHT_THRESHOLD_G=1200
ENV WEIGH_OVERDUE_DAYS=2
ENV PHOTO_MAX_PX=1200
ENV BACKUP_KEEP=14
ENV BACKUP_TIME=02:00
ENV BACKUP_ENABLED=true
ENV SEED=false
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
