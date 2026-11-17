#!/bin/sh
set -e

cat <<EOF > /usr/share/nginx/html/assets/env.js
(function (window) {
  window.__env = window.__env || {};
  window.__env.apiUrl = "${PUBLIC_BACKEND_URL:-}";
  window.__env.wsUrl = "${PUBLIC_WS_URL:-}";
  window.__env.affiliateBaseUrl = "${AFFILIATE_BASE_URL:-https://raydium.io/swap/?inputMint=sol&outputMint=}";
  window.__env.affiliateRefCode = "${AFFILIATE_REF_CODE:-MEMESCAN247}";
})(this);
EOF

exec "$@"
