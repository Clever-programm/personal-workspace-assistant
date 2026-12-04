FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastmcp" \
    "sqlalchemy[asyncio]>=2.0,<2.1" \
    "asyncpg>=0.30" \
    "redis>=5.2" \
    "pandas>=2.2" \
    "pdfplumber>=0.11"

COPY server.py schemas.py ./

CMD ["python", "server.py"]
