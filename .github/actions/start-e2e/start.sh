#!/usr/bin/env bash
set -euo pipefail
trap 'echo "$?" > "$RUNNER_TEMP/e2e-stack.exit"' EXIT

files=(-f docker-compose.e2e.ci.yml)
case "$1" in
  web-next) files+=(-f docker-compose.e2e.web-app.yml) ;;
  svelte) ;;
  *) exit 2 ;;
esac

case "$2" in
  true)
    for image in e2e-backend e2e-tools; do
      docker load --input "$RUNNER_TEMP/e2e-images/$image.tar"
      docker image inspect "eneo-$image:$GITHUB_SHA" --format '{{.Id}}'
    done
    echo "Images loaded after ${SECONDS}s"
    files+=(-f docker-compose.e2e.images.yml)
    build=--no-build
    ;;
  false) build=--build ;;
  *) exit 2 ;;
esac

docker compose "${files[@]}" up -d "$build" --wait
echo "Stack healthy after ${SECONDS}s"
