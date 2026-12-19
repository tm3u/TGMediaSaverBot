FROM iyear/tdl:0.20.4@sha256:66fcaff85f696b63a2a45fbfbcb8079a12174b5cfd8b6ed165c5298fe57198ab AS tdl
FROM python:3.12-slim-trixie AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 HOME=/data
WORKDIR /app
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10001 saver \
    && useradd -u 10001 -g saver -d /data -s /bin/bash -M saver \
    && install -d -m 700 -o 10001 -g 10001 /data /work \
    && echo 'if [ -t 0 ] && [ ! -s /data/tdl-ready.json ]; then python /app/login.py; fi' >> /etc/bash.bashrc
COPY --from=tdl /usr/bin/tdl /usr/local/bin/tdl
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
    && python -m pip check \
    && HOME=/tmp tdl version | grep -F 'Version: 0.20.4' \
    && ffmpeg -hide_banner -encoders | grep -q ' libx264 ' && ffprobe -version
USER 10001:10001

FROM runtime
COPY *.py ./
RUN python -c "import login, main, transfer"
CMD ["python", "main.py"]
