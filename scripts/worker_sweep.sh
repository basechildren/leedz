#!/usr/bin/env bash
# Compare worker counts: for each N, run the worker tier with exactly N instances, send one tagged
# load run through the API, wait for it, and label it "N workers". The console's Load test page
# then compares the runs (Compare runs, pick the sweep).
#
# Usage:
#   scripts/worker_sweep.sh --local [--size 200] [--workers "1 2 4 8"]
#   scripts/worker_sweep.sh         [--size 200] [--workers "1 2 4 8"]   # Cloud Run, your gcloud login
#
# Local: docker compose --scale worker=N behind the nginx `workers` proxy; the worker count is put
# back as it was at the end.
# Cloud: gcloud run services update leadpulse-worker --min-instances=N --max-instances=N for each
# N (min = max removes cold starts from the measurement), then the original min and max are
# restored when the script ends, also on Ctrl-C or an error. Min instances are billed while set:
# 8 instances of 1 vCPU and 1 GiB cost about $0.01 a minute at instance-based list prices, so a
# sweep of 1+2+4+8 runs costs a few cents. Load inquiries use the deterministic extractor and
# captured email, so no Gemini calls and no mail. Each update rolls out a new worker revision.
# Needs gcloud, jq and uv; PROJECT and REGION default to the course project.

set -euo pipefail
cd "$(dirname "$0")/.."

LOCAL=0 SIZE=200 COUNTS="1 2 4 8"
while [ $# -gt 0 ]; do
  case $1 in
    --local) LOCAL=1 ;;
    --size) SIZE=$2; shift ;;
    --workers) COUNTS=$2; shift ;;
    -h | --help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

GROUP="sw$(date +%s)"
RESULTS=()

if [ "$LOCAL" = 1 ]; then
  ORIGINAL=$(docker compose ps -q worker | wc -l | tr -d ' ')
  restore() { echo "restoring $ORIGINAL worker containers"; docker compose up -d --no-recreate --scale "worker=$ORIGINAL" >/dev/null 2>&1 || true; }
  trap restore EXIT
  for n in $COUNTS; do
    echo "== $n workers"
    docker compose up -d --no-recreate --scale "worker=$n" >/dev/null 2>&1
    sleep 3 # nginx re-resolves the replicas every second
    # The JSON is built first: bash 3.2 brace-expands {a, b} inside $( ) in an array assignment.
    setup=$(printf '{"platform": "docker compose", "worker_containers": %s}' "$n")
    RESULTS+=("$(uv run python scripts/load_run.py --size "$SIZE" --workers "$n" --group "$GROUP" --setup "$setup")")
    echo "${RESULTS[${#RESULTS[@]} - 1]}"
  done
else
  PROJECT=${PROJECT:-leadpulse-cu}
  REGION=${REGION:-us-central1}
  gc() { gcloud --project "$PROJECT" --quiet "$@"; }
  WORKER=$(gc run services describe leadpulse-worker --region "$REGION" --format=json)
  API_URL=$(gc run services describe leadpulse-api --region "$REGION" --format='value(status.url)')
  if [ "$(jq -r '.metadata.annotations["run.googleapis.com/scalingMode"] // ""' <<<"$WORKER")" = manual ]; then
    # Manual scaling ignores min and max instances; at 0 the worker answers 503 to every push.
    echo "leadpulse-worker uses manual scaling; switch it back first:" >&2
    echo "  gcloud run services update leadpulse-worker --region $REGION --scaling=auto" >&2
    exit 1
  fi
  ann() { jq -r --arg k "$1" '.spec.template.metadata.annotations[$k] // ""' <<<"$WORKER"; }
  MIN=$(ann autoscaling.knative.dev/minScale)
  MAX=$(ann autoscaling.knative.dev/maxScale)
  CONCURRENCY=$(jq -r '.spec.template.spec.containerConcurrency // 80' <<<"$WORKER")
  echo "worker now: min ${MIN:-0}, max ${MAX:-default}, concurrency $CONCURRENCY"
  restore() {
    echo "restoring leadpulse-worker to min ${MIN:-0}, max ${MAX:-default}"
    gc run services update leadpulse-worker --region "$REGION" \
      --min-instances="${MIN:-0}" --max-instances="${MAX:-default}" >/dev/null
  }
  trap restore EXIT
  trap 'exit 130' INT TERM
  for n in $COUNTS; do
    echo "== $n workers"
    gc run services update leadpulse-worker --region "$REGION" --min-instances="$n" --max-instances="$n" >/dev/null
    sleep 20 # the new revision is serving; give its min instances time to start
    setup=$(printf '{"platform": "cloud run", "min_instances": %s, "max_instances": %s, "concurrency": %s}' "$n" "$n" "$CONCURRENCY")
    RESULTS+=("$(uv run python scripts/load_run.py --api "$API_URL" --identity-token --size "$SIZE" \
      --workers "$n" --group "$GROUP" --setup "$setup")")
    echo "${RESULTS[${#RESULTS[@]} - 1]}"
  done
fi

echo
echo "sweep $GROUP (open Load test, Compare runs, to see it side by side)"
printf '%-8s %10s %9s %9s %9s %12s\n' workers "per second" "p50 ms" "p95 ms" "p99 ms" "queue p50"
for line in "${RESULTS[@]}"; do
  jq -r '[.workers, .throughput_per_s, .p50, .p95, .p99, .queue_p50] | @tsv' <<<"$line" |
    awk -F'\t' '{printf "%-8s %10s %9s %9s %9s %12s\n", $1, $2, $3, $4, $5, $6}'
done
