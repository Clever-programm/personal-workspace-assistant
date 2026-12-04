FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastmcp" \
    "sqlalchemy[asyncio]>=2.0,<2.1" \
    "asyncpg>=0.30" \
    "redis>=5.2" \
    "httpx>=0.27" \
    "beautifulsoup4>=4.12" \
    "apscheduler>=3.10,<4"

COPY server.py schemas.py ./

CMD ["python", "server.py"]
