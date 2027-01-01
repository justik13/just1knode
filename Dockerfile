FROM python:3.12.16-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    unzip \
    ca-certificates \
    procps \
    && rm -rf /var/lib/apt/lists/*

# Download and install official Xray-core
ARG XRAY_VERSION=26.12.22
ARG XRAY_SHA256_64=70d9c5eaee8950b117c1a00ee118ae1e65d3bfd4217c7447a4b37b0cb9d7d34e
RUN set -eux; \
    curl -fsSL -o /tmp/xray.zip "https://github.com/XTLS/Xray-core/releases/download/v${XRAY_VERSION}/Xray-linux-64.zip"; \
    echo "${XRAY_SHA256_64}  /tmp/xray.zip" | sha256sum -c -; \
    mkdir -p /usr/local/share/xray /usr/local/etc/xray; \
    unzip -q /tmp/xray.zip xray -d /usr/local/bin/; \
    unzip -q /tmp/xray.zip geoip.dat geosite.dat -d /usr/local/share/xray/ || true; \
    rm -f /tmp/xray.zip; \
    chmod +x /usr/local/bin/xray; \
    xray version

# Setup directories for just1knode runtime
RUN mkdir -p /etc/just1knode /var/lib/xray-api /run /var/log/xray /opt/just1knode

WORKDIR /opt/just1knode

# Install python dependencies for xray_api
COPY scripts/xray_api/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Copy node application files
COPY . .

# Ensure entrypoint is executable
RUN chmod +x docker-entrypoint.sh

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/opt/just1knode/scripts/xray_api

EXPOSE 8444

ENTRYPOINT ["./docker-entrypoint.sh"]
