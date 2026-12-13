# Dockerfile — buat deploy backend ke VPS / Render / Railway / Fly
# build: docker build -t asupan-api shop
# jalan: docker run -d --restart always -p 8799:8799 --env-file shop/.env asupan-api

FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8799
CMD ["python", "server.py"]
