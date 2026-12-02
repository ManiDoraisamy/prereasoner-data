#!/usr/bin/env bash
# Release step that moves traffic: all of a Cloud Run service's traffic goes to one revision, and every tag on any
# other revision is removed in the same command, so the service is left with exactly one deployed revision.
# A tagged revision stays reachable and keeps its minimum instances running (the engine: two 4 vCPU / 16 GiB
# instances, CPU always allocated) whether or not it takes traffic. A rollback names the old revision with this
# same script; it needs no tag.
#
#   infra/shift_traffic.sh <service> <revision>      e.g. infra/shift_traffic.sh prereasoner-api prereasoner-api-00410-pam
#
# REGION and PROJECT default to the hosted deployment's.
set -euo pipefail

if [ $# -ne 2 ]; then
  echo "usage: $0 <service> <revision>" >&2
  exit 2
fi
service=$1
revision=$2
region=${REGION:-us-central1}
project=${PROJECT:-prereasoner-inference}
where=(--region="$region" --project="$project")

traffic() {
  gcloud run services describe "$service" "${where[@]}" --flatten=status.traffic \
    --format='csv[no-heading](status.traffic.revisionName,status.traffic.tag,status.traffic.percent)'
}

gcloud run services update-traffic "$service" --to-revisions="$revision=100" "${where[@]}" >/dev/null

stale=$(traffic | awk -F, -v keep="$revision" '$1 != keep && $2 != "" {print $2}' | paste -sd, -)
if [ -n "$stale" ]; then
  echo "removing tags on other revisions: $stale"
  gcloud run services update-traffic "$service" --remove-tags="$stale" "${where[@]}" >/dev/null
fi

left=$(traffic | awk -F, -v keep="$revision" '$1 != keep {print}')
if [ -n "$left" ]; then
  echo "FAILED: $service still routes or tags another revision:" >&2
  echo "$left" >&2
  exit 1
fi
echo "$service: one deployed revision, $revision, 100% of traffic"
