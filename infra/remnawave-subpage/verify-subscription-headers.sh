#!/bin/sh
set -eu

short_uuid="$(docker exec remnawave-db psql -U postgres -d postgres -Atc "select short_uuid from users where status = 'ACTIVE' order by created_at desc limit 1")"
test -n "$short_uuid"

curl --silent --show-error --dump-header - --output /dev/null \
  --user-agent "Happ/3 RES-Connect-Smoke-Test" \
  "https://sub.vpn.example.com/$short_uuid" \
  | grep -Ei '^(HTTP/|profile-title:|support-url:|profile-update-interval:|profile-web-page-url:|announce:|content-type:)'
