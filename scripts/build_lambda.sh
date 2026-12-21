#!/usr/bin/env bash
# Builds build/lambda: the API and jobs code plus its Linux (arm64) dependencies. Terraform zips it
# (infra/main/api.tf) and both Lambdas use the same zip (infra/main/jobs.tf).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=build/lambda
rm -rf "$OUT" && mkdir -p "$OUT"
python -m pip install -q --disable-pip-version-check --no-compile --target "$OUT" -r requirements-lambda.txt \
  --platform manylinux2014_aarch64 --platform manylinux_2_28_aarch64 \
  --python-version 3.13 --implementation cp --only-binary=:all:
cp main.py lambda_api.py lambda_jobs.py "$OUT/"
for dir in models routes services tasks utils; do cp -r "$dir" "$OUT/"; done
find "$OUT" -name __pycache__ -type d -prune -exec rm -rf {} +
rm -rf "$OUT/bin"
