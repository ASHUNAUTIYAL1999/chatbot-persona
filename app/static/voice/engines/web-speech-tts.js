/**
 * Text-to-speech on the Web Speech API (`speechSynthesis`).
 *
 * The queue here is the point. Replies stream in as sentences, so `speak()` has
 * to *append* to what is already playing rather than restart it — otherwise the
 * second sentence cuts off the first. One drain loop plays entries in order; a
 * cancel token invalidates everything still queued.
 *
 * Quirks kept local to this file:
 *
 * - `getVoices()` is empty until the browser has loaded voices, hence
 *   `onvoiceschanged`.
 * - Long utterances get truncated in Chrome, so text is chunked (see text.js).
 * - Utterances are garbage collected mid-speech if nothing references them;
 *   `_active` holds the reference.
 * - iOS Safari refuses to speak unless the first call came from a user gesture,
 *   which is what `prime()` is for.
 * - `cancel()` fires `onend`/`onerror("interrupted")` — a normal outcome, not a
 *   failure, so it resolves rather than rejects.
 */
import { VoiceError, VoiceErrorCode } from "../errors.js";
import { chunkForUtterance, sanitizeForSpeech } from "../text.js";
import { registerTtsEngine } from "./registry.js";

const synth = typeof window !== "undefined" ? window.speechSynthesis : undefined;

const MAX_UTTERANCE_CHARS = 180;

/** Prefer voices that sound like a person and don't need a round trip. */
function scoreVoice(voice, language) {
  let score = 0;
  const lang = voice.lang?.toLowerCase() ?? "";
  const target = language.toLowerCase();
  if (lang === target) score += 40;
  else if (lang.split("-")[0] === target.split("-")[0]) score += 20;
  if (/natural|neural|premium|enhanced/i.test(voice.name)) score += 15;
  if (/google|microsoft/i.test(voice.name)) score += 8;
  if (voice.localService) score += 5; // no network hop, lower latency
  if (voice.default) score += 2;
  return score;
}

class WebSpeechTtsEngine {
  /**
   * @param {object} options
   * @param {string} [options.language]
   * @param {number} [options.rate]
   * @param {number} [options.pitch]
   * @param {import("./contract.js").TtsHandlers} options
   */
  constructor({ language = "en-US", rate = 1.02, pitch = 1, onStart, onEnd, onError } = {}) {
    this._language = language;
    this._rate = rate;
    this._pitch = pitch;
    this._handlers = { onStart, onEnd, onError };

    /** @type {Array<{text: string, token: number, resolve: (() => void) | null}>} */
    this._queue = [];
    this._draining = false;
    this._announcedStart = false;
    this._destroyed = false;
    this._primed = false;
    /** Bumped by cancel(); queued entries below it are dropped. */
    this._token = 0;
    /** Keeps the in-flight utterance from being collected mid-sentence. */
    this._active = null;

    this._voice = null;
    this._loadVoice();
    this._onVoicesChanged = () => this._loadVoice();
    synth?.addEventListener?.("voiceschanged", this._onVoicesChanged);
  }

  _loadVoice() {
    const voices = synth?.getVoices?.() ?? [];
    if (!voices.length) return; // not ready yet; voiceschanged will call back
    this._voice = voices.reduce((best, voice) =>
      !best || scoreVoice(voice, this._language) > scoreVoice(best, this._language)
        ? voice
        : best,
    null);
  }

  isSpeaking() {
    return this._draining;
  }

  /**
   * Unlock playback. Must be called from inside a real user gesture; harmless
   * everywhere else.
   */
  prime() {
    if (this._primed || this._destroyed || !synth) return;
    this._primed = true;
    try {
      const utterance = new SpeechSynthesisUtterance("");
      utterance.volume = 0;
      synth.speak(utterance);
      synth.cancel();
    } catch {
      /* priming is best-effort */
    }
  }

  /**
   * Queue `text` behind anything already playing.
   *
   * @param {string} text
   * @returns {Promise<void>} resolves when this text finished or was cancelled.
   */
  speak(text) {
    if (this._destroyed || !synth) return Promise.resolve();
    const chunks = chunkForUtterance(sanitizeForSpeech(text), MAX_UTTERANCE_CHARS);
    if (!chunks.length) return Promise.resolve();

    const token = this._token;
    return new Promise((resolve) => {
      chunks.forEach((chunk, index) => {
        this._queue.push({
          text: chunk,
          token,
          // Only the last chunk settles the caller's promise.
          resolve: index === chunks.length - 1 ? resolve : null,
        });
      });
      this._drain();
    });
  }

  async _drain() {
    if (this._draining) return;
    this._draining = true;
    try {
      while (this._queue.length && !this._destroyed) {
        // Removed up front: a cancel during the await must not leave the loop
        // shifting an entry that belongs to the next queue.
        const entry = this._queue.shift();
        if (entry.token !== this._token) {
          entry.resolve?.();
          continue;
        }
        if (!this._announcedStart) {
          this._announcedStart = true;
          this._emit("onStart");
        }
        await this._speakChunk(entry);
        entry.resolve?.();
      }
    } finally {
      this._draining = false;
      this._active = null;
      if (this._announcedStart) {
        this._announcedStart = false;
        this._emit("onEnd");
      }
      // A speak() that landed while we were tearing down would otherwise sit in
      // the queue with nobody to drain it.
      if (this._queue.length && !this._destroyed) this._drain();
    }
  }

  /** @returns {Promise<void>} always resolves — failures are reported, not thrown. */
  _speakChunk(entry) {
    return new Promise((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        this._active = null;
        resolve();
      };

      let utterance;
      try {
        utterance = new SpeechSynthesisUtterance(entry.text);
      } catch (err) {
        this._emit("onError", new VoiceError(VoiceErrorCode.SYNTHESIS_FAILED, { cause: err }));
        finish();
        return;
      }

      utterance.lang = this._language;
      utterance.rate = this._rate;
      utterance.pitch = this._pitch;
      if (this._voice) utterance.voice = this._voice;

      utterance.onend = finish;
      utterance.onerror = (event) => {
        // "interrupted"/"canceled" are what cancel() looks like from here.
        if (event?.error !== "interrupted" && event?.error !== "canceled") {
          this._emit(
            "onError",
            new VoiceError(VoiceErrorCode.SYNTHESIS_FAILED, { cause: event }),
          );
        }
        finish();
      };

      this._active = utterance;
      try {
        synth.speak(utterance);
      } catch (err) {
        this._emit("onError", new VoiceError(VoiceErrorCode.SYNTHESIS_FAILED, { cause: err }));
        finish();
      }
    });
  }

  /** Stop now and drop everything queued. */
  cancel() {
    if (!synth) return;
    this._token += 1;
    for (const entry of this._queue) entry.resolve?.();
    this._queue.length = 0;
    try {
      synth.cancel();
    } catch (err) {
      console.warn("[voice] tts cancel failed", err);
    }
  }

  setLanguage(language) {
    this._language = language;
    this._loadVoice();
  }

  _emit(name, payload) {
    if (this._destroyed && name !== "onEnd") return;
    try {
      this._handlers[name]?.(payload);
    } catch (err) {
      console.error(`[voice] tts handler ${name} failed`, err);
    }
  }

  destroy() {
    if (this._destroyed) return;
    this._destroyed = true;
    synth?.removeEventListener?.("voiceschanged", this._onVoicesChanged);
    this.cancel();
    this._active = null;
    this._handlers = {};
  }
}

registerTtsEngine("web-speech", {
  isSupported: () =>
    Boolean(synth) && typeof window.SpeechSynthesisUtterance === "function",
  create: (options) => new WebSpeechTtsEngine(options),
});
