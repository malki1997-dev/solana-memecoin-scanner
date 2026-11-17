declare global {
  interface Window {
    __env?: {
      apiUrl?: string;
      wsUrl?: string;
      affiliateBaseUrl?: string;
      affiliateRefCode?: string;
    };
  }
}

const runtimeEnv = (typeof window !== 'undefined' && window.__env) ? window.__env : {};
const defaultHost = (typeof window !== 'undefined' && window.location.hostname) ? window.location.hostname : 'localhost';
const wsProtocol = (typeof window !== 'undefined' && window.location.protocol === 'https:') ? 'wss' : 'ws';
const httpProtocol = (typeof window !== 'undefined' && window.location.protocol === 'https:') ? 'https' : 'http';

export const environment = {
  production: false,
  apiUrl: runtimeEnv.apiUrl || `${httpProtocol}://${defaultHost}:8000`,
  wsUrl: runtimeEnv.wsUrl || `${wsProtocol}://${defaultHost}:8000/ws/live`,
  affiliateBaseUrl: runtimeEnv.affiliateBaseUrl || 'https://raydium.io/swap/?inputMint=sol&outputMint=',
  affiliateRefCode: runtimeEnv.affiliateRefCode || 'MEMESCAN247',
  chatCommandExample: '!check <SOLANA_MINT_ADDRESS>'
};
