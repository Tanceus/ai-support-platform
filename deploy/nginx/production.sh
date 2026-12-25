#!/bin/sh
# Runs when the web container starts: moves the site to HTTPS and redirects port 80 to it.
set -e
conf=/etc/nginx/conf.d/default.conf
sed -i 's|^  listen 8080;|  listen 8443 ssl;\n  http2 on;\n  ssl_certificate /etc/nginx/certs/fullchain.pem;\n  ssl_certificate_key /etc/nginx/certs/privkey.pem;\n  ssl_protocols TLSv1.2 TLSv1.3;\n  ssl_session_cache shared:tls:5m;\n  add_header Strict-Transport-Security "max-age=31536000" always;|' "$conf"
cat >> "$conf" <<'N'
server {
  listen 8080;
  server_tokens off;
  location / { return 308 https://$host$request_uri; }
}
N
