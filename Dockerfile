FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    CRAWL4AI_NO_CLOUD_NOTICE=1
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    xvfb xauth libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 \
    libatspi2.0-0 libx11-6 libxcomposite1 libxdamage1 libxext6 \
    libxfixes3 libxrandr2 libxkbcommon0 libgbm1 libasound2 \
    libdbus-1-3 libglib2.0-0 libcups2 libdrm2 libexpat1 \
    libfontconfig1 libfreetype6 ca-certificates fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && crawl4ai-setup
COPY . .

CMD ["xvfb-run", "--auto-servernum", "--server-args=-screen 0 1280x960x24", "python", "worker.py"]
