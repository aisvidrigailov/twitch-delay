FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir streamlink
WORKDIR /app
COPY server.py index.html ./
CMD ["python", "-u", "server.py"]
