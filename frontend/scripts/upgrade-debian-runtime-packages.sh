#!/bin/sh
set -eu

# Debian backports for CVE-2026-85091 (zlib) and CVE-2025-6020 (PAM).
apt-get -o APT::Update::Error-Mode=any update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --only-upgrade \
    libpam-modules libpam-modules-bin libpam-runtime libpam0g zlib1g
rm -rf /var/lib/apt/lists/*
