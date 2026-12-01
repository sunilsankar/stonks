# Deploying Stonks (Bot + Dashboard) on arm64

This guide deploys the trading bot and the monitoring dashboard on an arm64
device (e.g. Raspberry Pi running 64-bit Raspberry Pi OS or Ubuntu Server)
using systemd services with `git clone`.

## 1. Prep the Device

```bash
# Update packages and install git
sudo apt update && sudo apt install -y git

# Install uv (official standalone binary with arm64 support)
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env
```

## 2. Clone Repository and Install Dependencies

```bash
git clone <your-repo-url> stonks
cd stonks

# Install Python dependencies using uv (creates .venv)
uv sync
```

## 3. Configure Credentials

Create `.env` inside the `stonks` folder:

```bash
cat > .env <<'EOF'
ETORO_API_KEY=your_etoro_public_api_key_here
ETORO_USER_KEY=your_etoro_demo_user_key_here
ETORO_DEMO=true
DISPLAY_CURRENCY=EUR
EOF
```

*(Note: `.env` is gitignored and will never be committed to your repository.)*

## 4. Set Up systemd Services

Create the bot service file:

```bash
sudo tee /etc/systemd/system/stonks-bot.service > /dev/null <<'EOF'
[Unit]
Description=Stonks Trading Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/stonks
Environment="PATH=/home/pi/.local/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=/home/pi/.local/bin/uv run python main.py
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF
```

*(Replace `User=pi` and `/home/pi/stonks` if using a different username or directory).*

Create the dashboard service file:

```bash
sudo tee /etc/systemd/system/stonks-dash.service > /dev/null <<'EOF'
[Unit]
Description=Stonks Monitoring Dashboard
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/stonks
Environment="PATH=/home/pi/.local/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=/home/pi/.local/bin/uv run python dashboard.py
Restart=on-failure
RestartSec=15

[Install]
WantedBy=multi-user.target
EOF
```

Reload systemd and enable both services to start on boot:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now stonks-bot stonks-dash
```

## 5. Verify Operation

Check service status:

```bash
sudo systemctl status stonks-bot
sudo systemctl status stonks-dash
```

Check logs:

```bash
# Stream live bot output
journalctl -u stonks-bot -f

# Or tail the rotated plain-text log
tail -f ~/stonks/bot.log
```

Access the dashboard:

```bash
# Check your Pi's LAN IP
ip -4 addr show

# Verify the dashboard is responding locally
curl http://localhost:8000/api/state
```

Then open your browser from any device on your local network:
`http://<pi-ip>:8000`

## Architecture & Storage Notes

- **Independent Services**: The dashboard does not depend on the bot process being active. It communicates directly with the eToro Public API and reads `bot.log` for recent activity.
- **SQLite Database**: `stonks.db` captures snapshots of equity, cash, and positions every 60s in SQLite WAL mode.
- **Log Management**: The bot uses `RotatingFileHandler` (1MB limit × 2 backups) so storage on your SD card or SSD remains bounded.
- **Port Customization**: To use a port other than 8000, set `PORT=XXXX` in `.env`.
