# 部署（Docker）——实际构建记录

> 模拟平台，未接入银行核心系统。以下记录是 2026-11-11/12（UTC+8）在作者的 Linux box 上实际执行的结果，原始日志存放在 `artifacts/docker/`。

## 环境

- Docker 29.9.3（静态二进制包；当时 apt 镜像返回 500，所以没走 apt）。dockerd 以 `--iptables=false --ip6tables=false --bridge=none` 启动，box 内没有网桥，因此构建和运行都用 `--network host`。
- 基础镜像 `python:3.11-slim`。

## 构建

```bash
sudo docker build --no-cache --network host -t corp-credit-precheck:opt .
# 需要 BGE 稠密向量时（会额外安装 CPU 版 torch，镜像明显变大）：
# docker build --build-arg WITH_BGE=1 -t corp-credit-precheck:bge .
```

结果：17 步全部成功，`Successfully tagged corp-credit-precheck:opt`，`real 0m27.501s`；镜像 489MB（content 123MB）。日志节选（完整日志在 `artifacts/docker/build.log`）：

```
Step 1/17 : FROM python:3.11-slim
Step 2/17 : WORKDIR /app
Step 3/17 : ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PRECHECK_RUNTIME_DIR=/app/runtime
Step 4/17 : COPY requirements.txt .
Step 5/17 : RUN pip install --no-cache-dir -r requirements.txt
Successfully built jieba
Successfully installed Pillow-13.0.0 annotated-doc-0.0.6 annotated-types-0.8.0 anyio-4.16.0 certifi-2026.10.23 click-8.5.1 fastapi-0.162.4 fonttools-4.68.0 fpdf2-2.9.0 h11-0.16.0 httpcore-1.0.9 httpx-0.28.1 idna-3.20 iniconfig-2.3.1 jieba-0.42.1 numpy-2.4.6 opentelemetry-api-1.45.2 pluggy-1.7.0 pydantic-2.14.3 pydantic-core-2.50.4 pygments-2.21.0 pypdf-6.21.4 pytest-9.2.0 python-multipart-0.0.33 rank-bm25-0.2.2 starlette-1.10.0 typing-extensions-4.16.0 typing-inspection-0.4.5 uvicorn-0.54.0
Step 6/17 : ARG WITH_BGE=0
Step 7/17 : COPY requirements-bge.txt .
Step 8/17 : RUN if [ "$WITH_BGE" = "1" ]; then pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch     && pip install --no-cache-dir -r requirements-bge.txt; fi
Step 9/17 : ENV RAG_EMBED=bge
Step 10/17 : COPY src ./src
Step 11/17 : COPY config ./config
Step 12/17 : COPY data ./data
Step 13/17 : COPY scripts ./scripts
Step 14/17 : COPY tests ./tests
Step 15/17 : EXPOSE 8000
Step 16/17 : HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health')" || exit 1
Step 17/17 : CMD ["uvicorn", "src.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
Successfully built c3daf0db9135
Successfully tagged corp-credit-precheck:opt
real	0m27.501s
Successfully installed Pillow-13.0.0 annotated-doc-0.0.6 annotated-types-0.8.0 anyio-4.16.0 certifi-2026.10.23 click-8.5.1 fastapi-0.162.4 fonttools-4.68.0 fpdf
```

`.dockerignore` 排除了 `.venv`、`.git`、`data/real/*/original`（年报原始全文约 29MB）和 `runtime`。

## 运行与冒烟

```bash
sudo docker run -d --name ccp-opt --network host corp-credit-precheck:opt          # 默认 8000 端口；HEALTHCHECK 探测的也是 8000
sudo docker inspect --format '{{.State.Health.Status}}' ccp-opt                     # 实测：healthy（约 40 秒后）
```

冒烟测试（为避开 8000 端口，在 18080 端口另起了一个实例，见 `artifacts/docker/run.log`）：

```
### GET /health
{"ok":true,"disclaimer":"模拟预审教学/作品集系统：材料为脱敏样例，未对接任何银行核心或征信系统，结果不构成授信意见。"}
### 预审
outcome pending_review
### 客户经理 confirm (期望 403)
{"detail":"pending_review → confirmed 只能由审批岗操作，当前操作人 user:officer_li（客户经理）","error":"forbidden","role":"客户经理"}
403
### 审批岗 confirm (期望 200)
200
### 脱敏后的申请单
华衡****有限公司 9133**********3Q1A confirmed
### 审计
user:officer_li 客户经理 state_transition
system 系统 state_transition
user:officer_li 客户经理 permission_denied
user:approver_zhao 审批岗 state_transition
```

容器日志（uvicorn access log，经过 MaskingFilter）：

```
INFO:     Started server process [1]
INFO:     Waiting for application startup.
INFO:     Application startup complete.
INFO:     Uvicorn running on http://127.0.0.1:18080 (Press CTRL+C to quit)
INFO:     127.0.0.1:47048 - "GET /health HTTP/1.1" 200 OK
INFO:     127.0.0.1:47052 - "POST /api/applications/from-sample HTTP/1.1" 201 Created
INFO:     127.0.0.1:47068 - "POST /api/applications/1/precheck HTTP/1.1" 200 OK
INFO:     127.0.0.1:47074 - "POST /api/applications/1/transition HTTP/1.1" 403 Forbidden
INFO:     127.0.0.1:47084 - "POST /api/applications/1/transition HTTP/1.1" 200 OK
INFO:     127.0.0.1:47100 - "GET /api/applications/1 HTTP/1.1" 200 OK
INFO:     127.0.0.1:47108 - "GET /api/applications/1/audit HTTP/1.1" 200 OK
```

## 踩到的问题（如实记录）

1. **第一次运行，日志过滤器报错**（`artifacts/docker/run_attempt1_logfilter_bug.log`）：MaskingFilter 把 `record.args` 清空了，但 uvicorn 的 access formatter 要按位置取 `args` 元组，于是每条 access log 都打出 `--- Logging error ---`。请求本身返回正常（403/200 都对）。修复：逐个元素脱敏，保留 `args` 结构，然后重新构建。修复后日志里没有 Traceback。
2. 在 18080 端口运行时，HEALTHCHECK 仍然探测 8000，会一直停在 `starting` 或变成 unhealthy。按默认端口运行即为 healthy（已实测）。
3. 默认镜像没装 torch，问答的 `diagnostics.vector_backend` 返回 `tfidf`。评测报告里的问答数字是在 box 的 `.venv` 中用 BGE 跑出来的；镜像里跑的结果会不同，镜像内没有重新评测。

## docker compose

`docker compose up --build`（端口 8000；SQLite 和上传文件放在 `precheck_runtime` 卷）。本次**没有**用 compose 实测（box 上没有装 compose 插件），只验证了 `docker build` + `docker run`。
