#!/bin/bash
# Stage the optional search service on an existing teacher site. See docs/deploy-teachers.md.
set -euo pipefail
cd "$(dirname "$0")/.."
app=/opt/kg-web/app
install -m 0644 scripts/search_service.py scripts/webapp.py scripts/model_settings.py scripts/graph_history.py scripts/reviews.py scripts/service_guard.py "$app/scripts/"
install -m 0644 builder/index.html "$app/builder/"
install -m 0644 deploy/kg-search.service /etc/systemd/system/kg-search.service
systemctl daemon-reload
