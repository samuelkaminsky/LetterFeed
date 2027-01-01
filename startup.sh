#!/bin/bash
set -e

# Ensure HOME is set for git configuration
export HOME=/root

# Clear docker space to prevent "No space left on device" errors.
# This script runs on every VM boot before `docker compose up`, when nothing is
# running, so we prune conservatively:
#   - no --volumes: otherwise the (then-unused) letterfeed_data volume would be
#     deleted, wiping the SQLite database.
#   - no -a: otherwise the tagged compose images (unused pre-`up`) would be
#     deleted and re-downloaded on every boot. `docker compose pull` below still
#     guarantees the latest images; here we only reclaim dangling layers/cache.
docker system prune -f || true
docker image prune -f || true
apt-get clean || true

# Ensure a 1 GB swapfile is active so short RAM spikes (e.g. apt/dpkg) on an
# e2-micro (1 GB RAM) don't cause page-cache thrashing or freeze the VM.
if ! swapon --show=NAME --noheadings | grep -qx '/swapfile'; then
  if [ ! -f /swapfile ] || [ "$(stat -c%s /swapfile 2>/dev/null || echo 0)" -lt 1073741824 ]; then
    rm -f /swapfile
    dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
    chmod 600 /swapfile
    mkswap /swapfile
  else
    chmod 600 /swapfile
  fi
  swapon /swapfile || { mkswap /swapfile && swapon /swapfile; }
fi
if ! grep -qE '^/swapfile[[:space:]]' /etc/fstab; then
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
cat > /etc/sysctl.d/99-letterfeed-swap.conf <<'EOF'
vm.swappiness=10
vm.vfs_cache_pressure=50
EOF
sysctl -p /etc/sysctl.d/99-letterfeed-swap.conf >/dev/null || true
swapon --show || true
free -h || true

# Ensure prerequisite packages are installed if missing (e.g., git for repo sync)
if ! dpkg -s ca-certificates curl gnupg git >/dev/null 2>&1; then
  apt-get update
  apt-get install -y ca-certificates curl gnupg git
fi

# Install Docker using the official repo if not already installed
if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg | gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg

  echo \
    "deb [arch="$(dpkg --print-architecture)" signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian \
    "$(. /etc/os-release && echo "$VERSION_CODENAME")" stable" | \
    tee /etc/apt/sources.list.d/docker.list > /dev/null

  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

# Keep cloudflared (the Cloudflare Tunnel that fronts the app) up to date from
# Cloudflare's apt repo. Old versions can carry security fixes we must pick up
# (e.g. >= 2026.10.2 drops the compromised eMudhra intermediates). The systemd
# unit from `cloudflared service install` isn't package-owned, so upgrading
# keeps the tunnel config; restart so the running service uses the new binary.
# Non-fatal: a repo hiccup shouldn't stop LetterFeed itself from starting.
if curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg \
  && echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
    > /etc/apt/sources.list.d/cloudflared.list \
  && apt-get update \
  && apt-get install -y cloudflared; then
  cloudflared --version
  if systemctl list-unit-files cloudflared.service >/dev/null 2>&1; then
    systemctl restart cloudflared || true
  fi
else
  echo "WARNING: failed to install/upgrade cloudflared" >&2
fi

# Apply Debian security updates and cloudflared releases daily between boots.
# If an update needs a reboot (e.g. kernel), reboot at 11:00 UTC (3:00 AM PST /
# 4:00 AM PDT); this script then runs again and refreshes everything else.
if apt-get install -y unattended-upgrades; then
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
  cat > /etc/apt/apt.conf.d/51letterfeed-unattended-upgrades <<'EOF'
Unattended-Upgrade::Origins-Pattern {
  "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
  "origin=cloudflared,codename=any";
};
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "11:00";
EOF
  # The cloudflared package doesn't restart the tunnel when it's upgraded, so
  # restart it whenever the binary changes.
  cat > /etc/systemd/system/cloudflared-restart.path <<'EOF'
[Path]
PathChanged=/usr/bin/cloudflared

[Install]
WantedBy=multi-user.target
EOF
  cat > /etc/systemd/system/cloudflared-restart.service <<'EOF'
[Service]
Type=oneshot
ExecStart=/bin/systemctl try-restart cloudflared.service
EOF
  # Keep daily apt / unattended-upgrades low priority so they cannot starve
  # LetterFeed or cloudflared on an e2-micro's shared CPU and disk I/O.
  for unit in apt-daily.service apt-daily-upgrade.service; do
    mkdir -p "/etc/systemd/system/${unit}.d"
    cat > "/etc/systemd/system/${unit}.d/throttle.conf" <<'EOF'
[Service]
Nice=19
IOSchedulingClass=idle
CPUQuota=30%
EOF
  done
  # Log an explicit marker before Ops Agent stops when a security update
  # flagged /var/run/reboot-required, so Cloud Monitoring can alert clearly
  # that the brief downtime is a scheduled security reboot.
  cat > /usr/local/bin/letterfeed-reboot-notify.sh <<'EOF'
#!/bin/bash
set -euo pipefail

if [ ! -f /var/run/reboot-required ]; then
  exit 0
fi

PKGS="unknown"
if [ -s /var/run/reboot-required.pkgs ]; then
  PKGS="$(sed '/^[[:space:]]*$/d' /var/run/reboot-required.pkgs | sort -u | paste -sd ',' - | sed 's/,/, /g')"
  [ -n "$PKGS" ] || PKGS="unknown"
fi

logger -t letterfeed-reboot -p daemon.notice "Scheduled security reboot starting; packages=${PKGS}"
# Allow Ops Agent (Fluent Bit) time to tail and flush to Cloud Logging before
# systemd proceeds to stop logging and networking.
sleep 5
EOF
  chmod 755 /usr/local/bin/letterfeed-reboot-notify.sh

  cat > /etc/systemd/system/letterfeed-reboot-notify.service <<'EOF'
[Unit]
Description=Log scheduled security reboots before Ops Agent stops
After=network-online.target syslog.socket rsyslog.service systemd-journald.service google-cloud-ops-agent-fluent-bit.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
ExecStop=/usr/local/bin/letterfeed-reboot-notify.sh
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable --now cloudflared-restart.path || true
  systemctl enable --now letterfeed-reboot-notify.service || true
else
  echo "WARNING: failed to configure unattended-upgrades" >&2
fi

# Bound journald storage so container logs shipped via the Docker journald
# logging driver cannot fill the VM disk on an e2-micro.
mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/99-letterfeed.conf <<'EOF'
[Journal]
SystemMaxUse=100M
RuntimeMaxUse=50M
MaxRetentionSec=14day
EOF
systemctl restart systemd-journald || true

# Prepare application directory
mkdir -p /opt/letterfeed
cd /opt/letterfeed

# Configure git to trust /opt/letterfeed to bypass dubious ownership warnings
git config --global --add safe.directory /opt/letterfeed || true
git config --system --add safe.directory /opt/letterfeed || true

# Clone or update LetterFeed repository
if [ ! -d ".git" ]; then
  git clone https://github.com/samuelkaminsky/LetterFeed.git .
else
  git fetch origin
  git reset --hard origin/master
fi

# Configure environment
# Fetch settings from Google Secret Manager and write directly to .env
# We assume the secret contains the necessary LETTERFEED_* variables.
OLD_KEY=""
if [ -f .env ]; then
  OLD_KEY=$(grep -E '^LETTERFEED_SECRET_KEY=' .env | tail -n1 | cut -d'=' -f2- || true)
fi

(
  umask 077
  gcloud secrets versions access latest --secret="letterfeed-env" > .env

  # Ensure .env ends with a newline before appending entries
  if [ -s .env ] && [ -n "$(tail -c1 .env)" ]; then
    echo "" >> .env
  fi

  # Restore or generate the secret key if not provided in the secret
  if ! grep -qE '^LETTERFEED_SECRET_KEY=.+' .env; then
    if [ -n "$OLD_KEY" ]; then
      echo "LETTERFEED_SECRET_KEY=$OLD_KEY" >> .env
    else
      SECRET=$(openssl rand -hex 32 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(32))')
      echo "LETTERFEED_SECRET_KEY=$SECRET" >> .env
    fi
  fi

  # Ensure frontend uses the correct backend URL in Docker Compose
  echo "LETTERFEED_BACKEND_URL=http://backend:8000" >> .env
)
chmod 600 .env

# Install optional daily SQLite-to-GCS backup script and systemd timer.
# It is a silent no-op when LETTERFEED_BACKUP_GCS_BUCKET is unset in .env.
cat > /usr/local/bin/letterfeed-backup.sh <<'EOF'
#!/bin/bash
set -euo pipefail

ENV_FILE="/opt/letterfeed/.env"
COMPOSE_FILE="/opt/letterfeed/docker-compose.yml"
KEEP_BACKUPS=7

if [ ! -f "$ENV_FILE" ]; then
  exit 0
fi

RAW_VALUE=""
while IFS= read -r line || [ -n "$line" ]; do
  line="${line%$'\r'}"
  trimmed="${line#"${line%%[![:space:]]*}"}"
  case "$trimmed" in
    LETTERFEED_BACKUP_GCS_BUCKET=*)
      RAW_VALUE="${trimmed#LETTERFEED_BACKUP_GCS_BUCKET=}"
      ;;
  esac
done < "$ENV_FILE"

# Trim whitespace around the raw value
RAW_VALUE="${RAW_VALUE#"${RAW_VALUE%%[![:space:]]*}"}"
RAW_VALUE="${RAW_VALUE%"${RAW_VALUE##*[![:space:]]}"}"

# Strip matching surrounding quotes, or strip unquoted trailing inline comment
if [[ "$RAW_VALUE" == \"*\" && ${#RAW_VALUE} -ge 2 ]]; then
  RAW_VALUE="${RAW_VALUE:1:${#RAW_VALUE}-2}"
elif [[ "$RAW_VALUE" == \'*\' && ${#RAW_VALUE} -ge 2 ]]; then
  RAW_VALUE="${RAW_VALUE:1:${#RAW_VALUE}-2}"
else
  RAW_VALUE="${RAW_VALUE%%#*}"
  RAW_VALUE="${RAW_VALUE%"${RAW_VALUE##*[![:space:]]}"}"
  if [[ "$RAW_VALUE" == \"*\" && ${#RAW_VALUE} -ge 2 ]]; then
    RAW_VALUE="${RAW_VALUE:1:${#RAW_VALUE}-2}"
  elif [[ "$RAW_VALUE" == \'*\' && ${#RAW_VALUE} -ge 2 ]]; then
    RAW_VALUE="${RAW_VALUE:1:${#RAW_VALUE}-2}"
  fi
fi

# Re-trim whitespace after quote removal
RAW_VALUE="${RAW_VALUE#"${RAW_VALUE%%[![:space:]]*}"}"
RAW_VALUE="${RAW_VALUE%"${RAW_VALUE##*[![:space:]]}"}"

if [ -z "$RAW_VALUE" ]; then
  exit 0
fi

# Normalize optional gs:// prefix and trailing slash
BUCKET="${RAW_VALUE#gs://}"
BUCKET="${BUCKET%/}"

if [ -z "$BUCKET" ] || [[ ! "$BUCKET" =~ ^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$ ]] || [[ "$BUCKET" == *..* ]]; then
  echo "ERROR: Invalid LETTERFEED_BACKUP_GCS_BUCKET value; expected a valid GCS bucket name (with optional gs:// prefix)" >&2
  exit 1
fi

CONTAINER_ID="$(docker compose -f "$COMPOSE_FILE" ps --status running -q backend 2>/dev/null || true)"
if [ -z "$CONTAINER_ID" ]; then
  echo "WARNING: LetterFeed backend container is not running; skipping backup" >&2
  exit 0
fi

HOST_TMP="$(umask 077 && mktemp /tmp/letterfeed-backup.XXXXXX.db.gz)"
chmod 600 "$HOST_TMP"
CONTAINER_TMP=""

cleanup() {
  rm -f "$HOST_TMP"
  if [ -n "$CONTAINER_TMP" ]; then
    docker exec "$CONTAINER_ID" rm -f "$CONTAINER_TMP" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM

CONTAINER_TMP="$(docker exec "$CONTAINER_ID" python3 -c 'import tempfile; f = tempfile.NamedTemporaryFile(prefix="letterfeed-backup-", suffix=".db", delete=False); f.close(); print(f.name)')"
if [ -z "$CONTAINER_TMP" ]; then
  echo "ERROR: Failed to create temporary backup file inside backend container" >&2
  exit 1
fi

docker exec "$CONTAINER_ID" python3 -c '
import shutil, sqlite3, sys
tmp_path = sys.argv[1]
src = sqlite3.connect("file:/data/letterfeed.db?mode=ro", uri=True)
try:
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
        check_rows = dst.execute("PRAGMA quick_check;").fetchall()
        if check_rows != [("ok",)]:
            print(f"ERROR: SQLite backup integrity check failed: {check_rows}", file=sys.stderr)
            sys.exit(1)
    finally:
        dst.close()
finally:
    src.close()
with open(tmp_path, "rb") as fh:
    shutil.copyfileobj(fh, sys.stdout.buffer)
' "$CONTAINER_TMP" | gzip -c > "$HOST_TMP"

docker exec "$CONTAINER_ID" rm -f "$CONTAINER_TMP" >/dev/null 2>&1 || true
CONTAINER_TMP=""

if [ ! -s "$HOST_TMP" ]; then
  echo "ERROR: Backup archive is empty" >&2
  exit 1
fi

BACKUP_URI="gs://${BUCKET}/backups/letterfeed-$(date -u +%Y%m%d).db.gz"
gcloud storage cp --quiet "$HOST_TMP" "$BACKUP_URI"

if LIST_OUTPUT="$(gcloud storage ls --quiet "gs://${BUCKET}/backups/letterfeed-*.db.gz")"; then
  mapfile -t BACKUPS < <(
    printf '%s\n' "$LIST_OUTPUT" \
      | grep -E '/letterfeed-[0-9]{8}\.db\.gz$' \
      | LC_ALL=C sort -u \
      || true
  )
  TOTAL="${#BACKUPS[@]}"
  if [ "$TOTAL" -gt "$KEEP_BACKUPS" ]; then
    DELETE_COUNT=$((TOTAL - KEEP_BACKUPS))
    printf '%s\n' "${BACKUPS[@]:0:$DELETE_COUNT}" | gcloud storage rm --quiet --read-paths-from-stdin
  fi
else
  echo "WARNING: Failed to list existing backups for retention pruning" >&2
fi
EOF
chmod 755 /usr/local/bin/letterfeed-backup.sh

cat > /etc/systemd/system/letterfeed-backup.service <<'EOF'
[Unit]
Description=Back up LetterFeed SQLite database to Google Cloud Storage
After=docker.service
Wants=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/letterfeed-backup.sh
Nice=19
IOSchedulingClass=idle
CPUQuota=25%
EOF

cat > /etc/systemd/system/letterfeed-backup.timer <<'EOF'
[Unit]
Description=Daily LetterFeed SQLite backup to Google Cloud Storage

[Timer]
OnCalendar=*-*-* 03:15:00 UTC
Persistent=true
RandomizedDelaySec=10m

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload || true
systemctl enable --now letterfeed-backup.timer || true

# Force pull the latest production docker images (to bypass local cached images)
docker compose pull

# Reconcile containers in place without tearing down already-running ones when
# images and config have not changed (avoids a second outage on VM reboots).
docker compose up -d --remove-orphans
