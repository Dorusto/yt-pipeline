# SPDX-License-Identifier: AGPL-3.0-or-later
# Image for the `openshorts` engine of shorts_generator.py. Built by
# scripts/openshorts_setup.py from an unmodified OpenShorts checkout (MIT).
# Faces are found on the processor and the picture is rendered on an NVIDIA card
# when there is one: about 5 GB, against 15 GB with the CUDA libraries.
FROM python:3.11-slim-trixie AS python
WORKDIR /src
COPY requirements.txt requirements-cpu.lock ./
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu \
      $(grep -E '^(torch|torchvision)==' requirements.txt) \
 && pip install --no-cache-dir --no-deps -r requirements-cpu.lock

FROM rust:1-slim-trixie AS osrender
RUN apt-get update && apt-get install -y --no-install-recommends \
      pkg-config clang libclang-dev libavcodec-dev libavformat-dev libavutil-dev \
      libavfilter-dev libavdevice-dev libswscale-dev libswresample-dev libass-dev \
 && rm -rf /var/lib/apt/lists/*
COPY osrender /src/osrender
RUN cd /src/osrender && cargo build --release --locked && cp target/release/osrender /usr/local/bin/

FROM python:3.11-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 fontconfig fonts-liberation \
 && rm -rf /var/lib/apt/lists/*
COPY --from=python /opt/venv /opt/venv
COPY --from=osrender /usr/local/bin/osrender /usr/local/bin/osrender
WORKDIR /app
COPY . .
ENV PATH="/app/bin:/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 FFMPEG_THREADS=4 \
    HOME=/tmp YOLO_CONFIG_DIR=/tmp MPLCONFIGDIR=/tmp
# The face model is fetched now: the container runs without a network.
RUN python -c "from ultralytics import YOLO; YOLO('yolov8n.pt')" && chmod a+r yolov8n.pt
