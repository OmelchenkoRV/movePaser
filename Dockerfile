# Dockerfile for Celery Worker
FROM python:3.11-slim

# Set working directory
WORKDIR /app

# Install system dependencies for Playwright and PostgreSQL
RUN apt-get update && apt-get install -y \
    gcc \
    postgresql-client \
    # OCR of the floor area printed on floorplans (FR-7.19)
    tesseract-ocr \
    tesseract-ocr-eng \
    # Playwright dependencies
    libnss3 \
    libnspr4 \
    libatk1.0-0 \
    libatk-bridge2.0-0 \
    libcups2 \
    libdrm2 \
    libdbus-1-3 \
    libxkbcommon0 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libxrandr2 \
    libgbm1 \
    libasound2 \
    libpango-1.0-0 \
    libcairo2 \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements file
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Install Playwright browsers (chromium only for efficiency)
RUN playwright install chromium

# Tier 2 photo matching (FR-7.8, NFR-12): DINOv2 ViT-S/14 as ONNX, the
# export of facebook/dinov2-small published as onnx-community/dinov2-small,
# pinned to its revision and checked by its SHA-256 (88.5 MB). Only the
# embedding child process loads it (workers/embed_child.py).
ARG DINOV2_URL=https://huggingface.co/onnx-community/dinov2-small/resolve/ef1fb1005bfd7768839d18080f7038b403506f87/onnx/model.onnx
ARG DINOV2_SHA256=f22797eabf810a75e41de68d378541ebea372122b25c4ce3ef25ff618250c20a
RUN mkdir -p /opt/models/dinov2-small \
    && python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" \
       "${DINOV2_URL}" /opt/models/dinov2-small/model.onnx \
    && echo "${DINOV2_SHA256}  /opt/models/dinov2-small/model.onnx" | sha256sum -c -
ENV EMBEDDING_MODEL=/opt/models/dinov2-small/model.onnx

# Copy application code
COPY . .

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONPATH=/app:$PYTHONPATH

# Default command: run celery worker listening to all queues
CMD ["celery", "-A", "workers.celery_app", "worker", "--loglevel=info", "--concurrency=4", "-Q", "celery,scraper,geocoding,email"]
