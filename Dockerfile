FROM python:3.12-slim
WORKDIR /app
# MALLOC_ARENA_MAX=2 stops memory bloat from many threads (the plan has 512 MB)
ENV PYTHONUNBUFFERED=1 MALLOC_ARENA_MAX=2
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["python", "main.py"]
