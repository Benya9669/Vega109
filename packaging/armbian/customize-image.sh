#!/usr/bin/env bash
set -euo pipefail
# Example Armbian userpatches/customize-image.sh fragment.
#
# Put the Vega repository into your build tree at:
#   userpatches/overlay/OrangePlay/
# and use this file as (or source it from) userpatches/customize-image.sh.
# The overlay is bind-mounted to /tmp/overlay inside the image chroot.
#
# install.sh --offline installs packages, files, units and enables them without
# trying to start systemd inside the chroot. The first boot starts the lingering
# "vega" user session.
#
# Usage in customize-image.sh:
#   source /tmp/overlay/OrangePlay/packaging/armbian/customize-image.sh
# or copy this file to userpatches/customize-image.sh.

RELEASE=${1:-trixie}
LINUXFAMILY=${2:-sunxi}
BOARD=${3:-orangepizero2w}
BUILD_DESKTOP=${4:-no}

Main() {
    local src=/tmp/overlay/OrangePlay/install.sh
    if [[ ! -f "$src" ]]; then
        echo "Vega: install.sh not found under /tmp/overlay" >&2
        return 1
    fi
    local repo
    repo=$(dirname "$src")
    echo "Vega: installing offline from $repo (${RELEASE}/${BOARD})"
    ( cd "$repo" && bash ./install.sh --offline )
}

Main "$@"
