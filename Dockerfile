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
# BuildKit's built-in target arch (amd64 / arm64). The Intel iHD driver and
# libigdgmm12 exist only for amd64; arm64 builds skip them and the encode hook
# falls back to libsvtav1 there (SPEC-049).
ARG TARGETARCH

# Runtime tools + MakeMKV build toolchain (needed for the first-run compile) +
# gosu (privilege drop). The toolchain inflates the image but is the cost of
# keeping MakeMKV out of the published layers.
# VA-API: --no-install-recommends means ffmpeg pulls libva but NO driver (that
# is why the bookworm image had no iHD_drv_video.so), so libva and vainfo are
# named explicitly.
#
# iHD driver: Debian trixie ships only 25.2.3, whose init FAILS on the Wildcat
# Lake iGPU (va_openDriver() returns 1). Measured working: Ubuntu resolute's
# intel-media-va-driver-non-free 26.1.2+ds1-1 (va_openDriver() returns 0,
# VAProfileAV1Profile0 : VAEntrypointEncSlice present, real av1_vaapi encode
# produces a valid 1920x1080 av1 stream). Install ONLY its iHD_drv_video.so —
# do not add Ubuntu apt sources or replace Debian's userspace libva: the .so
# resolves cleanly against trixie's libva 2.22.0 with no missing libraries.
# Pinned by URL + SHA512 from `apt-get download --print-uris` on the CT100 host.
ARG IHD_DEB_URL=http://archive.ubuntu.com/ubuntu/pool/multiverse/i/intel-media-driver-non-free/intel-media-va-driver-non-free_26.1.2%2bds1-1_amd64.deb
ARG IHD_DEB_SHA512=2539462eee80c268f5faa6d1b4d062b8a28996878dfa41f97878fe67ab1be88baed6476799882eb95c8ad06fc84f6b10525f6b668faaff5e4938fde6f4d57175
RUN if [ "$TARGETARCH" = "amd64" ]; then arch_pkgs="libigdgmm12"; else arch_pkgs=""; fi \
    && apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libva2 \
        libva-drm2 \
        $arch_pkgs \
        vainfo \
        dpkg-dev \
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

# Install the pinned Ubuntu iHD 26.1.2 driver (see rationale above). dpkg-deb
# extracts without registering a package, so Debian's apt state stays clean and
# no Ubuntu libraries leak into the image. SHA512 pins the exact binary.
# amd64 only: the pinned .deb is an _amd64 build.
RUN set -eu; \
    if [ "$TARGETARCH" != "amd64" ]; then \
        echo "Skipping Intel iHD driver install on $TARGETARCH (amd64-only)"; \
        exit 0; \
    fi; \
    curl -fsSL "$IHD_DEB_URL" -o /tmp/iHD.deb; \
    echo "$IHD_DEB_SHA512  /tmp/iHD.deb" | sha512sum -c -; \
    dpkg-deb -x /tmp/iHD.deb /tmp/iHDpkg; \
    drv=/usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so; \
    test -f /tmp/iHDpkg"$drv"; \
    install -m 0644 /tmp/iHDpkg"$drv" "$drv"; \
    rm -rf /tmp/iHD.deb /tmp/iHDpkg

# Build-time VA-API smoke check.  No GPU exists during `docker build`, so vainfo
# cannot enumerate a device here; what CAN break at build time is checked:
# ffmpeg exposes av1_vaapi, the iHD driver is installed and all of its shared
# libraries resolve, and vainfo is present.  The device-level check runs at
# container start (entrypoint step 5b) and in the hook's own probe.
# The iHD driver checks run on amd64 only (no driver is installed elsewhere).
RUN set -eu; \
    ffmpeg -hide_banner -encoders 2>/dev/null | grep -E '^ V\S* +av1_vaapi ' ; \
    if [ "$TARGETARCH" = "amd64" ]; then \
        drv=/usr/lib/x86_64-linux-gnu/dri/iHD_drv_video.so; \
        test -f "$drv"; \
        if ldd "$drv" | grep 'not found'; then echo "iHD driver has unresolved libraries" >&2; exit 1; fi; \
    else \
        echo "Skipping iHD driver checks on $TARGETARCH (amd64-only)"; \
    fi; \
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
