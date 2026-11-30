# 纯运行环境镜像：只提供基础 Python 与工作目录
# Python 依赖、Node、前端构建、Playwright、Redis 都由 start.sh 按需准备
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/app/.cache/ms-playwright

# 代码/脚本随镜像提供；docker-compose 通常会用卷覆盖它
COPY . .

EXPOSE 8000

CMD ["bash", "start.sh"]