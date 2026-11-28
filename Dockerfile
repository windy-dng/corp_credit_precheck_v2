FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PRECHECK_RUNTIME_DIR=/app/runtime
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# 默认镜像不装 torch（体积小，检索向量侧退回 tfidf）；需要 BGE 时：docker build --build-arg WITH_BGE=1 .
ARG WITH_BGE=0
COPY requirements-bge.txt .
RUN if [ "$WITH_BGE" = "1" ]; then pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch \
    && pip install --no-cache-dir -r requirements-bge.txt; fi
ENV RAG_EMBED=bge
COPY src ./src
COPY config ./config
COPY data ./data
COPY scripts ./scripts
COPY tests ./tests
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health')" || exit 1
CMD ["uvicorn", "src.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
