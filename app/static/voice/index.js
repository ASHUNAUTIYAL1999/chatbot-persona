/**
 * Public entry point for the voice feature.
 *
 * The host application imports exactly one function from here and gets back a
 * small façade. Everything else — engines, state machine, timers, rendering — is
 * an implementation detail behind this door.
 *
 * The façade is deliberately shaped around *chat lifecycle events* rather than
 * voice operations: `handleUserMessageSent`, `handleReplyToken`,
 * `handleReplyComplete`. The existing chat calls those where it already has
 * those things happening, and never has to reason about microphones. That is the
 * whole integration: five call sites, no restructuring.
 *
 * Import order matters once: the two adapter modules register themselves with
 * the registry as a side effect, so they must be imported before an engine is
 * ever resolved by name.
 */
import "./engines/web-speech-stt.js";
import "./engines/web-speech-tts.js";

import { VoiceController } from "./controller.js";
import { isSttSupported, isTtsSupported } from "./engines/registry.js";
import { VoiceUI } from "./ui.js";

export { VoiceState } from "./state.js";
export { VoiceError, VoiceErrorCode } from "./errors.js";
export { registerSttEngine, registerTtsEngine } from "./engines/registry.js";

/** Fall back to these if `/voice/config` can't be reached. */
const FALLBACK_CONFIG = {
  sttEngine: "web-speech",
  ttsEngine: "web-speech",
  language: "en-US",
  silenceMs: 1500,
  noSpeechMs: 7000,
  maxSessionMs: 60000,
  autoSend: false,
  outputEnabled: true,
};

async function fetchConfig(fetchImpl = fetch) {
  try {
    const res = await fetchImpl("/voice/config");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    return {
      sttEngine: data.stt_engine,
      ttsEngine: data.tts_engine,
      language: data.language,
      silenceMs: data.silence_ms,
      noSpeechMs: data.no_speech_ms,
      maxSessionMs: data.max_session_ms,
      autoSend: data.auto_send,
      outputEnabled: data.output_enabled,
    };
  } catch (err) {
    // Voice is an enhancement. A missing config endpoint degrades it to sensible
    // defaults; it never stops the chat from loading.
    console.warn("[voice] using fallback config", err);
    return FALLBACK_CONFIG;
  }
}

/**
 * Wire up voice interaction.
 *
 * Returns synchronously with a usable façade — config loading and UI binding
 * finish in the background — so the caller never has to await anything and the
 * chat is interactive immediately. Calls made before wiring completes are
 * queued and replayed, which is why `setChatReady(true)` on page load is safe.
 *
 * @param {object} options
 * @param {object} options.elements               DOM nodes the UI drives.
 * @param {(text: string) => void} options.onTranscript   Write the draft.
 * @param {() => void} options.onSubmit           Send the current draft.
 * @param {(message: string, level: string) => void} [options.onNotice]
 * @param {() => string} options.getDraft         Read the draft.
 * @param {() => boolean} [options.shortcutsEnabled]
 * @param {typeof fetch} [options.fetchImpl]      Used to load `/voice/config`;
 *   pass an authenticated wrapper when that endpoint requires a token.
 * @returns {VoiceFacade}
 */
export function initVoice(options) {
  const { elements, shortcutsEnabled, onNotice, fetchImpl, ...hostCallbacks } = options;

  const supported = isSttSupported() || isTtsSupported();
  if (!supported) {
    // Nothing to hook up. Hide the affordances rather than showing dead buttons,
    // and hand back a façade whose methods are all no-ops so the chat's call
    // sites need no capability checks of their own.
    for (const element of Object.values(elements)) {
      if (element) element.hidden = true;
    }
    onNotice?.(
      "Voice isn't available in this browser — typing works as usual.",
      "info",
    );
    return createNoopFacade();
  }

  /** @type {VoiceController | null} */
  let controller = null;
  /** @type {VoiceUI | null} */
  let ui = null;
  /** Calls that arrived before the controller existed, replayed in order. */
  const pending = [];

  const call = (method, args) => {
    if (controller) return controller[method](...args);
    pending.push([method, args]);
    return undefined;
  };

  fetchConfig(fetchImpl).then((config) => {
    controller = new VoiceController({ config, onNotice, ...hostCallbacks });
    ui = new VoiceUI({ controller, elements, shortcutsEnabled });
    for (const [method, args] of pending) {
      try {
        controller[method](...args);
      } catch (err) {
        console.error(`[voice] deferred ${method} failed`, err);
      }
    }
    pending.length = 0;
  });

  const facade = {
    setChatReady: (...args) => call("setChatReady", args),
    resetConversation: (...args) => call("resetConversation", args),
    handleUserMessageSent: (...args) => call("handleUserMessageSent", args),
    handleReplyToken: (...args) => call("handleReplyToken", args),
    handleReplyComplete: (...args) => call("handleReplyComplete", args),
    handleReplyError: (...args) => call("handleReplyError", args),
    get state() {
      return controller?.state ?? "idle";
    },
    dispose() {
      ui?.dispose();
      controller?.dispose();
      ui = null;
      controller = null;
      pending.length = 0;
    },
  };

  // Browsers do not reliably stop synthesis on navigation, and a voice that
  // keeps talking after the page is gone is the single most alarming bug this
  // feature can ship.
  window.addEventListener("pagehide", () => facade.dispose(), { once: true });

  return facade;
}

function createNoopFacade() {
  const noop = () => {};
  return {
    setChatReady: noop,
    resetConversation: noop,
    handleUserMessageSent: noop,
    handleReplyToken: noop,
    handleReplyComplete: noop,
    handleReplyError: noop,
    state: "idle",
    dispose: noop,
  };
}

/**
 * @typedef {ReturnType<typeof initVoice>} VoiceFacade
 */
