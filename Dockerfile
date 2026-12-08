FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src DATA_DIR=/data
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils fonts-dejavu-core tesseract-ocr tesseract-ocr-rus libpango-1.0-0 libpangoft2-1.0-0 tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /data \
    && chown 10001:10001 /data
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ src/
RUN chmod -R a+rX /app/src
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "facade_check.entrypoints.web:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000"]
