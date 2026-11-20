import { Component, OnInit, OnDestroy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { DomSanitizer, SafeResourceUrl } from '@angular/platform-browser';
import * as QRCode from 'qrcode';
import { environment } from '../environments/environment';

// ============================================================================
// STREAM TIMING & MONETIZATION CONFIGURATION CONSTANTS
// ============================================================================
// Adjust DONATION_POPUP_INTERVAL_MS and DONATION_POPUP_DURATION_MS here as needed
export const DONATION_POPUP_INTERVAL_MS = 15 * 60 * 1000; // Every 15 minutes (900,000 ms)
export const DONATION_POPUP_DURATION_MS = 60 * 1000;      // Stays visible for 1 minute (60,000 ms)
export const SPOTLIGHT_ROTATION_INTERVAL_MS = 150_000;    // Auto-rotate spotlight every 2.5 minutes (150s)
export const HIGH_AI_SCORE_OVERRIDE_THRESHOLD = 85;       // Immediately override spotlight for new gems >= 85
export const AFFILIATE_QR_ROTATION_SEC = 30;              // Alternate affiliate QR code every 30 seconds
export const AI_TOAST_INTERVAL_MS = 2 * 60 * 1000;        // AI Engagement Toast every 2 minutes (120,000 ms)
export const AI_TOAST_DURATION_MS = 10 * 1000;            // AI Engagement Toast visible for 10 seconds
export const AI_IDLE_PROMPT_ROTATION_SEC = 30;            // Rotate AI idle example prompts every 30 seconds

export interface AiChatReply {
  author: string;
  question: string;
  answer: string;
  timestamp: string;
}

export interface MemecoinToken {
  mint: string;
  symbol: string;
  name: string;
  pair_address: string;
  dex_id: string;
  price_usd: number;
  liquidity_usd: number;
  volume_5m: number;
  volume_1h: number;
  change_5m: number;
  change_1h: number;
  fdv_usd: number;
  buys_5m: number;
  sells_5m: number;
  icon: string;
  dex_url: string;
  risk_level: 'SAFE' | 'WARNING' | 'DANGER';
  risk_score: number;
  risk_reasons: string[];
  lp_locked_pct: number;
  scanned_at: string;
  is_manual_check?: boolean;
  requested_by?: string | null;
  ai_score?: number;
  ai_verdict?: string;
  tts_text?: string;
  audio_url?: string | null;
}

export interface TickerItem {
  id: string;
  type: 'WHALE_ALERT' | 'BREAKING_NEWS';
  category: string;
  title: string;
  timestamp: string;
}

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './app.component.html',
  styleUrls: ['./app.component.css']
})
export class AppComponent implements OnInit, OnDestroy {
  // Configurable Stream Constants exposed to template
  readonly DONATION_POPUP_INTERVAL_MS = DONATION_POPUP_INTERVAL_MS;
  readonly DONATION_POPUP_DURATION_MS = DONATION_POPUP_DURATION_MS;
  readonly SPOTLIGHT_ROTATION_INTERVAL_MS = SPOTLIGHT_ROTATION_INTERVAL_MS;
  readonly HIGH_AI_SCORE_OVERRIDE_THRESHOLD = HIGH_AI_SCORE_OVERRIDE_THRESHOLD;
  readonly AFFILIATE_QR_ROTATION_SEC = AFFILIATE_QR_ROTATION_SEC;

  readonly donationWalletAddress = '9aLuZQHaYEvY2DENe4pH5D6tYf926p8aY1Koc1PXKDo3';
  readonly photonAffiliateUrl = 'https://photon-sol.tinyastro.io/@iklam97';
  readonly trojanAffiliateUrl = 'https://t.me/solana_trojanbot?start=r-iklam_amine';
  readonly donationGoalLabel = 'Server & AI Node Goal: 0.5 / 2.0 SOL';
  readonly donationGoalProgressPct = 25; // 0.5 / 2.0 SOL = 25%
  readonly affiliateCtaText = 'Trade These Gems Fast — Scan or Check Description & Pinned Chat';

  // Automated 30-second rotating Affiliate QR Code state (Photon <-> Trojan)
  activeAffiliatePlatform: 'PHOTON' | 'TROJAN' = 'PHOTON';
  affiliateCountdownSec = AFFILIATE_QR_ROTATION_SEC;
  activeAffiliateQrDataUrl = '';
  private photonQrDataUrl = '';
  private trojanQrDataUrl = '';

  tokens: MemecoinToken[] = [];
  focusToken: MemecoinToken | null = null;
  tickerItems: TickerItem[] = [];

  // Sanitized DexScreener Embed URL for the Spotlight Candlestick Chart
  spotlightChartUrl: SafeResourceUrl | null = null;
  private currentChartMint = '';

  // Auto-rotation state
  rotationCountdownSec = Math.floor(SPOTLIGHT_ROTATION_INTERVAL_MS / 1000);
  private rotationIndex = 0;
  private knownMints = new Set<string>();

  // Automated Donation Overlay Popup state
  showDonationPopup = false;
  donationQrDataUrl = '';

  // On-Screen AI Engagement UI state (2-min Toast + 30s Rotating Idle Prompts + Live !ask Reply)
  showAiToast = false;
  aiToastClosing = false;
  activeAiChatReply: AiChatReply | null = null;
  readonly aiIdlePrompts: string[] = [
    'Try typing: !check <Token Address> for instant RugCheck',
    'Try typing: !ask What is a honeypot?',
    'Try typing: !ask How does liquidity lock work?'
  ];
  aiIdlePromptIndex = 0;
  private aiIdlePromptTickSec = AI_IDLE_PROMPT_ROTATION_SEC;

  stats = {
    total_scanned: 0,
    safe_count: 0,
    warning_count: 0,
    danger_count: 0,
    whale_alerts_count: 0
  };

  wsConnected = false;
  audioEnabled = false;
  bgMusicEnabled = true;
  isChecking = false;
  manualMintInput = '';
  qrCodeDataUrl = '';
  currentAffiliateUrl = '';
  lastAudioBanner = '';
  currentTimeStr = '';

  readonly chatCommandExample = environment.chatCommandExample;
  readonly affiliateRefCode = environment.affiliateRefCode;

  // Royalty-free 24/7 Lo-Fi / Chillhop stream & Audio Ducking levels
  readonly bgMusicStreamUrl = 'https://streams.ilovemusic.de/iloveradio17.mp3';
  readonly BG_MUSIC_NORMAL_VOL = 0.20;
  readonly BG_MUSIC_DUCKED_VOL = 0.03;

  private ws: WebSocket | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private clockTimer: ReturnType<typeof setInterval> | null = null;
  private spotlightRotationTimer: ReturnType<typeof setInterval> | null = null;
  private donationIntervalTimer: ReturnType<typeof setInterval> | null = null;
  private donationDismissTimer: ReturnType<typeof setTimeout> | null = null;
  private donationVoiceDeferTimer: ReturnType<typeof setTimeout> | null = null;
  private aiToastIntervalTimer: ReturnType<typeof setInterval> | null = null;
  private aiToastDismissTimer: ReturnType<typeof setTimeout> | null = null;
  private aiToastCloseAnimTimer: ReturnType<typeof setTimeout> | null = null;
  private aiChatReplyExpireTimer: ReturnType<typeof setTimeout> | null = null;
  private ttsDelayTimer: ReturnType<typeof setTimeout> | null = null;
  private duckFadeTimer: ReturnType<typeof setInterval> | null = null;
  private duckWatchdogTimer: ReturnType<typeof setInterval> | null = null;
  private bgSynthLoopTimer: ReturnType<typeof setInterval> | null = null;

  private audioCtx: AudioContext | null = null;
  private currentAudio: HTMLAudioElement | null = null;
  private activeUtterance: SpeechSynthesisUtterance | null = null;
  private activeVoiceSessionId = 0;
  private bgMusicAudio: HTMLAudioElement | null = null;
  private bgSynthMasterGain: GainNode | null = null;
  private bgFallbackActive = false;
  private currentBgVolume = 0.20;
  private isSpeakingTts = false;
  private chordStep = 0;

  constructor(private readonly sanitizer: DomSanitizer) {}

  ngOnInit(): void {
    this.updateClock();
    this.initRotatingAffiliateQrCodes();
    this.generateDonationQrCode();
    this.startSpotlightRotationTimer();
    this.startDonationPopupTimer();
    this.startAiEngagementToastTimer();

    // Master 1-second tick for UTC clock, 2.5m spotlight countdown, 30s affiliate QR rotation, and 30s AI idle prompts
    // Initialized once in ngOnInit and never reset by WebSocket updates
    this.clockTimer = setInterval(() => {
      this.updateClock();
      if (this.rotationCountdownSec > 0) {
        this.rotationCountdownSec--;
      }
      if (this.affiliateCountdownSec > 1) {
        this.affiliateCountdownSec--;
      } else {
        this.switchAffiliatePlatform();
      }
      if (this.aiIdlePromptTickSec > 1) {
        this.aiIdlePromptTickSec--;
      } else {
        this.aiIdlePromptIndex = (this.aiIdlePromptIndex + 1) % this.aiIdlePrompts.length;
        this.aiIdlePromptTickSec = AI_IDLE_PROMPT_ROTATION_SEC;
      }
    }, 1000);

    this.fetchInitialState();
    this.connectWebSocket();

    // Auto-enable audio when launched inside the 24/7 Docker Chromium streamer (?autoplay=1)
    if (typeof window !== 'undefined' && window.location.search.includes('autoplay=1') && !this.audioEnabled) {
      this.audioEnabled = true;
      this.ensureAudioContext();
      if (this.bgMusicEnabled) {
        this.startBackgroundMusic();
      }
    }
  }

  ngOnDestroy(): void {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.clockTimer) clearInterval(this.clockTimer);
    if (this.spotlightRotationTimer) clearInterval(this.spotlightRotationTimer);
    if (this.donationIntervalTimer) clearInterval(this.donationIntervalTimer);
    if (this.donationDismissTimer) clearTimeout(this.donationDismissTimer);
    if (this.donationVoiceDeferTimer) clearTimeout(this.donationVoiceDeferTimer);
    if (this.aiToastIntervalTimer) clearInterval(this.aiToastIntervalTimer);
    if (this.aiToastDismissTimer) clearTimeout(this.aiToastDismissTimer);
    if (this.aiToastCloseAnimTimer) clearTimeout(this.aiToastCloseAnimTimer);
    if (this.aiChatReplyExpireTimer) clearTimeout(this.aiChatReplyExpireTimer);
    if (this.ttsDelayTimer) clearTimeout(this.ttsDelayTimer);
    if (this.duckWatchdogTimer) clearInterval(this.duckWatchdogTimer);
    this.stopBackgroundMusic();
    if (this.ws) {
      this.ws.close();
    }
  }

  private updateClock(): void {
    const now = new Date();
    this.currentTimeStr = now.toISOString().replace('T', ' ').substring(0, 19) + ' UTC';
  }

  // ============================================================================
  // AI SCORE COMPUTATION & SPOTLIGHT AUTO-ROTATION (2.5 MINUTES + >= 85 OVERRIDE)
  // ============================================================================
  getAiScore(token: MemecoinToken | null | undefined): number {
    if (!token) return 0;
    if (typeof token.ai_score === 'number') {
      return Math.max(1, Math.min(99, Math.round(token.ai_score)));
    }
    const baseSafety = Math.max(0, Math.min(100, 100 - Number(token.risk_score ?? 50)));
    const liqBonus =
      token.liquidity_usd >= 50_000 ? 8 : token.liquidity_usd >= 15_000 ? 5 : token.liquidity_usd >= 5_000 ? 2 : -8;
    const flowBonus = token.buys_5m > token.sells_5m ? 4 : 0;
    const statusCap = token.risk_level === 'SAFE' ? 98 : token.risk_level === 'WARNING' ? 79 : 45;
    const raw = baseSafety + liqBonus + flowBonus;
    if (token.risk_level === 'SAFE') {
      return Math.max(82, Math.min(statusCap, Math.round(raw)));
    }
    return Math.max(5, Math.min(statusCap, Math.round(raw)));
  }

  private startSpotlightRotationTimer(): void {
    if (this.spotlightRotationTimer) {
      clearInterval(this.spotlightRotationTimer);
    }
    this.rotationCountdownSec = Math.floor(this.SPOTLIGHT_ROTATION_INTERVAL_MS / 1000);
    this.spotlightRotationTimer = setInterval(() => {
      this.rotateSpotlightToken();
    }, this.SPOTLIGHT_ROTATION_INTERVAL_MS);
  }

  private resetSpotlightRotationTimer(): void {
    this.startSpotlightRotationTimer();
  }

  private getTopSpotlightCandidates(): MemecoinToken[] {
    if (!this.tokens.length) return [];
    const scored = [...this.tokens].sort((a, b) => this.getAiScore(b) - this.getAiScore(a));
    const safeOrHigh = scored.filter(t => t.risk_level === 'SAFE' || this.getAiScore(t) >= 70);
    return (safeOrHigh.length > 0 ? safeOrHigh : scored).slice(0, 6);
  }

  private rotateSpotlightToken(): void {
    const candidates = this.getTopSpotlightCandidates();
    if (candidates.length === 0) return;

    this.rotationIndex = (this.rotationIndex + 1) % candidates.length;
    let nextToken = candidates[this.rotationIndex];
    if (candidates.length > 1 && this.focusToken && nextToken.mint === this.focusToken.mint) {
      this.rotationIndex = (this.rotationIndex + 1) % candidates.length;
      nextToken = candidates[this.rotationIndex];
    }
    this.setFocusToken(nextToken, false, false);
    this.rotationCountdownSec = Math.floor(this.SPOTLIGHT_ROTATION_INTERVAL_MS / 1000);
  }

  private evaluateIncomingTokensForSpotlightOverride(incomingTokens: MemecoinToken[]): void {
    const isInitialSeed = this.knownMints.size === 0;
    let bestOverrideCandidate: MemecoinToken | null = null;

    for (const token of incomingTokens) {
      const isNew = !this.knownMints.has(token.mint);
      this.knownMints.add(token.mint);

      if (!isInitialSeed && isNew && this.getAiScore(token) >= this.HIGH_AI_SCORE_OVERRIDE_THRESHOLD) {
        if (!bestOverrideCandidate || this.getAiScore(token) > this.getAiScore(bestOverrideCandidate)) {
          bestOverrideCandidate = token;
        }
      }
    }

    if (bestOverrideCandidate) {
      this.setFocusToken(bestOverrideCandidate, true, true);
    }
  }

  private updateSpotlightChartUrl(token: MemecoinToken): void {
    const targetAddress = (token.pair_address || token.mint || '').trim();
    if (!targetAddress || this.currentChartMint === targetAddress) {
      return;
    }
    this.currentChartMint = targetAddress;
    const rawEmbedUrl = `https://dexscreener.com/solana/${encodeURIComponent(targetAddress)}?embed=1&theme=dark&trades=1&info=0`;
    this.spotlightChartUrl = this.sanitizer.bypassSecurityTrustResourceUrl(rawEmbedUrl);
  }

  // ============================================================================
  // AUTOMATED 15-MINUTE DONATION POPUP (1-MINUTE DISPLAY) & SUBTLE VOICE REMINDER
  // ============================================================================
  private startDonationPopupTimer(): void {
    // Guard so the 15-minute timer is initialized once in ngOnInit and never reset by updates
    if (this.donationIntervalTimer) {
      return;
    }
    this.donationIntervalTimer = setInterval(() => {
      this.triggerDonationPopup();
    }, this.DONATION_POPUP_INTERVAL_MS);
  }

  private triggerDonationPopup(): void {
    this.showDonationPopup = true;

    if (this.donationDismissTimer) {
      clearTimeout(this.donationDismissTimer);
    }
    this.donationDismissTimer = setTimeout(() => {
      this.showDonationPopup = false;
      this.donationDismissTimer = null;
    }, this.DONATION_POPUP_DURATION_MS);

    this.speakDonationReminderSafely();
  }

  closeDonationPopup(): void {
    this.showDonationPopup = false;
    if (this.donationDismissTimer) {
      clearTimeout(this.donationDismissTimer);
      this.donationDismissTimer = null;
    }
  }

  private startAiEngagementToastTimer(): void {
    if (this.aiToastIntervalTimer) {
      return;
    }
    // Show initial toast 8 seconds after load so viewers/operators see it immediately, then every 2 minutes
    setTimeout(() => {
      this.triggerAiEngagementToast();
    }, 8_000);
    this.aiToastIntervalTimer = setInterval(() => {
      this.triggerAiEngagementToast();
    }, AI_TOAST_INTERVAL_MS);
  }

  private triggerAiEngagementToast(): void {
    this.aiToastClosing = false;
    this.showAiToast = true;

    if (this.aiToastDismissTimer) clearTimeout(this.aiToastDismissTimer);
    if (this.aiToastCloseAnimTimer) clearTimeout(this.aiToastCloseAnimTimer);

    this.aiToastDismissTimer = setTimeout(() => {
      this.aiToastClosing = true;
      this.aiToastCloseAnimTimer = setTimeout(() => {
        this.showAiToast = false;
        this.aiToastClosing = false;
      }, 380);
    }, AI_TOAST_DURATION_MS - 380);
  }

  get currentAiIdlePrompt(): string {
    return this.aiIdlePrompts[this.aiIdlePromptIndex] || this.aiIdlePrompts[0];
  }

  private speakDonationReminderSafely(): void {
    if (!this.audioEnabled || typeof window === 'undefined' || !('speechSynthesis' in window)) {
      return;
    }

    const reminderText =
      'Enjoying the live scanner? Support the server costs with a Solana tip using the QR code on screen.';

    const isAlertCurrentlySpeaking =
      this.isSpeakingTts ||
      window.speechSynthesis.speaking ||
      (this.currentAudio !== null && !this.currentAudio.paused);

    if (isAlertCurrentlySpeaking) {
      // Defer briefly so we never overlap with an active token voice alert
      if (this.donationVoiceDeferTimer) {
        clearTimeout(this.donationVoiceDeferTimer);
      }
      this.donationVoiceDeferTimer = setTimeout(() => {
        if (
          this.showDonationPopup &&
          this.audioEnabled &&
          !this.isSpeakingTts &&
          !window.speechSynthesis.speaking &&
          (!this.currentAudio || this.currentAudio.paused)
        ) {
          const sessionId = ++this.activeVoiceSessionId;
          this.duckBackgroundMusic();
          this.speakWithBrowserFallback(reminderText, sessionId);
        }
      }, 3500);
      return;
    }

    const sessionId = ++this.activeVoiceSessionId;
    this.duckBackgroundMusic();
    this.speakWithBrowserFallback(reminderText, sessionId);
  }

  private async generateDonationQrCode(): Promise<void> {
    try {
      this.donationQrDataUrl = await QRCode.toDataURL(this.donationWalletAddress, {
        width: 140,
        margin: 1,
        color: {
          dark: '#06080f',
          light: '#14f195'
        }
      });
    } catch {
      this.donationQrDataUrl = '';
    }
  }

  // ============================================================================
  // WEBSOCKET & API DATA STREAM
  // ============================================================================
  async fetchInitialState(): Promise<void> {
    try {
      const resp = await fetch(`${environment.apiUrl}/api/state`);
      if (!resp.ok) return;
      const data = await resp.json();
      this.applyStatePayload(data);
    } catch {
      // Handled by WebSocket reconnection
    }
  }

  connectWebSocket(): void {
    try {
      if (this.ws) {
        this.ws.close();
      }
      this.ws = new WebSocket(environment.wsUrl);

      this.ws.onopen = () => {
        this.wsConnected = true;
      };

      this.ws.onmessage = (event: MessageEvent) => {
        try {
          const msg = JSON.parse(event.data);
          this.handleWsMessage(msg);
        } catch (err) {
          console.error('WS parse error:', err);
        }
      };

      this.ws.onclose = () => {
        this.wsConnected = false;
        this.scheduleReconnect();
      };

      this.ws.onerror = () => {
        this.wsConnected = false;
      };
    } catch {
      this.scheduleReconnect();
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
    }
    this.reconnectTimer = setTimeout(() => this.connectWebSocket(), 3500);
  }

  private applyStatePayload(data: any): void {
    if (Array.isArray(data.tokens) && data.tokens.length > 0) {
      this.tokens = data.tokens.slice(0, 12);
      this.evaluateIncomingTokensForSpotlightOverride(this.tokens);
    }
    if (data.stats) {
      this.stats = { ...this.stats, ...data.stats };
    }
    if (data.focus_token && !this.focusToken) {
      this.setFocusToken(data.focus_token, false, false);
    } else if (!this.focusToken && this.tokens.length > 0) {
      const candidates = this.getTopSpotlightCandidates();
      this.setFocusToken(candidates[0] || this.tokens[0], false, false);
    }

    const combined: TickerItem[] = [];
    if (Array.isArray(data.whale_alerts)) {
      for (const w of data.whale_alerts) {
        combined.push({
          id: w.id || `w-${Math.random()}`,
          type: 'WHALE_ALERT',
          category: 'WHALE BUY',
          title: w.title,
          timestamp: w.timestamp
        });
      }
    }
    if (Array.isArray(data.news)) {
      for (const n of data.news) {
        combined.push({
          id: n.id || `n-${Math.random()}`,
          type: 'BREAKING_NEWS',
          category: 'BREAKING NEWS',
          title: n.title,
          timestamp: n.timestamp
        });
      }
    }
    if (combined.length > 0) {
      this.tickerItems = combined.slice(0, 20);
    }
  }

  private handleWsMessage(msg: any): void {
    switch (msg.type) {
      case 'INITIAL_STATE':
        this.applyStatePayload(msg);
        break;

      case 'SCAN_UPDATE':
        if (Array.isArray(msg.tokens)) {
          this.tokens = msg.tokens.slice(0, 12);
          this.evaluateIncomingTokensForSpotlightOverride(this.tokens);
          if (!this.focusToken && this.tokens.length > 0) {
            const candidates = this.getTopSpotlightCandidates();
            this.setFocusToken(candidates[0] || this.tokens[0], false, false);
          } else if (this.focusToken) {
            // Keep spotlight metrics fresh if updated in latest scan
            const updatedFocus = this.tokens.find(t => t.mint === this.focusToken?.mint);
            if (updatedFocus) {
              this.focusToken = {
                ...updatedFocus,
                ai_verdict: updatedFocus.ai_verdict || this.focusToken.ai_verdict
              };
            }
          }
        }
        if (msg.stats) {
          this.stats = { ...this.stats, ...msg.stats };
        }
        break;

      case 'SAFE_GEM':
        if (msg.token) {
          this.knownMints.add(msg.token.mint);
          const score = this.getAiScore(msg.token);
          if (score >= this.HIGH_AI_SCORE_OVERRIDE_THRESHOLD || !this.focusToken) {
            this.setFocusToken(msg.token, true, true);
          }
          this.playTtsAudio(msg.audio_url || msg.token.audio_url, msg.tts_text || msg.token.tts_text);
        }
        break;

      case 'TOKEN_AUDIT':
        if (msg.token) {
          if (msg.requested_by && !msg.token.requested_by) {
            msg.token.requested_by = msg.requested_by;
          }
          this.knownMints.add(msg.token.mint);
          this.setFocusToken(msg.token, true, true);
          this.playTtsAudio(msg.audio_url || msg.token.audio_url, msg.tts_text || msg.token.tts_text);
        }
        break;

      case 'WHALE_ALERT':
        if (msg.alert) {
          const item: TickerItem = {
            id: msg.alert.id || `whale-${Date.now()}`,
            type: 'WHALE_ALERT',
            category: 'WHALE BUY',
            title: msg.alert.title,
            timestamp: msg.alert.timestamp
          };
          this.tickerItems = [item, ...this.tickerItems.filter(i => i.id !== item.id)].slice(0, 20);
          const whaleAudioUrl = msg.audio_url || msg.alert.audio_url;
          const whaleTtsText = msg.tts_text || msg.alert.tts_text;
          if (whaleAudioUrl || whaleTtsText) {
            this.playTtsAudio(whaleAudioUrl, whaleTtsText);
          } else {
            this.playAlertSound('WHALE');
          }
        }
        break;

      case 'BREAKING_NEWS':
        if (msg.news) {
          const item: TickerItem = {
            id: msg.news.id || `news-${Date.now()}`,
            type: 'BREAKING_NEWS',
            category: 'BREAKING NEWS',
            title: msg.news.title,
            timestamp: msg.news.timestamp
          };
          this.tickerItems = [item, ...this.tickerItems.filter(i => i.id !== item.id)].slice(0, 20);
        }
        break;

      case 'AI_CHAT_REPLY':
        if (msg.answer) {
          this.activeAiChatReply = {
            author: msg.author || 'Viewer',
            question: msg.question || '',
            answer: msg.answer,
            timestamp: msg.timestamp || new Date().toISOString()
          };
          if (this.aiChatReplyExpireTimer) {
            clearTimeout(this.aiChatReplyExpireTimer);
          }
          this.aiChatReplyExpireTimer = setTimeout(() => {
            this.activeAiChatReply = null;
          }, 15_000);
          this.playTtsAudio(msg.audio_url, msg.tts_text || msg.answer);
        }
        break;
    }
  }

  setFocusToken(token: MemecoinToken, highlight: boolean, resetTimer = false): void {
    this.focusToken = token;
    this.updateSpotlightChartUrl(token);
    if (resetTimer) {
      this.resetSpotlightRotationTimer();
    }
    if (highlight && token.tts_text) {
      this.lastAudioBanner = token.tts_text;
    }
  }

  selectTokenFromList(token: MemecoinToken): void {
    this.setFocusToken(token, false, true);
  }

  async triggerManualCheck(mintOverride?: string): Promise<void> {
    let raw = (mintOverride || this.manualMintInput || '').trim();
    if (!mintOverride && raw.toLowerCase().startsWith('!ask ')) {
      if (this.ws && this.wsConnected) {
        this.ws.send(JSON.stringify({ action: 'ask', question: raw, author: 'LiveChat' }));
        this.manualMintInput = '';
      }
      return;
    }
    if (raw.toLowerCase().startsWith('!check ')) {
      raw = raw.substring(7).trim();
    }
    if (!raw || raw.length < 20) {
      return;
    }

    this.isChecking = true;
    try {
      const resp = await fetch(`${environment.apiUrl}/api/check/${encodeURIComponent(raw)}`, {
        method: 'POST'
      });
      if (resp.ok) {
        const data = await resp.json();
        if (data.token) {
          this.setFocusToken(data.token, true, true);
        }
        this.manualMintInput = '';
      }
    } catch (err) {
      console.error('Audit !check error:', err);
    } finally {
      this.isChecking = false;
    }
  }

  private async initRotatingAffiliateQrCodes(): Promise<void> {
    try {
      this.photonQrDataUrl = await QRCode.toDataURL(this.photonAffiliateUrl, {
        width: 116,
        margin: 1,
        color: {
          dark: '#05070e',
          light: '#ffffff'
        }
      });
      this.trojanQrDataUrl = await QRCode.toDataURL(this.trojanAffiliateUrl, {
        width: 116,
        margin: 1,
        color: {
          dark: '#05070e',
          light: '#ffffff'
        }
      });
      this.activeAffiliateQrDataUrl =
        this.activeAffiliatePlatform === 'PHOTON' ? this.photonQrDataUrl : this.trojanQrDataUrl;
    } catch (err) {
      console.error('Affiliate QR generation failed:', err);
    }
  }

  switchAffiliatePlatform(target?: 'PHOTON' | 'TROJAN'): void {
    this.activeAffiliatePlatform =
      target ?? (this.activeAffiliatePlatform === 'PHOTON' ? 'TROJAN' : 'PHOTON');
    this.activeAffiliateQrDataUrl =
      this.activeAffiliatePlatform === 'PHOTON' ? this.photonQrDataUrl : this.trojanQrDataUrl;
    this.affiliateCountdownSec = this.AFFILIATE_QR_ROTATION_SEC;
  }

  // ============================================================================
  // AUDIO, BACKGROUND MUSIC & DUCKING ENGINE
  // ============================================================================
  private ensureAudioContext(): AudioContext | null {
    if (!this.audioCtx) {
      const AudioContextClass =
        window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      if (AudioContextClass) {
        this.audioCtx = new AudioContextClass();
      }
    }
    if (this.audioCtx && this.audioCtx.state === 'suspended') {
      this.audioCtx.resume();
    }
    return this.audioCtx;
  }

  toggleAudio(): void {
    this.audioEnabled = !this.audioEnabled;
    if (this.audioEnabled) {
      this.ensureAudioContext();
      if (this.bgMusicEnabled) {
        this.startBackgroundMusic();
      }
      this.playTtsAudio(
        null,
        'Audio system active. Live voice alerts for new SAFE Solana gems are now operational.'
      );
    } else {
      this.cancelActiveVoicePlayback();
      this.isSpeakingTts = false;
      this.stopBackgroundMusic();
    }
  }

  private cancelActiveVoicePlayback(): void {
    if (this.ttsDelayTimer) {
      clearTimeout(this.ttsDelayTimer);
      this.ttsDelayTimer = null;
    }
    if (this.currentAudio) {
      this.currentAudio.onended = null;
      this.currentAudio.onerror = null;
      this.currentAudio.onplay = null;
      this.currentAudio.onplaying = null;
      this.currentAudio.pause();
      this.currentAudio = null;
    }
    if (this.activeUtterance) {
      this.activeUtterance.onend = null;
      this.activeUtterance.onerror = null;
      this.activeUtterance.onstart = null;
      this.activeUtterance = null;
    }
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
      window.speechSynthesis.cancel();
    }
  }

  toggleBgMusic(): void {
    this.bgMusicEnabled = !this.bgMusicEnabled;
    if (this.bgMusicEnabled) {
      if (!this.audioEnabled) {
        this.audioEnabled = true;
      }
      this.ensureAudioContext();
      this.startBackgroundMusic();
    } else {
      this.stopBackgroundMusic();
    }
  }

  private startBackgroundMusic(): void {
    if (!this.audioEnabled || !this.bgMusicEnabled) {
      return;
    }

    const targetVol = this.isSpeakingTts ? this.BG_MUSIC_DUCKED_VOL : this.BG_MUSIC_NORMAL_VOL;
    this.currentBgVolume = targetVol;

    if (!this.bgMusicAudio) {
      this.bgMusicAudio = new Audio(this.bgMusicStreamUrl);
      this.bgMusicAudio.loop = true;
      this.bgMusicAudio.crossOrigin = 'anonymous';
      this.bgMusicAudio.volume = targetVol;

      this.bgMusicAudio.addEventListener('error', () => {
        this.startWebAudioLoFiFallback();
      });
      this.bgMusicAudio.addEventListener('stalled', () => {
        if (this.bgMusicAudio && this.bgMusicAudio.paused) {
          this.startWebAudioLoFiFallback();
        }
      });
    } else {
      this.bgMusicAudio.volume = targetVol;
    }

    this.bgMusicAudio.play().then(() => {
      this.stopWebAudioLoFiFallback();
    }).catch(() => {
      this.startWebAudioLoFiFallback();
    });
  }

  private stopBackgroundMusic(): void {
    if (this.duckFadeTimer) {
      clearInterval(this.duckFadeTimer);
      this.duckFadeTimer = null;
    }
    if (this.duckWatchdogTimer) {
      clearInterval(this.duckWatchdogTimer);
      this.duckWatchdogTimer = null;
    }
    if (this.bgMusicAudio) {
      this.bgMusicAudio.pause();
    }
    this.stopWebAudioLoFiFallback();
  }

  private startWebAudioLoFiFallback(): void {
    if (this.bgFallbackActive || !this.audioEnabled || !this.bgMusicEnabled) {
      return;
    }
    const ctx = this.ensureAudioContext();
    if (!ctx) return;

    this.bgFallbackActive = true;
    this.bgSynthMasterGain = ctx.createGain();
    this.bgSynthMasterGain.gain.setValueAtTime(this.currentBgVolume, ctx.currentTime);
    this.bgSynthMasterGain.connect(ctx.destination);

    const chords: number[][] = [
      [220.0, 261.63, 329.63, 392.0],  // Am7
      [174.61, 220.0, 261.63, 329.63], // Fmaj7
      [130.81, 196.0, 246.94, 329.63], // Cmaj7
      [196.0, 246.94, 293.66, 392.0]   // G6
    ];

    const playChordPad = () => {
      if (!this.bgFallbackActive || !this.audioCtx || !this.bgSynthMasterGain) return;
      const now = this.audioCtx.currentTime;
      const chord = chords[this.chordStep % chords.length];
      this.chordStep++;

      const filter = this.audioCtx.createBiquadFilter();
      filter.type = 'lowpass';
      filter.frequency.setValueAtTime(420, now);
      filter.connect(this.bgSynthMasterGain);

      chord.forEach((freq) => {
        if (!this.audioCtx) return;
        const osc = this.audioCtx.createOscillator();
        const voiceGain = this.audioCtx.createGain();

        osc.type = 'triangle';
        osc.frequency.setValueAtTime(freq, now);

        voiceGain.gain.setValueAtTime(0.001, now);
        voiceGain.gain.linearRampToValueAtTime(0.16, now + 0.8);
        voiceGain.gain.setValueAtTime(0.16, now + 2.6);
        voiceGain.gain.exponentialRampToValueAtTime(0.001, now + 3.9);

        osc.connect(filter);
        filter.connect(voiceGain);
        voiceGain.connect(this.bgSynthMasterGain!);

        osc.start(now);
        osc.stop(now + 4.0);
      });
    };

    playChordPad();
    this.bgSynthLoopTimer = setInterval(playChordPad, 3800);
  }

  private stopWebAudioLoFiFallback(): void {
    this.bgFallbackActive = false;
    if (this.bgSynthLoopTimer) {
      clearInterval(this.bgSynthLoopTimer);
      this.bgSynthLoopTimer = null;
    }
    if (this.bgSynthMasterGain) {
      try {
        this.bgSynthMasterGain.disconnect();
      } catch {
        // Ignore disconnect errors
      }
      this.bgSynthMasterGain = null;
    }
  }

  private applyBgMusicVolume(vol: number): void {
    const clamped = Math.max(0, Math.min(1, vol));
    this.currentBgVolume = clamped;
    if (this.bgMusicAudio) {
      this.bgMusicAudio.volume = clamped;
    }
    if (this.bgSynthMasterGain && this.audioCtx) {
      this.bgSynthMasterGain.gain.setTargetAtTime(clamped, this.audioCtx.currentTime, 0.05);
    }
  }

  duckBackgroundMusic(): void {
    this.isSpeakingTts = true;
    if (this.duckFadeTimer) {
      clearInterval(this.duckFadeTimer);
      this.duckFadeTimer = null;
    }
    this.applyBgMusicVolume(this.BG_MUSIC_DUCKED_VOL);

    if (!this.duckWatchdogTimer) {
      this.duckWatchdogTimer = setInterval(() => {
        if (this.isSpeakingTts) {
          if (this.bgMusicAudio && this.bgMusicAudio.volume > this.BG_MUSIC_DUCKED_VOL) {
            this.bgMusicAudio.volume = this.BG_MUSIC_DUCKED_VOL;
          }
          if (this.bgSynthMasterGain && this.audioCtx) {
            this.bgSynthMasterGain.gain.setTargetAtTime(this.BG_MUSIC_DUCKED_VOL, this.audioCtx.currentTime, 0.03);
          }
        }
      }, 90);
    }
  }

  restoreBackgroundMusicVolume(sessionId?: number): void {
    if (sessionId !== undefined && sessionId !== this.activeVoiceSessionId) {
      return;
    }

    const htmlAudioStillPlaying =
      this.currentAudio !== null && !this.currentAudio.paused && !this.currentAudio.ended;
    const webSpeechStillPlaying =
      typeof window !== 'undefined' && 'speechSynthesis' in window && window.speechSynthesis.speaking;

    if (htmlAudioStillPlaying || webSpeechStillPlaying) {
      return;
    }

    this.isSpeakingTts = false;
    if (this.duckWatchdogTimer) {
      clearInterval(this.duckWatchdogTimer);
      this.duckWatchdogTimer = null;
    }
    if (this.duckFadeTimer) {
      clearInterval(this.duckFadeTimer);
      this.duckFadeTimer = null;
    }

    this.duckFadeTimer = setInterval(() => {
      if (this.isSpeakingTts) {
        if (this.duckFadeTimer) {
          clearInterval(this.duckFadeTimer);
          this.duckFadeTimer = null;
        }
        return;
      }

      const nextVol = Math.min(this.BG_MUSIC_NORMAL_VOL, +(this.currentBgVolume + 0.01).toFixed(3));
      this.applyBgMusicVolume(nextVol);

      if (nextVol >= this.BG_MUSIC_NORMAL_VOL && this.duckFadeTimer) {
        clearInterval(this.duckFadeTimer);
        this.duckFadeTimer = null;
      }
    }, 45);
  }

  playPreTtsBeep(): number {
    if (!this.audioEnabled) return 0;
    const ctx = this.ensureAudioContext();
    if (!ctx) return 0;

    try {
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();

      osc.type = 'sine';
      osc.frequency.setValueAtTime(520, now);
      osc.frequency.setValueAtTime(780, now + 0.09);

      gain.gain.setValueAtTime(0.22, now);
      gain.gain.setValueAtTime(0.25, now + 0.09);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.21);

      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.22);
      return 230;
    } catch {
      return 0;
    }
  }

  playAlertSound(kind: 'SAFE_GEM' | 'WHALE' | 'AUDIT'): void {
    if (!this.audioEnabled) return;
    const ctx = this.ensureAudioContext();
    if (!ctx) return;

    try {
      const now = ctx.currentTime;
      const notes =
        kind === 'WHALE'
          ? [392.0, 587.33, 783.99]
          : [520.0, 780.0];

      notes.forEach((freq, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = kind === 'WHALE' ? 'triangle' : 'sine';
        osc.frequency.setValueAtTime(freq, now + idx * 0.09);

        gain.gain.setValueAtTime(0.2, now + idx * 0.09);
        gain.gain.exponentialRampToValueAtTime(0.001, now + idx * 0.09 + 0.2);

        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + idx * 0.09);
        osc.stop(now + idx * 0.09 + 0.22);
      });
    } catch {
      // Ignore audio synthesis errors
    }
  }

  playTtsAudio(audioUrl?: string | null, fallbackText?: string): void {
    if (!this.audioEnabled) return;

    // Detach callbacks & stop any previous voice session first so stale onend never unducks
    this.cancelActiveVoicePlayback();

    const sessionId = ++this.activeVoiceSessionId;
    this.duckBackgroundMusic();
    const delayMs = this.playPreTtsBeep();

    this.ttsDelayTimer = setTimeout(() => {
      if (!this.audioEnabled || sessionId !== this.activeVoiceSessionId) {
        this.restoreBackgroundMusicVolume(sessionId);
        return;
      }

      if (audioUrl) {
        const fullUrl = audioUrl.startsWith('http') ? audioUrl : `${environment.apiUrl}${audioUrl}`;
        try {
          const audio = new Audio(fullUrl);
          audio.volume = 1.0;
          this.currentAudio = audio;

          audio.onplay = () => {
            if (sessionId === this.activeVoiceSessionId) {
              this.duckBackgroundMusic();
            }
          };
          audio.onplaying = () => {
            if (sessionId === this.activeVoiceSessionId) {
              this.duckBackgroundMusic();
            }
          };
          audio.onended = () => {
            if (this.currentAudio === audio) {
              this.currentAudio = null;
            }
            this.restoreBackgroundMusicVolume(sessionId);
          };
          audio.onerror = () => {
            if (this.currentAudio === audio) {
              this.currentAudio = null;
            }
            this.speakWithBrowserFallback(fallbackText, sessionId);
          };

          audio.play().catch(() => {
            if (this.currentAudio === audio) {
              this.currentAudio = null;
            }
            this.speakWithBrowserFallback(fallbackText, sessionId);
          });
          return;
        } catch {
          this.speakWithBrowserFallback(fallbackText, sessionId);
          return;
        }
      }

      this.speakWithBrowserFallback(fallbackText, sessionId);
    }, delayMs);
  }

  private speakWithBrowserFallback(text?: string, sessionId: number = this.activeVoiceSessionId): void {
    if (
      !this.audioEnabled ||
      !text ||
      sessionId !== this.activeVoiceSessionId ||
      typeof window === 'undefined' ||
      !('speechSynthesis' in window)
    ) {
      this.restoreBackgroundMusicVolume(sessionId);
      return;
    }
    try {
      if (this.activeUtterance) {
        this.activeUtterance.onend = null;
        this.activeUtterance.onerror = null;
        this.activeUtterance.onstart = null;
        this.activeUtterance = null;
      }
      window.speechSynthesis.cancel();

      this.duckBackgroundMusic();
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = 'en-US';
      utterance.rate = 0.92;
      utterance.pitch = 0.85;
      utterance.volume = 1.0;
      this.activeUtterance = utterance;

      utterance.onstart = () => {
        if (sessionId === this.activeVoiceSessionId) {
          this.duckBackgroundMusic();
        }
      };
      utterance.onend = () => {
        if (this.activeUtterance === utterance) {
          this.activeUtterance = null;
        }
        this.restoreBackgroundMusicVolume(sessionId);
      };
      utterance.onerror = () => {
        if (this.activeUtterance === utterance) {
          this.activeUtterance = null;
        }
        this.restoreBackgroundMusicVolume(sessionId);
      };
      window.speechSynthesis.speak(utterance);
    } catch {
      this.restoreBackgroundMusicVolume(sessionId);
    }
  }

  getBadgeLabel(level: string): string {
    if (level === 'SAFE') return 'SAFE';
    if (level === 'WARNING') return 'WARN';
    return 'DANGER';
  }

  formatRotationCountdown(): string {
    const mins = Math.floor(this.rotationCountdownSec / 60);
    const secs = this.rotationCountdownSec % 60;
    return `${mins}:${secs < 10 ? '0' : ''}${secs}`;
  }

  formatUsd(val: number | undefined | null): string {
    const n = Number(val || 0);
    if (n >= 1_000_000) return `$${(n / 1_000_000).toFixed(2)}M`;
    if (n >= 1_000) return `$${(n / 1_000).toFixed(1)}K`;
    return `$${n.toFixed(0)}`;
  }

  formatPrice(val: number | undefined | null): string {
    const n = Number(val || 0);
    if (n === 0) return '$0.00';
    if (n < 0.00001) return `$${n.toExponential(2)}`;
    if (n < 0.01) return `$${n.toFixed(6)}`;
    if (n < 1) return `$${n.toFixed(4)}`;
    return `$${n.toFixed(2)}`;
  }

  shortMint(mint: string | undefined): string {
    if (!mint || mint.length < 12) return mint || '';
    return `${mint.slice(0, 5)}...${mint.slice(-4)}`;
  }
}
