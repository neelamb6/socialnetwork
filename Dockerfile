# Volleyball pipeline in one image: rallies, best plays, Instagram, YouTube, phone upload page.
# Build:  docker compose build          (POSE=0 skips the ~1.5 GB pose/ball detector)
FROM python:3.12-slim-bookworm

ARG POSE=1
ARG TARGETARCH
ARG SUPERCRONIC=v0.2.33

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp YOLO_CONFIG_DIR=/tmp/ultralytics MPLCONFIGDIR=/tmp/mpl \
    YOLO_DIR=/app/models CONFIG_DIR=/config TZ=America/Phoenix

# ffmpeg, fonts for covers/titles, tz data for "game day", flock + make, OpenCV libs
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg fonts-dejavu-core fonts-liberation tzdata make curl ca-certificates \
        util-linux procps libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

# cloudflared (temporary upload link for Instagram) + supercronic (cron made for containers)
RUN ARCH="${TARGETARCH:-$(dpkg --print-architecture)}" \
 && curl -fsSL -o /usr/local/bin/cloudflared \
      "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${ARCH}" \
 && curl -fsSL -o /usr/local/bin/supercronic \
      "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC}/supercronic-linux-${ARCH}" \
 && chmod +x /usr/local/bin/cloudflared /usr/local/bin/supercronic

RUN pip install numpy pillow gradio_client
# Pose + ball detector (CPU build of torch: works on any server, no NVIDIA driver needed)
RUN if [ "$POSE" = "1" ]; then \
      pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu \
      && pip install ultralytics \
      && mkdir -p /app/models && cd /app/models \
      && python -c "from ultralytics import YOLO; YOLO('yolo11s.pt'); YOLO('yolo11s-pose.pt')" \
      && chmod -R a+r /app/models && rm -rf /tmp/ultralytics; \
    fi
# formulas on the freeze Reels (own layer: the big detector above is not installed again)
RUN pip install matplotlib

WORKDIR /app/socialnetwork
COPY . /app/socialnetwork
# player recognition model (17 MB), used to follow a player and to sort plays per player
RUN if [ "$POSE" = "1" ]; then python3 -c "import people, urllib.request as u, os; \
      u.urlretrieve(people.URL, os.path.join('/app/models', people.WEIGHTS))" \
      && chmod a+r /app/models/* && python3 people.py; fi
# draw every freeze card once: a missing package stops the build here, not a post later
RUN python3 brain.py --check && rm -rf /tmp/mpl
RUN chmod +x run_volley_highlights.sh docker/entrypoint.sh dock \
 && python3 -c "import ig_reels; ig_reels.ensure_titles()" \
 && mkdir -p /app/artifacts/volleyball /config && chmod 777 /app/artifacts /app/artifacts/volleyball /config

ENTRYPOINT ["/app/socialnetwork/docker/entrypoint.sh"]
CMD ["help"]
