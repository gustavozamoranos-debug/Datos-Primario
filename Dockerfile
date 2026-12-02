FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Menos fragmentación de memoria con varios hilos (el límite de Render es 512 MB)
ENV MALLOC_ARENA_MAX=2

CMD ["sh", "-c", "uvicorn backend:app --host 0.0.0.0 --port ${PORT:-8000}"]
