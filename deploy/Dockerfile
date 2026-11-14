FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
# Exact pinned versions, the same ones CI tests (see tools/update_ci_lock.sh).
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
# Copy only runtime code; never copy the complete build context.
COPY api/ ./api/
COPY legacy/ ./legacy/
COPY *.py ./
# Dedicated unprivileged application identity.
RUN groupadd --gid 10001 yesterbox \
    && useradd --uid 10001 --gid 10001 \
       --home-dir /app --no-create-home \
       --shell /usr/sbin/nologin yesterbox \
    && mkdir -p /app/.yesterbox_cache \
    && chown -R 10001:10001 /app \
    && chmod 700 /app/.yesterbox_cache

USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
