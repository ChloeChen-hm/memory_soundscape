# Use a maintained Python runtime without development tools or Conda packages.
FROM python:3.12-slim

# Python logs appear immediately in hosting dashboards, and pip does not cache
# packages that would unnecessarily enlarge the image.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install dependencies separately so Docker can cache this slower layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the publishable project. .dockerignore excludes secrets and private data.
COPY . .

# Run as a non-root account and let the application create private runtime
# files inside /app/instance.
RUN useradd --create-home appuser \
    && mkdir -p /app/instance \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# Hosting services commonly provide PORT. The fallback also works locally.
CMD ["sh", "-c", "gunicorn --config gunicorn.conf.py --bind 0.0.0.0:${PORT:-8000} wsgi:app"]
