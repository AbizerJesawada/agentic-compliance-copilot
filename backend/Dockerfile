FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/workspace/backend HF_HOME=/workspace/data/model_cache COMPLIANCE_DATA_DIR=/workspace/data
COPY backend/requirements.txt /tmp/requirements.txt
# Local embedding/NLI inference runs on CPU. Avoid pulling CUDA runtime wheels.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch>=2.4,<3' \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && useradd --create-home --uid 10001 compliance \
    && mkdir -p /workspace/data \
    && chown compliance:compliance /workspace/data
COPY backend/app /workspace/backend/app
COPY sample-data /workspace/sample-data
WORKDIR /workspace/data
USER compliance
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
