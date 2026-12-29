#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p ../monitor-data ../media/{incoming,A,B}
chmod 700 ../monitor-data
sudo install -d -o ubuntu -g www-data -m 2750 /var/run-mdcx
sudo docker image inspect zhangxu5613/mdcx:monitor-chromium >/dev/null 2>&1 || sudo docker build -t zhangxu5613/mdcx:monitor-chromium - < Dockerfile
sudo docker compose -p mdcxwatch up -d --pull never --force-recreate --wait --wait-timeout 80
sudo -u www-data curl -fsS --unix-socket /var/run-mdcx/monitor.sock http://localhost/health
dest=/etc/nginx/snippets/mdcx.conf
backup=$dest.bak.$(date +%s)
sudo cp "$dest" "$backup"
sudo install -m 644 mdcx.conf "$dest"
if ! sudo nginx -t || ! sudo systemctl reload nginx; then
  sudo cp "$backup" "$dest"
  exit 1
fi
echo "backup: $backup"
