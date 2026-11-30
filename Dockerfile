# 纯运行环境镜像：只提供基础 Python 与工作目录
# Python 依赖、Node、前端构建、Playwright、Redis 都由 start.sh 按需准备
# 应用代码通过 docker-compose 的 ./:/app 挂载提供，镜像内不再 COPY
# 注意：运行时必须挂载应用目录，否则容器内找不到 start.sh
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/app/.cache/ms-playwright

EXPOSE 8000

CMD ["bash", "start.sh"]
