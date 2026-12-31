# OllChat relay — image Docker minimale (relais WebSocket + SQLite).
# Build depuis la racine du depot :
#   docker build -f relay/Dockerfile -t ollchat-relay .
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OLLCHAT_HOST=0.0.0.0 \
    OLLCHAT_PORT=8787 \
    OLLCHAT_DB=/data/relay.db

WORKDIR /app
COPY relay/requirements.txt /app/relay/requirements.txt
RUN pip install --no-cache-dir -r /app/relay/requirements.txt

COPY relay/__init__.py relay/server.py /app/relay/
COPY protocol.py crypto_core.py /app/

VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import os,socket; s=socket.create_connection(('127.0.0.1', int(os.environ.get('OLLCHAT_PORT','8787'))), 3); s.close()"

CMD ["python", "relay/server.py", "--host", "0.0.0.0", "--port", "8787", "--db", "/data/relay.db"]
