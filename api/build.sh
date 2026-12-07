#!/usr/bin/env bash
set -euo pipefail

rm -f ../IMAGE_NAME

BASE_IMAGE="harbor.ge.cn/gdios/dify/dify-api-base-with-dependency:rocky96-node22-python312.20260409091931_mix"

IMAGE_NAME="harbor.ge.cn/gdios/dify/dify-api"
VERSION=$(grep "^version" pyproject.toml | cut -d"=" -f2 | tr -d ' "')
TIMESTAMP=$(date +"%Y%m%d%H%M%S")

echo "Building api Docker image: "$IMAGE_NAME":"$VERSION"."$TIMESTAMP"_mix..."
docker buildx build --build-arg BASE_IMAGE="${BASE_IMAGE}" -t "$IMAGE_NAME":"$VERSION"."$TIMESTAMP"_mix --platform=linux/amd64,linux/arm64 . --push
echo "Api Docker image built successfully: "$IMAGE_NAME":"$VERSION"."$TIMESTAMP"_mix"
echo "$IMAGE_NAME":"$VERSION"."$TIMESTAMP"_mix >> ../IMAGE_NAME
