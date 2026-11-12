FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt requirements-api.txt requirements-auth.txt requirements-web-auth.txt requirements-offsite-registry.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-api.txt -r requirements-auth.txt -r requirements-web-auth.txt -r requirements-offsite-registry.txt
# Copy only runtime code; never copy the complete build context.
COPY api/ ./api/
# api.account_delete imports this module at startup even while deletion is disabled.
COPY tools/deletion_registry.py ./tools/deletion_registry.py
COPY tools/offsite_deletion_registry.py ./tools/offsite_deletion_registry.py
# #3K: public-key verification runtime; never copy private signing material.
COPY tools/offline_deletion_checkpoint.py ./tools/offline_deletion_checkpoint.py
COPY tools/deletion_approval.py ./tools/deletion_approval.py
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
