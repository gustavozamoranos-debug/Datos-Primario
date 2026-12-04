FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Menos fragmentación de memoria con varios hilos (el límite de Render es 512 MB)
ENV MALLOC_ARENA_MAX=2
# Los print salen al log de Render al momento (sin búfer)
ENV PYTHONUNBUFFERED=1

# «exec»: uvicorn reemplaza al shell y recibe el SIGTERM de Render, así corre el respaldo
# de crudos al apagar (con «sh -c» solo, la señal no le llegaba y se perdían las últimas horas).
# «--timeout-graceful-shutdown 5»: si queda una petición colgada, uvicorn no la espera para siempre;
# a los 5 s pasa al apagado de la app y escribe el respaldo antes de que Render mate el proceso.
CMD ["sh", "-c", "exec uvicorn backend:app --host 0.0.0.0 --port ${PORT:-8000} --timeout-graceful-shutdown 5"]
