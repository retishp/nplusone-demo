#!/usr/bin/env bash
# Create the Azure VM that hosts the demo.
#
#   ./provision-azure.sh
#
# Creates a resource group, an Ubuntu 22.04 VM with Docker preinstalled, and
# network rules allowing SSH from your current IP and HTTP from anywhere.
# Writes the resulting connection details to deploy/.vm so deploy.sh can find
# them. Run tear-down.sh to remove everything.
#
# Override any of these by exporting them first.

set -euo pipefail
cd "$(dirname "$0")"

RG="${RG:-reli-store-demo}"
LOCATION="${LOCATION:-eastus}"
VM_NAME="${VM_NAME:-reli-store}"
VM_SIZE="${VM_SIZE:-Standard_B2s}"
ADMIN_OS_USER="${ADMIN_OS_USER:-azureuser}"
# `Ubuntu2204` is an az CLI image alias. If your CLI version does not know it,
# pass the full URN instead:
#   IMAGE=Canonical:0001-com-ubuntu-server-jammy:22_04-lts-gen2:latest
IMAGE="${IMAGE:-Ubuntu2204}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/id_ed25519.pub}"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n%s\n' "$*" >&2; exit 1; }

# --- preflight --------------------------------------------------------------

command -v az >/dev/null || die "az CLI not found. brew install azure-cli"
[[ -f "$SSH_KEY" ]] || die "No SSH public key at $SSH_KEY. Generate one with: ssh-keygen -t ed25519"

if ! az account show >/dev/null 2>&1; then
  die "Not logged in to Azure. Run:
  az login --scope https://management.core.windows.net//.default"
fi

SUB_NAME=$(az account show --query name -o tsv)
SUB_ID=$(az account show --query id -o tsv)

# Your current public IP, so SSH is not open to the world.
MY_IP=$(curl -fsS --max-time 10 https://api.ipify.org || true)
[[ -n "$MY_IP" ]] || die "Could not determine your public IP. Set MY_IP=... and re-run."

say "About to create:"
cat <<EOF
  subscription   $SUB_NAME ($SUB_ID)
  resource group $RG
  location       $LOCATION
  VM             $VM_NAME ($VM_SIZE, $IMAGE)
  os user        $ADMIN_OS_USER
  ssh key        $SSH_KEY
  SSH (port 22)  allowed from $MY_IP only
  HTTP (port 80) allowed from the internet

This creates billable resources. A Standard_B2s runs roughly \$0.05/hour.
EOF

read -r -p $'\nProceed? [y/N] ' reply
[[ "$reply" =~ ^[Yy]$ ]] || die "Aborted."

# --- resource group ---------------------------------------------------------

say "Creating resource group $RG"
az group create --name "$RG" --location "$LOCATION" --output none

# --- VM ---------------------------------------------------------------------
#
# cloud-init installs Docker at first boot, so deploy.sh has nothing to set up.

say "Creating VM $VM_NAME (a few minutes)"
az vm create \
  --resource-group "$RG" \
  --name "$VM_NAME" \
  --image "$IMAGE" \
  --size "$VM_SIZE" \
  --admin-username "$ADMIN_OS_USER" \
  --ssh-key-values "$SSH_KEY" \
  --public-ip-sku Standard \
  --os-disk-size-gb 32 \
  --custom-data cloud-init.yaml \
  --output none

# --- network rules ----------------------------------------------------------
#
# `az vm create` opens 22 to the internet by default. Narrow it to this machine,
# then open 80 for the site.

say "Setting network rules"
NSG=$(az network nsg list --resource-group "$RG" --query "[0].name" -o tsv)

az network nsg rule create \
  --resource-group "$RG" --nsg-name "$NSG" \
  --name allow-ssh-from-me --priority 300 \
  --source-address-prefixes "$MY_IP" \
  --destination-port-ranges 22 --protocol Tcp --access Allow \
  --description "SSH from the operator's IP only" \
  --output none

az network nsg rule create \
  --resource-group "$RG" --nsg-name "$NSG" \
  --name allow-http --priority 310 \
  --source-address-prefixes '*' \
  --destination-port-ranges 80 --protocol Tcp --access Allow \
  --description "Public site" \
  --output none

# Remove the permissive default SSH rule if az created one.
az network nsg rule delete \
  --resource-group "$RG" --nsg-name "$NSG" --name default-allow-ssh \
  --output none 2>/dev/null || true

# --- results ----------------------------------------------------------------

PUBLIC_IP=$(az vm show -d --resource-group "$RG" --name "$VM_NAME" --query publicIps -o tsv)
FQDN=$(az vm show -d --resource-group "$RG" --name "$VM_NAME" --query fqdns -o tsv)

cat > .vm <<EOF
# Written by provision-azure.sh — read by deploy.sh.
RG=$RG
VM_NAME=$VM_NAME
VM_USER=$ADMIN_OS_USER
VM_IP=$PUBLIC_IP
VM_FQDN=$FQDN
EOF

say "Waiting for cloud-init to finish installing Docker"
for _ in $(seq 1 40); do
  if ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 \
       "$ADMIN_OS_USER@$PUBLIC_IP" 'command -v docker >/dev/null' 2>/dev/null; then
    echo "  docker is ready"
    break
  fi
  sleep 10
done

say "Done"
cat <<EOF
  public IP    $PUBLIC_IP
  ssh          ssh $ADMIN_OS_USER@$PUBLIC_IP
  details      written to deploy/.vm

Next:
  ./deploy.sh
EOF
