FROM python:3.12-slim

WORKDIR /app

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN pip install --no-cache-dir \
    "fastmcp" \
    "sqlalchemy[asyncio]>=2.0,<2.1" \
    "asyncpg>=0.30" \
    "redis>=5.2" \
    "httpx>=0.27" \
    "playwright>=1.49" \
    && playwright install --with-deps chromium

COPY server.py schemas.py ./

CMD ["python", "server.py"]
