# AI CA Office - optional Docker image (VPS / mini PC ke liye).
# Windows laptop par Docker ki zaroorat NAHI - install.bat + start.bat kaafi hai.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Kolkata

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN mkdir -p data logs

EXPOSE 8000

# config.yaml ko volume se mount karein (docker-compose.yml dekhein).
# Agar mount nahi kiya to example config se demo-ready start hoga.
CMD ["sh", "-c", "[ -f config.yaml ] || cp config.example.yaml config.yaml; exec python main.py --port 8000"]
