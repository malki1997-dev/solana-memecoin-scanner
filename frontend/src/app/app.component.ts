import { Component, OnInit, OnDestroy } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import * as QRCode from 'qrcode';
import { environment } from '../environments/environment';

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
  tokens: MemecoinToken[] = [];
  focusToken: MemecoinToken | null = null;
  tickerItems: TickerItem[] = [];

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
  readonly BG_MUSIC_NORMAL_VOL = 0.18;
  readonly BG_MUSIC_DUCKED_VOL = 0.04;

  private ws: WebSocket | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private clockTimer: ReturnType<typeof setInterval> | null = null;
  private ttsDelayTimer: ReturnType<typeof setTimeout> | null = null;
  private duckFadeTimer: ReturnType<typeof setInterval> | null = null;
  private bgSynthLoopTimer: ReturnType<typeof setInterval> | null = null;

  private audioCtx: AudioContext | null = null;
  private currentAudio: HTMLAudioElement | null = null;
  private bgMusicAudio: HTMLAudioElement | null = null;
  private bgSynthMasterGain: GainNode | null = null;
  private bgFallbackActive = false;
  private currentBgVolume = 0.18;
  private isSpeakingTts = false;
  private chordStep = 0;

  ngOnInit(): void {
    this.updateClock();
    this.clockTimer = setInterval(() => this.updateClock(), 1000);
    this.updateQrCode('So11111111111111111111111111111111111111112');
    this.fetchInitialState();
    this.connectWebSocket();
  }

  ngOnDestroy(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
    }
    if (this.clockTimer) {
      clearInterval(this.clockTimer);
    }
    if (this.ttsDelayTimer) {
      clearTimeout(this.ttsDelayTimer);
    }
    this.stopBackgroundMusic();
    if (this.ws) {
      this.ws.close();
    }
  }

  private updateClock(): void {
    const now = new Date();
    this.currentTimeStr = now.toISOString().replace('T', ' ').substring(0, 19) + ' UTC';
  }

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
      this.tokens = data.tokens.slice(0, 14);
    }
    if (data.stats) {
      this.stats = { ...this.stats, ...data.stats };
    }
    if (data.focus_token) {
      this.setFocusToken(data.focus_token, false);
    } else if (!this.focusToken && this.tokens.length > 0) {
      const firstSafe = this.tokens.find(t => t.risk_level === 'SAFE') || this.tokens[0];
      this.setFocusToken(firstSafe, false);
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
          this.tokens = msg.tokens.slice(0, 14);
          if (!this.focusToken && this.tokens.length > 0) {
            const safe = this.tokens.find(t => t.risk_level === 'SAFE') || this.tokens[0];
            this.setFocusToken(safe, false);
          }
        }
        if (msg.stats) {
          this.stats = { ...this.stats, ...msg.stats };
        }
        break;

      case 'SAFE_GEM':
        if (msg.token) {
          this.setFocusToken(msg.token, true);
          this.playTtsAudio(msg.audio_url || msg.token.audio_url, msg.tts_text || msg.token.tts_text);
        }
        break;

      case 'TOKEN_AUDIT':
        if (msg.token) {
          this.setFocusToken(msg.token, true);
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
    }
  }

  setFocusToken(token: MemecoinToken, highlight: boolean): void {
    this.focusToken = token;
    this.updateQrCode(token.mint);
    if (highlight && token.tts_text) {
      this.lastAudioBanner = token.tts_text;
    }
  }

  selectTokenFromList(token: MemecoinToken): void {
    this.setFocusToken(token, false);
  }

  async triggerManualCheck(mintOverride?: string): Promise<void> {
    let raw = (mintOverride || this.manualMintInput || '').trim();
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
          this.setFocusToken(data.token, true);
        }
        this.manualMintInput = '';
      }
    } catch (err) {
      console.error('Audit !check error:', err);
    } finally {
      this.isChecking = false;
    }
  }

  async updateQrCode(mintAddress: string): Promise<void> {
    const cleanMint = mintAddress || 'So11111111111111111111111111111111111111112';
    this.currentAffiliateUrl = `${environment.affiliateBaseUrl}${cleanMint}&ref=${encodeURIComponent(environment.affiliateRefCode)}`;
    try {
      this.qrCodeDataUrl = await QRCode.toDataURL(this.currentAffiliateUrl, {
        width: 136,
        margin: 1,
        color: {
          dark: '#06080f',
          light: '#14f195'
        }
      });
    } catch (err) {
      console.error('QR generation failed:', err);
    }
  }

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
      if (this.ttsDelayTimer) {
        clearTimeout(this.ttsDelayTimer);
        this.ttsDelayTimer = null;
      }
      if (this.currentAudio) {
        this.currentAudio.pause();
        this.currentAudio = null;
      }
      if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        window.speechSynthesis.cancel();
      }
      this.isSpeakingTts = false;
      this.stopBackgroundMusic();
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
    if (this.bgMusicAudio) {
      this.bgMusicAudio.pause();
    }
    this.stopWebAudioLoFiFallback();
  }

  /**
   * Web Audio API Synthwave / Lo-Fi chill ambient loop fallback if the external stream drops or is blocked.
   */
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

  /**
   * Immediately ducks the background music volume to 0.04 (4%) when an alert beep + TTS starts.
   */
  duckBackgroundMusic(): void {
    this.isSpeakingTts = true;
    if (this.duckFadeTimer) {
      clearInterval(this.duckFadeTimer);
      this.duckFadeTimer = null;
    }
    this.applyBgMusicVolume(this.BG_MUSIC_DUCKED_VOL);
  }

  /**
   * Gradually restores the background music volume from 0.04 back to 0.18 (18%) when TTS ends.
   */
  restoreBackgroundMusicVolume(): void {
    this.isSpeakingTts = false;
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

  /**
   * Short crisp alert beep (520Hz -> 780Hz) via Web Audio API played right before TTS voice playback.
   * Returns the beep duration in milliseconds.
   */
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

    if (this.ttsDelayTimer) {
      clearTimeout(this.ttsDelayTimer);
      this.ttsDelayTimer = null;
    }
    if (this.currentAudio) {
      this.currentAudio.pause();
      this.currentAudio = null;
    }

    // Duck background music to 0.04 (4%) immediately before beep + TTS voice
    this.duckBackgroundMusic();

    // Play crisp 520Hz -> 780Hz attention beep immediately before voice playback
    const delayMs = this.playPreTtsBeep();

    this.ttsDelayTimer = setTimeout(() => {
      if (!this.audioEnabled) {
        this.restoreBackgroundMusicVolume();
        return;
      }

      if (audioUrl) {
        const fullUrl = audioUrl.startsWith('http') ? audioUrl : `${environment.apiUrl}${audioUrl}`;
        try {
          this.currentAudio = new Audio(fullUrl);
          this.currentAudio.volume = 1.0;
          this.currentAudio.addEventListener('ended', () => {
            this.restoreBackgroundMusicVolume();
          });
          this.currentAudio.addEventListener('error', () => {
            this.speakWithBrowserFallback(fallbackText);
          });
          this.currentAudio.play().catch(() => {
            this.speakWithBrowserFallback(fallbackText);
          });
          return;
        } catch {
          this.speakWithBrowserFallback(fallbackText);
          return;
        }
      }

      this.speakWithBrowserFallback(fallbackText);
    }, delayMs);
  }

  private speakWithBrowserFallback(text?: string): void {
    if (!this.audioEnabled || !text || typeof window === 'undefined' || !('speechSynthesis' in window)) {
      this.restoreBackgroundMusicVolume();
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = 'en-US';
      utterance.rate = 0.92;
      utterance.pitch = 0.85;
      utterance.volume = 1.0;
      utterance.onend = () => {
        this.restoreBackgroundMusicVolume();
      };
      utterance.onerror = () => {
        this.restoreBackgroundMusicVolume();
      };
      window.speechSynthesis.speak(utterance);
    } catch {
      this.restoreBackgroundMusicVolume();
    }
  }

  getBadgeLabel(level: string): string {
    if (level === 'SAFE') return 'SAFE';
    if (level === 'WARNING') return 'WARN';
    return 'DANGER';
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
