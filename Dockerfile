FROM python:3.13-slim

RUN pip install --no-cache-dir uv==0.9.18 \
    && useradd --uid 1000 --create-home app \
    && mkdir /data

WORKDIR /srv
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache
COPY app ./app
COPY docker-entrypoint.sh /usr/local/bin/
RUN uv sync --frozen --no-dev --no-editable --no-cache

ENV PATH=/srv/.venv/bin:$PATH PYTHONUNBUFFERED=1 \
    APP_ENV=production DATA_DIR=/data PORT=8000
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD ["python", "-c", "import os, urllib.request as u; u.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"]
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["cl-books"]
