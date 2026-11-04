FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt requirements-api.txt requirements-auth.txt requirements-web-auth.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-api.txt -r requirements-auth.txt -r requirements-web-auth.txt
# Copy only runtime code; never copy the complete build context.
COPY api/ ./api/
COPY *.py ./
RUN mkdir -p /app/.yesterbox_cache && chown -R 10001:10001 /app
USER 10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
