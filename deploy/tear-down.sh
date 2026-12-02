#!/usr/bin/env bash
# Delete the Azure resource group and everything in it.
#
#   ./tear-down.sh
#
# This is irreversible: the VM, its disk, the public IP and the demo database all
# go. Run it when the demo is over so the VM stops costing money.

set -euo pipefail
cd "$(dirname "$0")"

if [[ -f .vm ]]; then
  # shellcheck disable=SC1091
  source .vm
fi

RG="${RG:-reli-store-demo}"

command -v az >/dev/null || { echo "az CLI not found." >&2; exit 1; }
az account show >/dev/null 2>&1 || {
  echo "Not logged in. Run: az login --scope https://management.core.windows.net//.default" >&2
  exit 1
}

if ! az group exists --name "$RG" | grep -q true; then
  echo "Resource group '$RG' does not exist. Nothing to do."
  exit 0
fi

echo "Resources in '$RG':"
az resource list --resource-group "$RG" --query "[].{name:name, type:type}" -o table

cat <<EOF

This permanently deletes resource group '$RG' and every resource above,
including the VM disk and the demo database.
EOF

read -r -p $'\nType the resource group name to confirm: ' typed
[[ "$typed" == "$RG" ]] || { echo "Name did not match. Aborted."; exit 1; }

echo
echo "Deleting (runs in the background on Azure; takes a few minutes)..."
az group delete --name "$RG" --yes --no-wait

rm -f .vm
echo "Requested. Check with: az group exists --name $RG"
