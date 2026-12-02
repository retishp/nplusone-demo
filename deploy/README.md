# Deploying Reli Store to an Azure VM

Three scripts: create the VM, push the app, tear it down.

```bash
cd deploy
./provision-azure.sh     # creates the VM            (~4 min)
./deploy.sh              # pushes, builds, starts    (~5 min first time)
./tear-down.sh           # deletes everything
```

**Currently live:** <https://reli-store-demo.eastus.cloudapp.azure.com/>

Served over HTTPS with a Let's Encrypt certificate that Caddy obtains and renews
on its own. `/settings` is password-protected; the store report is public.

---

## What runs on the VM

```
        internet
           │  :443 (HTTPS)   :80 (redirect + ACME challenge)
           ▼
   ┌──────────────┐
   │    caddy     │  TLS termination, basic auth on /settings
   └──────┬───────┘
          │ :5001  (internal only)
   ┌──────▼───────┐
   │     app      │  gunicorn + opentelemetry-instrument ──▶ New Relic
   └──────┬───────┘
          │ :5432  (internal only)
   ┌──────▼───────┐
   │   postgres   │  password auth, private named volume
   └──────────────┘
```

Three containers on one Docker network. Only 80 and 443 are published — Postgres
and the app are unreachable from the internet.

| file | role |
|------|------|
| [provision-azure.sh](provision-azure.sh) | resource group, VM, NSG rules, public IP |
| [cloud-init.yaml](cloud-init.yaml) | installs Docker at first boot |
| [deploy.sh](deploy.sh) | sync, generate secrets, build, start, health-check |
| [tear-down.sh](tear-down.sh) | deletes the whole resource group |
| [docker-compose.yml](docker-compose.yml) | the three services |
| [Dockerfile](Dockerfile) | app image (Python 3.12 + gunicorn + OTel) |
| [Caddyfile](Caddyfile) | reverse proxy, TLS, auth, SSE passthrough |
| [entrypoint.sh](entrypoint.sh) | waits for Postgres, seeds once, starts gunicorn |

State the scripts write, all gitignored:

| file | contents |
|------|----------|
| `deploy/.vm` | `RG`, `VM_NAME`, `VM_USER`, `VM_IP`, `VM_FQDN` |
| `deploy/.env.secrets` | generated Postgres and admin passwords |
| `deploy/.env` (on the VM) | the above plus the New Relic key, mode 600 |

---

## Prerequisites

1. **Azure CLI, logged in.** Tokens expire after 90 days of inactivity:

   ```bash
   az login --scope https://management.core.windows.net//.default
   ```

2. **An SSH key** at `~/.ssh/id_ed25519` (override with `SSH_KEY=...`).
   If it has a passphrase, `deploy.sh` prompts for it **once** and loads it into
   an agent for the rest of the run. `REMEMBER_PASSPHRASE=1 ./deploy.sh` stores
   it in the macOS keychain so future deploys don't ask.

3. **The project's `.env`** with a working New Relic license key. `deploy.sh`
   reads it from there and writes it to the VM over SSH — never committed, never
   passed on a command line.

---

## Step 1 — provision

```bash
./provision-azure.sh
```

Creates, in resource group `reli-store-demo`:

| resource | value |
|----------|-------|
| VM | `reli-store`, Ubuntu 22.04, `Standard_B2s` (2 vCPU, 4 GB) |
| Region | `eastus` |
| Disk | 32 GB |
| Port 22 | your current public IP (see the WARP note below) |
| Port 80 | internet — ACME challenge and the HTTPS redirect |
| Port 443 | internet |

It prints a summary and asks for confirmation before creating anything billable
— roughly **$0.05/hour**, about $35/month if left running.

Override any default by exporting it first:

```bash
RG=my-group LOCATION=westus2 VM_SIZE=Standard_B1s ./provision-azure.sh
```

### Enabling HTTPS

The script does not set a DNS name, and Let's Encrypt cannot issue for a bare
IP, so a fresh VM starts on plain HTTP. To turn on HTTPS:

```bash
source deploy/.vm
PIP=$(az network public-ip list -g "$RG" --query "[0].name" -o tsv)
az network public-ip update -g "$RG" --name "$PIP" --dns-name reli-store-demo
az network public-ip show -g "$RG" --name "$PIP" --query dnsSettings.fqdn -o tsv
# → reli-store-demo.eastus.cloudapp.azure.com

NSG=$(az network nsg list -g "$RG" --query "[0].name" -o tsv)
az network nsg rule create -g "$RG" --nsg-name "$NSG" --name allow-https \
  --priority 320 --source-address-prefixes '*' --destination-port-ranges 443 \
  --protocol Tcp --access Allow
```

Then put that FQDN into `VM_FQDN=` in `deploy/.vm` and re-run `./deploy.sh`.
It derives the scheme from that one variable: with an FQDN it serves HTTPS and
redirects HTTP to it; without one it falls back to plain HTTP on the IP.

### Targeting a VM you already have

Skip this step:

```bash
export VM_USER=azureuser VM_IP=1.2.3.4
export VM_FQDN=your.host.name        # optional; omit for plain HTTP
./deploy.sh
```

It needs Docker and the compose plugin installed, and your key in
`~/.ssh/authorized_keys`.

---

## Step 2 — deploy

```bash
./deploy.sh
```

1. Unlocks your SSH key once if needed.
2. Reads the New Relic key from `../.env`.
3. Generates a Postgres password and an admin password on first run, saving them
   to `deploy/.env.secrets` so repeat deploys reuse them. (A changed Postgres
   password would lock the app out of its existing data volume.)
4. `rsync`s the project to `~/reli-store` on the VM, excluding `.venv`,
   `__pycache__` and every secret file.
5. Hashes the admin password with bcrypt using the Caddy image on the VM.
6. Writes `deploy/.env` on the VM over SSH, mode 600.
7. `docker compose up -d --build`.
8. Polls the public URL until it returns 200, then prints the credentials.

Re-run any time to push changes. The database survives — only the app image is
rebuilt.

---

## Step 3 — tear down

```bash
./tear-down.sh
```

Lists what will go and requires you to type the resource group name.
**Irreversible** — VM, disk, public IP and demo database all go. Do this when the
demo is over; a `Standard_B2s` left running costs about $35/month.

---

## Gotchas that have actually bitten

### A deploy resets the demo settings

Strategy, latency and row count live in a module-level dict in `server.py`, so
restarting the app container reverts them to its built-in defaults —
`n+1` / 2 ms / **100 rows**. Every `./deploy.sh` does that. Set them afterwards:

```bash
source deploy/.env.secrets
curl -s -u "admin:$ADMIN_PASSWORD" -X POST \
  https://reli-store-demo.eastus.cloudapp.azure.com/api/settings \
  -H 'Content-Type: application/json' \
  -d '{"strategy":"n+1","latency_ms":2,"top":25}'
```

Check this before any demo. A leftover high latency is the most likely way for
the site to look broken: at 20 ms the report page takes about 25 seconds.

### Cloudflare WARP rotates your egress IP

`provision-azure.sh` pins SSH to the single IP it sees at provision time. On a
Zero Trust / WARP network that address changes between connections — this machine
returned `104.28.26.30` and `104.28.26.28` in the same instant — so half your SSH
attempts get dropped by the NSG. The live VM is widened to a `/24`:

```bash
source deploy/.vm
NSG=$(az network nsg list -g "$RG" --query "[0].name" -o tsv)
az network nsg rule update -g "$RG" --nsg-name "$NSG" --name allow-ssh-from-me \
  --source-address-prefixes 104.28.26.0/24
```

### WARP also inspects TLS

From a machine running WARP, the site's certificate appears to be issued by
**Cloudflare Gateway CA**, not Let's Encrypt. That's TLS inspection, not a
misconfiguration. To see the real certificate, check from the VM itself:

```bash
source deploy/.vm
ssh "$VM_USER@$VM_IP" "echo | openssl s_client -connect $VM_FQDN:443 \
  -servername $VM_FQDN 2>/dev/null | openssl x509 -noout -issuer -dates"
```

### Chrome upgrades typed URLs to HTTPS

Before HTTPS was configured, Chrome's "Always use secure connections" silently
rewrote `http://<ip>` to `https://<ip>` and failed, which looks like the site is
down. Not an issue now that 443 serves properly, but worth knowing if you ever
fall back to the IP.

---

## Security posture

**Protected**

- HTTPS with a real Let's Encrypt certificate; HTTP returns a 308 redirect.
- Postgres has a generated password and **no published port** — it exists only on
  the Docker network. Stricter than the local Homebrew install, which uses
  password-less `trust`.
- SSH restricted to your egress range.
- The app container runs as a non-root user (uid 10001).
- `/settings`, `/api/settings` and `/api/run` require basic auth. Those are the
  endpoints that can change behaviour or force 1,195 queries on demand.

**Not protected**

- **`/api/report` is public and expensive by design.** It's the product page, so
  it has to be. At 2 ms latency each request runs 1,195 queries and takes ~5
  seconds. No rate limiting: a handful of concurrent visitors will saturate a
  B2s. That's inherent to demonstrating N+1 on a public URL.
- The admin password is shared, long-lived, and printed by `deploy.sh`. Fine for
  a sandbox demo; don't reuse it.

---

## How the VM differs from running locally

| | local | on the VM |
|---|---|---|
| Server | Flask dev server | gunicorn, `gthread`, **1 worker × 16 threads** |
| Bind | `127.0.0.1:5001` | `0.0.0.0:5001`, reached only via Caddy |
| Scheme | `http://localhost:5001` | HTTPS on the Azure FQDN |
| Postgres | Homebrew 14.20, `trust`, no password | container, generated password, no host port |
| Python | 3.14.7 | 3.12 (widest wheel support; nothing needs 3.13+) |
| Request timeout | none | 300 s |
| Seeding | you run `seed.py` | `entrypoint.sh` seeds once, only if the schema is absent |

### Why exactly one gunicorn worker

The admin settings live in a module-level dict. With more than one worker each
gets its own copy, so saving on `/settings` would change the report only for
whichever worker answered — intermittently. One worker keeps that correct; the 16
threads still give concurrency, which the SSE trace endpoint needs. Making this
multi-worker means moving settings into Postgres or Redis.

### Why the 300-second timeout

Gunicorn's default is 30 s and this app is deliberately slow. At the maximum
100 ms latency a report takes about two minutes, and the default would kill the
worker mid-request.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `Not logged in to Azure` | `az login --scope https://management.core.windows.net//.default` |
| `AuthorizationFailed` on create | Sandbox subscriptions restrict regions, sizes or public IPs. Try `LOCATION=westus2` or a smaller `VM_SIZE`. |
| `deploy.sh` can't SSH, times out | NSG source range no longer matches your egress. See the WARP note. |
| `Permission denied (publickey)` | Passphrase-protected key with an empty agent. `deploy.sh` now prompts, but you can pre-load: `ssh-add ~/.ssh/id_ed25519` |
| Provision OK, deploy can't connect | cloud-init may still be running. `ssh azureuser@<ip> 'cloud-init status --wait'` |
| `docker: permission denied` on the VM | Group membership needs a fresh login. `ssh` out and back in. |
| Site returns 502 | App container building or crashed: `docker compose logs app --tail 50` |
| Certificate errors | Check DNS resolves to the VM, and that 80 is open — ACME validates over port 80. |
| Trace page shows nothing then everything at once | Caddy buffering SSE. Confirm `flush_interval -1` is in the `Caddyfile`. |
| Report page seems to hang | Latency left high. Reset the settings (see above). |
| Settings changes don't stick | More than one gunicorn worker. Confirm `--workers 1` in `entrypoint.sh`. |
| No data in New Relic | `docker compose exec app env \| grep OTEL` to confirm the key arrived. |

Useful one-liners:

```bash
source deploy/.vm
ssh $VM_USER@$VM_IP "cd reli-store/deploy && docker compose ps"
ssh $VM_USER@$VM_IP "cd reli-store/deploy && docker compose logs -f app"
ssh $VM_USER@$VM_IP "cd reli-store/deploy && docker compose logs caddy | grep -i acme"
ssh $VM_USER@$VM_IP "cd reli-store/deploy && docker compose restart app"
```

---

## Fixes recorded here so they aren't reintroduced

Four bugs in this deployment path were found the hard way. All are fixed; the
reasoning lives in comments at each site.

| bug | symptom | fix |
|-----|---------|-----|
| `tr </dev/urandom \| head -c 32` | `deploy.sh` printed "Generating passwords" then exited silently (status 141) | `head` exits early, `tr` dies of SIGPIPE, `pipefail` + `set -e` kill the script. Now `openssl rand -hex`, plus an `EXIT` trap so it can never fail silently again. |
| Compose interpolating `$` | Basic auth rejected every password after a restart | A bcrypt hash is mostly `$` (`$2a$14$…`), and Compose read `$iUGNk…` as an unset variable. `deploy.sh` now doubles the dollars when writing `.env`. |
| SSH key passphrase | `Server accepts key` then `Permission denied` | Key was encrypted and the agent empty, so nothing could sign the challenge. `deploy.sh` now unlocks it once up front. |
| NSG pinned to a `/32` | SSH worked, then stopped | WARP rotates the egress IP. Widened to a `/24`. |
