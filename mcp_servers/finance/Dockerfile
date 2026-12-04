FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir fastmcp

COPY server.py schemas.py ./

CMD ["python", "server.py"]
