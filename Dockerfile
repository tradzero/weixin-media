FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BOT_STATE_DIR=/state
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --no-binary=signerpy -r requirements.txt && pip check
COPY *.py login.html ./
ENV HOME=/tmp XDG_CACHE_HOME=/tmp/.cache
USER 1000:1000
CMD ["python", "bot.py"]
