#!/usr/bin/env bash
# Build the two images for this host and exercise a disposable two-node cluster.
set -euo pipefail
if [[ $# -ne 1 || -e "$1" ]]; then
    echo 'Usage: bash replay.sh NEW_RESULTS_DIRECTORY' >&2
    exit 2
fi

here=$(cd "$(dirname "$0")" && pwd)
result=$(realpath -m -- "$1")
mkdir -m 700 -- "$result"
trial=$(mktemp -d)
profile="sdi-ivmove-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
export KUBECONFIG="$trial/kubeconfig"
cluster_started=false
base_tag="$profile:clearance"
journal_tag="$profile:journal"

cleanup() {
    if [[ "$cluster_started" == true ]]; then
        if ! minikube --profile "$profile" delete >"$result/cluster-cleanup.log" 2>&1; then
            echo "Cleanup failed for $profile; inspect $result/cluster-cleanup.log" >&2
            return 1
        fi
        if docker network inspect "$profile" >/dev/null 2>&1; then
            docker network rm "$profile" >>"$result/cluster-cleanup.log" || return 1
        fi
    fi
    for tag in "$base_tag" "$journal_tag"; do
        if docker image inspect "$tag" >/dev/null 2>&1; then
            docker image rm "$tag" >>"$result/images-cleanup.log" 2>&1 || return 1
        fi
    done
    rm -rf -- "$trial"
}
if [[ -e "${MINIKUBE_HOME:-$HOME/.minikube}/profiles/$profile" ]] ||
    docker container inspect "$profile" >/dev/null 2>&1 || docker network inspect "$profile" >/dev/null 2>&1 ||
    docker image inspect "$base_tag" >/dev/null 2>&1 || docker image inspect "$journal_tag" >/dev/null 2>&1; then
    echo "The generated test name is already in use: $profile" >&2
    rmdir "$trial"
    exit 1
fi
trap 'status=$?; cleanup || exit 1; exit "$status"' EXIT
unset PYTHONOPTIMIZE
export PYTHONDONTWRITEBYTECODE=1
printf '%s\n' "$profile" >"$result/profile.txt"

runtime="$here/../runtime"
mkdir "$trial/journal"
cp "$runtime/Dockerfile" "$runtime/measure.py" "$trial/journal/"
cp "$here/journal_server.py" "$trial/journal/server.py"
docker build --network=none --tag "$base_tag" "$runtime" >"$result/base-image-build.log" 2>&1
docker build --network=none --tag "$journal_tag" "$trial/journal" >"$result/journal-image-build.log" 2>&1
baseline_id=$(docker image inspect --format '{{.Id}}' "$base_tag")
journal_id=$(docker image inspect --format '{{.Id}}' "$journal_tag")
docker image save --output "$trial/base.tar" "$base_tag"
docker image save --output "$trial/journal.tar" "$journal_tag"

start=(minikube start --profile "$profile" --nodes=2 --driver=docker --container-runtime=containerd
       --kubernetes-version=v1.32.0 --cpus=2 --memory=3400mb --keep-context)
cluster_started=true
if ! "${start[@]}" >"$result/cluster-start.log" 2>&1; then
    grep -q RUNTIME_ENABLE "$result/cluster-start.log" || exit 1
    "${start[@]}" >"$result/cluster-start-retry.log" 2>&1
fi
minikube --profile "$profile" image load "$trial/base.tar" >"$result/image-load.log" 2>&1
minikube --profile "$profile" image load "$trial/journal.tar" >>"$result/image-load.log" 2>&1
# Assign the bundle's two image names only inside the disposable cluster.
for node in "$profile" "$profile-m02"; do
    docker exec "$node" ctr -n k8s.io images tag "docker.io/library/$base_tag" \
        docker.io/library/sdi-patrol:20261127-1 >>"$result/image-load.log"
    docker exec "$node" ctr -n k8s.io images tag "docker.io/library/$journal_tag" \
        docker.io/library/sdi-patrol:20261127-journal1 >>"$result/image-load.log"
done
python3 "$here/run_trial.py" --profile "$profile" --kubeconfig "$KUBECONFIG" \
    --bundle "$here/male-bundle.json" --probe "$here/probe.py" --storage "$here/journal-storage.yaml" \
    --output "$result/evidence" --baseline-id "$baseline_id" --journal-id "$journal_id"
python3 "$here/verify.py" "$result/evidence"
python3 "$here/durability.py" "$result/evidence"
