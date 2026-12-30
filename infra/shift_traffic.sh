#!/usr/bin/env bash
# Release step that moves traffic: all of a Cloud Run service's traffic goes to one revision, and every tag on an
# older revision, and on one that served until this step, is removed in the same command, so the service is left with
# exactly one deployed revision. A newer tagged revision that served nothing is a release candidate at its gate and
# keeps its tag; one taken back is none.
# A tagged older revision is a second live version, reachable at its tag's URL. The engine's warm instances are a
# service-level minimum, divided among the revisions taking traffic (infra/main.tf), so a tag no longer keeps idle
# instances running unless a revision was deployed with its own minimum. A rollback names the old revision with this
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

# Revision names end in a five-digit sequence then a random suffix (prereasoner-api-00414-del): a larger
# sequence is a revision deployed after the target, a release candidate still at its gate, whose tag stays.
seq_of() { echo "$1" | sed -E 's/.*-0*([0-9]+)-[a-z0-9]+$/\1/'; }
target_seq=$(seq_of "$revision")

served=" $(traffic | awk -F, '$3 != "" && $3 != "0" {print $1}' | paste -sd' ' -) "
gcloud run services update-traffic "$service" --to-revisions="$revision=100" "${where[@]}" >/dev/null

stale_tags() {
  traffic | while IFS=, read -r name tag _; do
    [ "$name" = "$revision" ] || [ -z "$tag" ] && continue
    if [ "$(seq_of "$name")" -lt "$target_seq" ] || [[ "$served" == *" $name "* ]]; then echo "$tag"; fi
  done
  return 0
}

stale=$(stale_tags | paste -sd, -)
if [ -n "$stale" ]; then
  echo "removing tags on revisions that serve no more: $stale"
  gcloud run services update-traffic "$service" --remove-tags="$stale" "${where[@]}" >/dev/null
fi

routed=$(traffic | awk -F, -v keep="$revision" '$1 != keep && $3 != "" && $3 != "0" {print}')
left=$(stale_tags)
if [ -n "$routed$left" ]; then
  echo "FAILED: $service still routes or tags another revision:" >&2
  echo "$routed $left" >&2
  exit 1
fi
newer=$(traffic | awk -F, -v keep="$revision" '$1 != keep && $2 != "" {print $1 " (" $2 ")"}' | paste -sd' ' -)
echo "$service: one deployed revision, $revision, 100% of traffic"
if [ -n "$newer" ]; then
  echo "newer candidates kept tagged (no traffic, no warm instances): $newer"
fi
