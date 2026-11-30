# syntax=docker/dockerfile:1

# Engram — Linux container image.
#
# Three stages: build the React frontend, resolve the Python venv, then assemble
# a Debian runtime. MakeMKV is intentionally NOT baked in — it is compiled into a
# persistent volume on first start (see docker/install-makemkv.sh) so this image
# never redistributes MakeMKV binaries.
#
# Debian 13 (trixie) throughout (SPEC-ENC-01): bookworm's ffmpeg 5.1 has no
# av1_vaapi encoder; trixie's 7.1 does.  See BUILD-NOTES-ENC-01.md.

# VA-API userspace driver.  Default: the main-component build the spec named.
# Debian describes that build's encoders as "JPEG, AVC, HEVC and VP9", so if
# vainfo on the target GPU shows no VAProfileAV1Profile0 encode entrypoint,
# rebuild with --build-arg INTEL_MEDIA_DRIVER=intel-media-va-driver-non-free
# (the non-free component is then enabled for that one package).
ARG INTEL_MEDIA_DRIVER=intel-media-va-driver

# ---------------------------------------------------------------------------
# Stage 1: frontend build (Vite -> static SPA)
# ---------------------------------------------------------------------------
FROM node:24-trixie-slim AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# vite.config.ts reads the app version from the backend package (../backend/app/__init__.py).
COPY backend/app/__init__.py /build/backend/app/__init__.py
RUN npm run build
# Output: /build/frontend/dist

# ---------------------------------------------------------------------------
# Stage 2: Python dependency resolution (uv -> .venv)
# ---------------------------------------------------------------------------
FROM python:3.11-slim-trixie AS backend-builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Resolve deps first (cached unless the lockfile changes). The project itself is
# not installed (no [build-system]); it runs from source — mirrors CI's
# `uv sync --no-install-project`.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev
# Output: /app/.venv

# ---------------------------------------------------------------------------
# Stage 3: runtime
# ---------------------------------------------------------------------------
FROM python:3.11-slim-trixie AS runtime
ARG INTEL_MEDIA_DRIVER

# Runtime tools + MakeMKV build toolchain (needed for the first-run compile) +
# gosu (privilege drop). The toolchain inflates the image but is the cost of
# keeping MakeMKV out of the published layers.
# VA-API: --no-install-recommends means ffmpeg pulls libva but NO driver (that
# is why the bookworm image had no iHD_drv_video.so), so the driver, libva and
# vainfo are named explicitly.
RUN case "${INTEL_MEDIA_DRIVER}" in \
        *-non-free) sed -i 's/^Components: main$/Components: main non-free non-free-firmware/' \
                        /etc/apt/sources.list.d/debian.sources ;; \
    esac \
    && apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libva2 \
        libva-drm2 \
        "${INTEL_MEDIA_DRIVER}" \
        vainfo \
        libsndfile1 \
        util-linux \
        eject \
        ca-certificates \
        curl \
        gosu \
        build-essential \
        pkg-config \
        libc6-dev \
        libssl-dev \
        libexpat1-dev \
        libavcodec-dev \
        zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# Build-time VA-API smoke check.  No GPU exists during `docker build`, so vainfo
# cannot enumerate a device here; what CAN break at build time is checked:
# ffmpeg exposes av1_vaapi, the iHD driver is installed and all of its shared
# libraries resolve, and vainfo is present.  The device-level check runs at
# container start (entrypoint step 5b) and in the hook's own probe.
RUN set -eu; \
    ffmpeg -hide_banner -encoders 2>/dev/null | grep -E '^ V\S* +av1_vaapi ' ; \
    drv=/usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so; \
    test -f "$drv"; \
    if ldd "$drv" | grep 'not found'; then echo "iHD driver has unresolved libraries" >&2; exit 1; fi; \
    command -v vainfo; \
    ffmpeg -hide_banner -version | head -n1

WORKDIR /app

# Python venv + application source.
COPY --from=backend-builder /app/.venv /app/.venv
COPY backend/ /app/
# Bundled SPA. main.py serves it from "<main.py dir>/static" -> /app/app/static.
COPY --from=frontend-builder /build/frontend/dist /app/app/static

# Entrypoint + MakeMKV installer.
COPY docker/entrypoint.sh docker/install-makemkv.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/entrypoint.sh /usr/local/bin/install-makemkv.sh

ENV PATH="/app/.venv/bin:$PATH" \
    HOME=/config \
    HF_HOME=/config/.cache/huggingface \
    DATABASE_URL="sqlite+aiosqlite:////config/.engram/engram.db" \
    HOST=0.0.0.0 \
    PORT=8000 \
    DEBUG=false \
    PUID=1000 \
    PGID=1000 \
    MAKEMKV_VERSION=latest

EXPOSE 8000
VOLUME ["/config"]

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
