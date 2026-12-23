FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app

COPY requirements.txt .
COPY wheels /wheels
RUN pip install /wheels/imageio_ffmpeg-*.whl /wheels/av-*.whl --no-deps \
 && pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple \
 && pip install oss2 -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY app ./app
COPY web ./web
COPY data ./data
COPY tools ./tools

EXPOSE 8791

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8791/api/health',timeout=3)" || exit 1

CMD ["python", "-m", "uvicorn", "app.main:app", \
     "--host", "127.0.0.1", "--port", "8791", \
     "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
