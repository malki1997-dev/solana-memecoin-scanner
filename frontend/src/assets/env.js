(function (window) {
  window.__env = window.__env || {};
  // Runtime overrides (injected via Docker entrypoint or left empty for local defaults)
  window.__env.apiUrl = window.__env.apiUrl || '';
  window.__env.wsUrl = window.__env.wsUrl || '';
  window.__env.affiliateBaseUrl = window.__env.affiliateBaseUrl || 'https://raydium.io/swap/?inputMint=sol&outputMint=';
  window.__env.affiliateRefCode = window.__env.affiliateRefCode || 'MEMESCAN247';
})(this);
