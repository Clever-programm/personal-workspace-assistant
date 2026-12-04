FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastmcp" \
    "sqlalchemy[asyncio]>=2.0,<2.1" \
    "asyncpg>=0.30" \
    "redis>=5.2" \
    "cryptography>=44" \
    "qdrant-client>=1.12"

COPY server.py schemas.py ./

CMD ["python", "server.py"]
