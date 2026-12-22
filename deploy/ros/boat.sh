#!/usr/bin/env bash
set -euo pipefail

boat=${1:-}
case "$boat" in
  blueboat) variant= ;;
  heron) variant=bluerobotics ;;
  surveyor) variant=surveyor ;;
  bench) variant= ;;
  *) echo "Usage: $0 {bench|heron|blueboat|surveyor} ENV_FILE [compose arguments]" >&2; exit 2 ;;
esac

config=${2:?Pass a boat environment file}
shift 2
if (( $# == 0 )); then
    set -- up -d --build
fi
directory=$(cd -- "$(dirname -- "$0")" && pwd)
files=(-f "$directory/compose.yaml")
if [[ "$boat" == blueboat ]]; then files=(-f "$directory/compose.blueboat.yaml"); fi
if [[ -n "$variant" ]]; then
    files+=(-f "$directory/compose.$variant.yaml")
fi
export BOAT_ID="$boat" BOAT_PROFILE="$boat"
if [[ "$boat" == bench ]]; then
    export BOAT_PROFILE=heron
fi
exec docker compose --project-name "mission-control-$boat" --env-file "$config" "${files[@]}" "$@"
