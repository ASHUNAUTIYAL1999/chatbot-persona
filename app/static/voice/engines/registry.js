/**
 * Engine registry — the only place that knows which providers exist.
 *
 * The server names an engine in `/voice/config`; this maps that name to a
 * factory. A provider is added by calling `registerSttEngine("deepgram", ...)`
 * and shipping the adapter; no consumer of the registry changes. Unknown or
 * unsupported names fall back to whatever the browser can actually do, so a
 * misconfigured deployment degrades instead of breaking.
 */
import { VoiceError, VoiceErrorCode } from "../errors.js";

/** @type {Map<string, EngineEntry>} */
const sttEngines = new Map();
/** @type {Map<string, EngineEntry>} */
const ttsEngines = new Map();

/**
 * @typedef {object} EngineEntry
 * @property {() => boolean} isSupported  Cheap, synchronous capability probe.
 * @property {(options: object) => object} create
 */

function register(registry, name, entry) {
  if (!name || typeof entry?.create !== "function") {
    throw new TypeError(`[voice] invalid engine registration for "${name}"`);
  }
  registry.set(name, {
    isSupported: entry.isSupported ?? (() => true),
    create: entry.create,
  });
}

/** @param {string} name @param {EngineEntry} entry */
export function registerSttEngine(name, entry) {
  register(sttEngines, name, entry);
}

/** @param {string} name @param {EngineEntry} entry */
export function registerTtsEngine(name, entry) {
  register(ttsEngines, name, entry);
}

function resolve(registry, requested, kind) {
  const wanted = registry.get(requested);
  if (wanted?.isSupported()) return { name: requested, entry: wanted };

  // Requested engine is missing or unusable here. Any registered engine the
  // browser does support beats failing outright.
  for (const [name, entry] of registry) {
    if (name !== requested && entry.isSupported()) {
      console.warn(
        `[voice] ${kind} engine "${requested}" unavailable — falling back to "${name}"`,
      );
      return { name, entry };
    }
  }
  return null;
}

/** @returns {boolean} whether any registered STT engine works here. */
export function isSttSupported() {
  return [...sttEngines.values()].some((entry) => entry.isSupported());
}

/** @returns {boolean} whether any registered TTS engine works here. */
export function isTtsSupported() {
  return [...ttsEngines.values()].some((entry) => entry.isSupported());
}

/**
 * @param {string} name
 * @param {object} options Passed straight to the adapter (handlers, language...).
 * @returns {import("./contract.js").SttEngine}
 */
export function createSttEngine(name, options) {
  const resolved = resolve(sttEngines, name, "speech-to-text");
  if (!resolved) throw new VoiceError(VoiceErrorCode.UNSUPPORTED);
  return resolved.entry.create(options);
}

/**
 * @param {string} name
 * @param {object} options
 * @returns {import("./contract.js").TtsEngine}
 */
export function createTtsEngine(name, options) {
  const resolved = resolve(ttsEngines, name, "text-to-speech");
  if (!resolved) throw new VoiceError(VoiceErrorCode.UNSUPPORTED);
  return resolved.entry.create(options);
}
