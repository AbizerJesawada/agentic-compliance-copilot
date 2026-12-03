FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/workspace/backend HF_HOME=/workspace/data/model_cache
COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && useradd --create-home --uid 10001 compliance \
    && mkdir -p /workspace/data \
    && chown compliance:compliance /workspace/data
COPY backend/app /workspace/backend/app
COPY sample-data /workspace/sample-data
WORKDIR /workspace/data
USER compliance
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
