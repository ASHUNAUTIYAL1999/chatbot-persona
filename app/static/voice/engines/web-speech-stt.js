/**
 * Speech-to-text on the Web Speech API (`SpeechRecognition`).
 *
 * Zero setup, zero cost, no audio leaves the machine — the right default. Its
 * rough edges are all handled here so nothing above has to know about them:
 *
 * - `start()` throws `InvalidStateError` if the engine is already running, and
 *   `onend` arrives *asynchronously* after `stop()`. A start immediately after a
 *   stop is therefore a race; every call is serialised through `_endPromise`.
 * - Events can arrive after we have stopped caring. `_generation` fences them.
 * - iOS Safari ignores `continuous`, ending the session after each utterance.
 *   We report the end honestly and let the controller decide whether to resume.
 * - `abort()` raises an `"aborted"` error that is not a failure when we asked
 *   for it, so deliberate stops are tracked and the error swallowed.
 */
import { VoiceError, VoiceErrorCode } from "../errors.js";
import { registerSttEngine } from "./registry.js";

const SpeechRecognitionImpl =
  typeof window !== "undefined"
    ? window.SpeechRecognition || window.webkitSpeechRecognition
    : undefined;

/** Web Speech error codes -> our vocabulary. */
const ERROR_CODES = {
  "no-speech": VoiceErrorCode.NO_SPEECH,
  aborted: VoiceErrorCode.INTERRUPTED,
  "audio-capture": VoiceErrorCode.NO_MICROPHONE,
  network: VoiceErrorCode.NETWORK,
  "not-allowed": VoiceErrorCode.PERMISSION_DENIED,
  "service-not-allowed": VoiceErrorCode.PERMISSION_DENIED,
  "bad-grammar": VoiceErrorCode.UNKNOWN,
  "language-not-supported": VoiceErrorCode.UNKNOWN,
};

/**
 * iOS Safari's implementation is single-utterance. Asking for continuous mode
 * there produces a session that appears to hang, so we don't ask.
 */
function supportsContinuous() {
  const ua = navigator.userAgent;
  const isIOS =
    /iP(hone|ad|od)/.test(ua) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  return !isIOS;
}

/**
 * Best-effort read of the microphone permission without prompting.
 *
 * Lets the UI show "blocked" before the user clicks, instead of after. Not all
 * browsers implement the microphone descriptor, hence the shrug.
 *
 * @returns {Promise<"granted"|"denied"|"prompt"|"unknown">}
 */
export async function queryMicrophonePermission() {
  try {
    const status = await navigator.permissions?.query({ name: "microphone" });
    return status?.state ?? "unknown";
  } catch {
    return "unknown";
  }
}

class WebSpeechSttEngine {
  /**
   * @param {object} options
   * @param {string} [options.language]
   * @param {boolean} [options.continuous]
   * @param {import("./contract.js").SttHandlers} options
   */
  constructor({
    language = "en-US",
    continuous,
    onStart,
    onSpeechStart,
    onResult,
    onSpeechEnd,
    onEnd,
    onError,
  } = {}) {
    this._language = language;
    this._continuous = continuous ?? supportsContinuous();
    this._handlers = { onStart, onSpeechStart, onResult, onSpeechEnd, onEnd, onError };

    this._running = false;
    this._destroyed = false;
    this._deliberateStop = false;
    /** Bumped every session; stale callbacks compare against it and bail. */
    this._generation = 0;
    /** Resolves when the current session's `onend` has fired. */
    this._endPromise = null;
    this._resolveEnd = null;

    // Built once and reused. Constructing SpeechRecognition is the slow part of
    // the first listen, so paying it at init makes the first click feel instant.
    this._recognition = this._build();
  }

  isRunning() {
    return this._running;
  }

  _build() {
    const recognition = new SpeechRecognitionImpl();
    recognition.lang = this._language;
    recognition.continuous = this._continuous;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;

    const generationOf = () => this._generation;

    recognition.onstart = () => {
      const generation = generationOf();
      this._running = true;
      this._emit("onStart", generation);
    };

    recognition.onspeechstart = () => this._emit("onSpeechStart", generationOf());
    recognition.onspeechend = () => this._emit("onSpeechEnd", generationOf());

    recognition.onresult = (event) => {
      const generation = generationOf();
      if (generation !== this._generation) return;

      // Rebuilt from the full result list rather than tracked incrementally:
      // `resultIndex` semantics differ between engines, and the list is short.
      let settled = "";
      let interim = "";
      let confidence;
      for (const result of event.results) {
        const alternative = result[0];
        if (!alternative) continue;
        if (result.isFinal) {
          settled += alternative.transcript;
          confidence = alternative.confidence;
        } else {
          interim += alternative.transcript;
        }
      }
      const transcript = `${settled} ${interim}`.replace(/\s+/g, " ").trim();
      if (!transcript) return;
      this._emit("onResult", generation, {
        transcript,
        isFinal: !interim && Boolean(settled),
        confidence,
      });
    };

    recognition.onerror = (event) => {
      const generation = generationOf();
      const code = ERROR_CODES[event.error] ?? VoiceErrorCode.UNKNOWN;
      // We asked for this one; it isn't news.
      if (code === VoiceErrorCode.INTERRUPTED && this._deliberateStop) return;
      this._emit("onError", generation, new VoiceError(code, { cause: event }));
    };

    recognition.onend = () => {
      const generation = generationOf();
      this._running = false;
      this._resolveEnd?.();
      this._resolveEnd = null;
      this._endPromise = null;
      this._emit("onEnd", generation);
      this._deliberateStop = false;
    };

    return recognition;
  }

  /** Fire a handler only if it belongs to the live session, never throwing. */
  _emit(name, generation, payload) {
    if (this._destroyed || generation !== this._generation) return;
    try {
      this._handlers[name]?.(payload);
    } catch (err) {
      console.error(`[voice] stt handler ${name} failed`, err);
    }
  }

  async start() {
    if (this._destroyed) throw new VoiceError(VoiceErrorCode.UNSUPPORTED);
    if (this._running) return;

    // A previous session may still be shutting down; `start()` during that
    // window throws. Wait it out instead of racing it.
    if (this._endPromise) {
      await this._endPromise.catch(() => {});
    }

    this._generation += 1;
    this._deliberateStop = false;
    this._endPromise = new Promise((resolve) => {
      this._resolveEnd = resolve;
    });

    this._recognition.lang = this._language;
    this._recognition.continuous = this._continuous;

    try {
      this._recognition.start();
    } catch (err) {
      // Only InvalidStateError is expected here, and only if the browser
      // disagreed with us about `_running`. Reset and surface anything else.
      this._resolveEnd?.();
      this._resolveEnd = null;
      this._endPromise = null;
      if (err?.name === "InvalidStateError") {
        this._recognition.abort();
        return;
      }
      throw new VoiceError(VoiceErrorCode.UNKNOWN, { cause: err });
    }
  }

  stop() {
    if (this._destroyed || !this._running) return;
    this._deliberateStop = true;
    try {
      this._recognition.stop();
    } catch (err) {
      console.warn("[voice] stt stop failed", err);
    }
  }

  abort() {
    if (this._destroyed) return;
    this._deliberateStop = true;
    // Bumped before aborting so in-flight results from the dying session are
    // fenced out and cannot land in the input field.
    this._generation += 1;
    try {
      this._recognition.abort();
    } catch (err) {
      console.warn("[voice] stt abort failed", err);
    }
    this._running = false;
  }

  setLanguage(language) {
    this._language = language;
  }

  destroy() {
    if (this._destroyed) return;
    this._destroyed = true;
    this._generation += 1;
    const recognition = this._recognition;
    if (recognition) {
      // Detach before aborting: abort() fires onend/onerror, and a destroyed
      // engine must not call back into a controller that has already gone.
      recognition.onstart = null;
      recognition.onspeechstart = null;
      recognition.onspeechend = null;
      recognition.onresult = null;
      recognition.onerror = null;
      recognition.onend = null;
      try {
        recognition.abort();
      } catch {
        /* already dead */
      }
    }
    this._recognition = null;
    this._running = false;
    this._resolveEnd?.();
    this._resolveEnd = null;
    this._endPromise = null;
    this._handlers = {};
  }
}

registerSttEngine("web-speech", {
  isSupported: () => Boolean(SpeechRecognitionImpl),
  create: (options) => new WebSpeechSttEngine(options),
});
