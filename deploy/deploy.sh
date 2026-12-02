#!/usr/bin/env bash
# Push the app to the VM and bring it up.
#
#   ./deploy.sh
#
# Re-runnable: it syncs changed files and restarts the containers. Database
# contents survive, because the Postgres volume is not touched.
#
# Reads connection details from deploy/.vm (written by provision-azure.sh), or
# from VM_USER / VM_IP in the environment if you are targeting your own VM.

set -euo pipefail
cd "$(dirname "$0")"

OWN_AGENT=""

# Without the failure notice, any `set -e` exit prints nothing and the script just
# stops — which is how a SIGPIPE in a password pipeline once hid itself. The agent
# cleanup makes sure a temporary ssh-agent this script started does not outlive it
# (and with it, the unlocked key).
on_exit() {
  local status=$?
  if [[ -n "$OWN_AGENT" ]]; then
    ssh-agent -k >/dev/null 2>&1 || true
  fi
  if [[ $status -ne 0 ]]; then
    printf "\n\033[1mdeploy.sh failed\033[0m (exit %s)\n" "$status" >&2
  fi
  exit $status
}
trap on_exit EXIT

PROJECT_DIR="$(cd .. && pwd)"
REMOTE_DIR="${REMOTE_DIR:-/home/\$USER/reli-store}"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n%s\n' "$*" >&2; exit 1; }

# --- where are we deploying to? ---------------------------------------------

if [[ -f .vm ]]; then
  # shellcheck disable=SC1091
  source .vm
fi

VM_USER="${VM_USER:-}"
VM_IP="${VM_IP:-}"

[[ -n "$VM_USER" && -n "$VM_IP" ]] || die "No target. Either run ./provision-azure.sh first,
or export VM_USER and VM_IP for an existing VM:
  export VM_USER=azureuser VM_IP=1.2.3.4"

# Caddy needs a DNS name to get a certificate; Let's Encrypt will not issue for a
# bare IP. With a hostname we serve https and redirect http to it. Without one we
# fall back to plain http on the IP.
VM_FQDN="${VM_FQDN:-}"
if [[ -n "$VM_FQDN" ]]; then
  SITE_HOST="$VM_FQDN"
  SITE_URL="https://$VM_FQDN"
  SCHEME_NOTE="HTTPS, certificate from Let's Encrypt"
else
  SITE_HOST="http://$VM_IP"   # the http:// prefix is what tells Caddy not to use TLS
  SITE_URL="http://$VM_IP"
  SCHEME_NOTE="plain HTTP — no DNS name set, so no certificate is possible"
fi

TARGET="$VM_USER@$VM_IP"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/id_ed25519}"
SSH_OPTS=(-o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -i "$SSH_KEY")

# This script opens six separate SSH connections. A passphrase-protected key with
# an empty agent would prompt for every one of them, so unlock it once here and
# let the agent answer the rest.
#
# Set REMEMBER_PASSPHRASE=1 to store it in the macOS keychain so future deploys
# do not ask at all. Off by default: persisting it is your call, not the script's.
ensure_ssh_auth() {
  if ssh "${SSH_OPTS[@]}" -o BatchMode=yes "$TARGET" true 2>/dev/null; then
    echo "ssh: key already unlocked"
    return
  fi

  [[ -f "$SSH_KEY" ]] || die "No SSH key at $SSH_KEY. Set SSH_KEY=/path/to/key and re-run."

  # ssh-add -l exits 0 with keys loaded, 1 for an empty agent, 2 for no agent.
  ssh-add -l >/dev/null 2>&1 || [[ $? -eq 1 ]] || {
    say "No ssh-agent running — starting one for this deploy"
    eval "$(ssh-agent -s)" >/dev/null
    OWN_AGENT=1
  }

  [[ -t 0 ]] || die "$SSH_KEY needs a passphrase, but this is not an interactive
terminal so it cannot be typed. Either run ./deploy.sh from a terminal, or load
the key first:  ssh-add \"$SSH_KEY\""

  say "Unlocking $(basename "$SSH_KEY")"
  echo "Your SSH key is passphrase-protected. Type it once — the rest of the"
  echo "deploy then runs without prompting."
  echo

  local add_args=()
  if [[ -n "${REMEMBER_PASSPHRASE:-}" && "$(uname)" == "Darwin" ]]; then
    add_args+=(--apple-use-keychain)
  fi

  ssh-add "${add_args[@]}" "$SSH_KEY" || die "Could not unlock $SSH_KEY."

  ssh "${SSH_OPTS[@]}" -o BatchMode=yes "$TARGET" true 2>/dev/null \
    || die "Key unlocked, but $TARGET still refuses it.

The VM expects the key that provisioned it. Compare the fingerprints:
  local: ssh-keygen -lf \"$SSH_KEY.pub\"
  vm:    az vm run-command invoke -g $RG -n $VM_NAME --command-id RunShellScript \\
           --scripts 'ssh-keygen -lf /home/$VM_USER/.ssh/authorized_keys' \\
           --query 'value[0].message' -o tsv"

  echo "ssh: authenticated"
}

ensure_ssh_auth

# --- secrets ----------------------------------------------------------------
#
# The New Relic key comes from the local .env, which is gitignored. The Postgres
# password and admin password are generated once and kept in deploy/.env.secrets
# so repeat deploys do not change them (a changed DB password would lock the app
# out of its existing volume).

[[ -f "$PROJECT_DIR/.env" ]] || die "No $PROJECT_DIR/.env — it holds the New Relic key.
Copy .env.example to .env and add your license key first."

NR_HEADERS=$(grep -E '^\s*(export\s+)?OTEL_EXPORTER_OTLP_HEADERS=' "$PROJECT_DIR/.env" \
  | tail -1 | sed 's/^[[:space:]]*export[[:space:]]*//' | cut -d= -f2-)
[[ -n "$NR_HEADERS" && "$NR_HEADERS" != *YOUR_NEW_RELIC_LICENSE_KEY* ]] \
  || die "OTEL_EXPORTER_OTLP_HEADERS is missing or still a placeholder in $PROJECT_DIR/.env"

NR_ENDPOINT=$(grep -E '^\s*(export\s+)?OTEL_EXPORTER_OTLP_ENDPOINT=' "$PROJECT_DIR/.env" \
  | tail -1 | cut -d= -f2- || true)
NR_ENDPOINT="${NR_ENDPOINT:-https://otlp.nr-data.net}"

if [[ -f .env.secrets ]]; then
  # shellcheck disable=SC1091
  source .env.secrets
  echo "reusing generated passwords from deploy/.env.secrets"
else
  say "Generating passwords (kept in deploy/.env.secrets)"
  # openssl rather than `tr </dev/urandom | head -c N`: head exits as soon as it
  # has its bytes, tr then dies of SIGPIPE (141), and under `set -o pipefail`
  # plus `set -e` that silently kills this script. No pipeline, no problem.
  POSTGRES_PASSWORD=$(openssl rand -hex 16)   # 32 chars
  ADMIN_PASSWORD=$(openssl rand -hex 10)      # 20 chars
  umask 077
  cat > .env.secrets <<EOF
# Generated by deploy.sh. Not committed. Delete to rotate on the next deploy —
# but note that changing POSTGRES_PASSWORD requires wiping the pgdata volume.
POSTGRES_PASSWORD=$POSTGRES_PASSWORD
ADMIN_PASSWORD=$ADMIN_PASSWORD
EOF
fi

ADMIN_USER="${ADMIN_USER:-admin}"

# --- copy the package -------------------------------------------------------

say "Syncing to $TARGET"
REMOTE_PATH=$(ssh "${SSH_OPTS[@]}" "$TARGET" "echo \$HOME/reli-store")

ssh "${SSH_OPTS[@]}" "$TARGET" "mkdir -p '$REMOTE_PATH'"

rsync -az --delete \
  --exclude '.venv' \
  --exclude '__pycache__' \
  --exclude '.git' \
  --exclude '.env' \
  --exclude 'deploy/.env' \
  --exclude 'deploy/.env.secrets' \
  --exclude 'deploy/.vm' \
  -e "ssh ${SSH_OPTS[*]}" \
  "$PROJECT_DIR/" "$TARGET:$REMOTE_PATH/"

# --- hash the admin password on the VM --------------------------------------
#
# Caddy wants a bcrypt hash. Generating it with the same caddy image avoids
# needing caddy or htpasswd locally.

say "Hashing the admin password"
ADMIN_PASSWORD_HASH=$(ssh "${SSH_OPTS[@]}" "$TARGET" \
  "docker run --rm caddy:2-alpine caddy hash-password --plaintext '$ADMIN_PASSWORD'" \
  | tr -d '\r')
[[ -n "$ADMIN_PASSWORD_HASH" ]] || die "Failed to hash the admin password."

# --- write the remote env ---------------------------------------------------
#
# Written over SSH with restrictive permissions, never committed or rsynced.

say "Writing $REMOTE_PATH/deploy/.env on the VM"

# Compose expands $VAR inside a .env file, and a bcrypt hash is mostly dollar
# signs ($2a$14$...). Left alone, compose reads "$14" and "$iUGNk..." as unset
# variables and writes a mangled hash, so basic auth then rejects every password.
# A literal dollar is escaped by doubling it.
ADMIN_PASSWORD_HASH_ESCAPED=${ADMIN_PASSWORD_HASH//\$/\$\$}

ssh "${SSH_OPTS[@]}" "$TARGET" "umask 077 && cat > '$REMOTE_PATH/deploy/.env'" <<EOF
SITE_HOST=$SITE_HOST
POSTGRES_PASSWORD=$POSTGRES_PASSWORD
ADMIN_USER=$ADMIN_USER
ADMIN_PASSWORD_HASH=$ADMIN_PASSWORD_HASH_ESCAPED
OTEL_SERVICE_NAME=ReliStoreService
OTEL_EXPORTER_OTLP_ENDPOINT=$NR_ENDPOINT
OTEL_EXPORTER_OTLP_HEADERS=$NR_HEADERS
INSTANCE_ID=azure-$VM_IP
DEPLOY_ENV=demo
EOF

# --- build and start --------------------------------------------------------

say "Building and starting containers (first build takes a few minutes)"
ssh "${SSH_OPTS[@]}" "$TARGET" \
  "cd '$REMOTE_PATH/deploy' && docker compose up -d --build"

say "Waiting for the site to answer"
ok=false
for _ in $(seq 1 30); do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$SITE_URL/" || true)
  if [[ "$code" == "200" ]]; then ok=true; break; fi
  sleep 5
done

if [[ "$ok" != true ]]; then
  printf '\nSite did not return 200 yet (last code: %s). Check the logs:\n' "${code:-none}"
  printf '  ssh %s "cd %s/deploy && docker compose logs --tail 50"\n' "$TARGET" "$REMOTE_PATH"
  exit 1
fi

say "Live"
cat <<EOF
  store report   $SITE_URL/
  settings       $SITE_URL/settings
                 user: $ADMIN_USER
                 password: $ADMIN_PASSWORD
                 (also in deploy/.env.secrets)

  logs           ssh $TARGET "cd $REMOTE_PATH/deploy && docker compose logs -f"
  restart        ssh $TARGET "cd $REMOTE_PATH/deploy && docker compose restart app"
  stop           ssh $TARGET "cd $REMOTE_PATH/deploy && docker compose down"

  Transport: $SCHEME_NOTE
EOF
