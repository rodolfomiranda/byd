#!/bin/sh
# Install or update byd-watch on the server. Run from a checkout of this repo,
# as a user with sudo. The config with the account is created empty the first
# time and never overwritten.
set -eu
here=$(cd "$(dirname "$0")" && pwd)

sudo install -d /opt/byd-watch /etc/byd-watch
[ -x /opt/byd-watch/venv/bin/python ] || sudo python3 -m venv /opt/byd-watch/venv
sudo /opt/byd-watch/venv/bin/pip install -q -r "$here/requirements.txt"
sudo install -m 644 "$here/byd-watch.py" /opt/byd-watch/byd-watch.py
sudo install -m 644 "$here/byd-watch.service" "$here/byd-archive.service" \
    "$here/byd-archive.timer" /etc/systemd/system/
if [ ! -e /etc/byd-watch/config.json ]; then
    sudo install -m 640 -g alarm-server "$here/config.example.json" /etc/byd-watch/config.json
    echo "Fill /etc/byd-watch/config.json, then: sudo systemctl enable --now byd-watch"
    exit 0
fi
sudo systemctl daemon-reload
sudo systemctl enable byd-watch
sudo systemctl restart byd-watch
# The nightly archive commits from the checkout in ~/byd (see README).
if [ -d "$HOME/byd/.git" ]; then
    sudo systemctl enable --now byd-archive.timer
fi
