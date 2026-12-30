#!/usr/bin/env bash
set -euo pipefail

PLUGIN_NAME="xapk-installer-armadaos"
OUT_ZIP="${1:-${PLUGIN_NAME}.zip}"

npm run build

STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p "${STAGE}/${PLUGIN_NAME}"
cp -a plugin.json package.json main.py dist py_modules "${STAGE}/${PLUGIN_NAME}/"
find "${STAGE}/${PLUGIN_NAME}" -name "__pycache__" -type d -exec rm -rf {} +

(cd "${STAGE}" && zip -r "${OLDPWD}/${OUT_ZIP}" "${PLUGIN_NAME}")
echo "Created ${OUT_ZIP}"
