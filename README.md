# LetterFeed

LetterFeed is a self-hosted application that transforms your email newsletters into RSS feeds.

It periodically scans your email inbox via IMAP for new emails from the senders you've configured. When it finds a new email, it processes it, and adds it as a new entry to the corresponding newsletter's RSS feed.

<div align="center">
  <img src="./screenshot.png">
</div>

## Getting Started

### Prerequisites

1. An existing mailbox with IMAP over SSL (port 993), or a custom port with optional STARTTLS.
2. Docker and Docker Compose installed on your system.

### Installation

1.  **Clone the repository:**

    ```bash
    git clone https://github.com/samuelkaminsky/LetterFeed.git
    cd letterfeed
    ```

2.  **Configure environment variables:**

    Settings related to IMAP, email processing, and username/password can be set via env variables or the UI. All other settings have to be set via env vars. Settings set in the `.env` file are locked in the UI.

    ```bash
    cp .env.example .env
    ```

    Edit the `.env` file with your specific settings. All settings are explained in the `.env.example`.

3.  **Run the Docker containers:**

    ```bash
    docker compose up -d
    ```

### Logging & Optional Backups

-   **Container log shipping (`journald`):** `docker-compose.yml` routes logs for `backend`, `frontend`, and `watchtower` to `journald`, tagged with each container's name (`journalctl -t <container-name>`). Deployments provisioned by `startup.sh` cap journald storage via `/etc/systemd/journald.conf.d/99-letterfeed.conf` (`SystemMaxUse=100M`, `RuntimeMaxUse=50M`, `MaxRetentionSec=14day`).
-   **Automated daily GCS backups (optional):** On deployments provisioned by `startup.sh`, `letterfeed-backup.timer` runs daily at `03:15 UTC` (low CPU/IO priority). When `LETTERFEED_BACKUP_GCS_BUCKET` is set in `.env`, it creates a consistent online SQLite backup, compresses it with `gzip`, uploads it to `gs://<bucket>/backups/letterfeed-YYYYMMDD.db.gz`, and keeps the 7 newest backups. When unset, the job exits as a no-op.
