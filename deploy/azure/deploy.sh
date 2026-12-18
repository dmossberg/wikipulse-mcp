#!/usr/bin/env bash
# Deploy WikiPulse to Azure Container Apps (Consumption plan) on a daily schedule that stays
# inside the monthly free grant: 0.25 vCPU / 0.5 GiB for 6 h/day is ~180 h/month (grant covers ~200 h).
#
#   az login            # or: az login --service-principal -u $CLIENT_ID -p $CLIENT_SECRET --tenant $TENANT_ID
#   ./deploy/azure/deploy.sh
#
# Override any of these with environment variables. ALWAYS_ON=1 keeps one replica 24/7 (~$20/month).
set -euo pipefail

RG=${RG:-wikipulse-rg}
LOCATION=${LOCATION:-westeurope}
ENV_NAME=${ENV_NAME:-wikipulse-env}
APP=${APP:-wikipulse}
IMAGE=${IMAGE:-ghcr.io/dmossberg/wikipulse-mcp:latest}
TZ_NAME=${TZ_NAME:-Europe/Madrid}
START_CRON=${START_CRON:-"0 8 * * *"}
END_CRON=${END_CRON:-"0 14 * * *"}
ALWAYS_ON=${ALWAYS_ON:-0}
# GHCR packages start private. Either make the package public once (GitHub > Packages > wikipulse-mcp >
# Package settings > Change visibility), or set GHCR_USER and GHCR_TOKEN (a PAT with read:packages).
registry=()
if [[ -n "${GHCR_TOKEN:-}" ]]; then
  # az reads "@file" argument values from the file, which keeps the token out of process arguments.
  token_file=$(mktemp)
  trap 'rm -f "$token_file"' EXIT
  chmod 600 "$token_file"
  printf '%s' "$GHCR_TOKEN" > "$token_file"
  registry=(--registry-server ghcr.io --registry-username "${GHCR_USER:?set GHCR_USER}" --registry-password "@$token_file")
fi

az extension add --name containerapp --upgrade --only-show-errors
az group create -n "$RG" -l "$LOCATION" -o none

if ! az containerapp env show -n "$ENV_NAME" -g "$RG" -o none 2>/dev/null; then
  # No Log Analytics workspace: avoids its per-GB ingestion charge. Use `az containerapp logs show` instead.
  az containerapp env create -n "$ENV_NAME" -g "$RG" -l "$LOCATION" --logs-destination none -o none
fi

if [[ "$ALWAYS_ON" == "1" ]]; then
  scale=(--min-replicas 1 --max-replicas 1)
else
  scale=(--min-replicas 0 --max-replicas 1
    --scale-rule-name daily-window --scale-rule-type cron
    --scale-rule-metadata "timezone=$TZ_NAME" "start=$START_CRON" "end=$END_CRON" "desiredReplicas=1")
fi

if az containerapp show -n "$APP" -g "$RG" -o none 2>/dev/null; then
  if ((${#registry[@]})); then
    az containerapp registry set -n "$APP" -g "$RG" --server ghcr.io --username "$GHCR_USER" --password "@$token_file" -o none
  fi
  az containerapp update -n "$APP" -g "$RG" --image "$IMAGE" --cpu 0.25 --memory 0.5Gi "${scale[@]}" -o none
else
  az containerapp create -n "$APP" -g "$RG" --environment "$ENV_NAME" --image "$IMAGE" \
    --ingress external --target-port 8000 --transport auto \
    --cpu 0.25 --memory 0.5Gi "${scale[@]}" ${registry[@]+"${registry[@]}"} -o none
fi

FQDN=$(az containerapp show -n "$APP" -g "$RG" --query properties.configuration.ingress.fqdn -o tsv)
# The server's DNS-rebinding check must accept the public hostname.
# A fresh revision suffix also forces a new revision, so a re-pushed :latest is pulled again.
az containerapp update -n "$APP" -g "$RG" --set-env-vars "WIKIPULSE_ALLOWED_HOSTS=$FQDN,$FQDN:*" \
  --revision-suffix "r$(date +%s)" -o none

echo "MCP endpoint: https://$FQDN/mcp"
if [[ "$ALWAYS_ON" != "1" ]]; then
  echo "Runs daily $START_CRON -> $END_CRON ($TZ_NAME); scaled to zero otherwise."
fi
