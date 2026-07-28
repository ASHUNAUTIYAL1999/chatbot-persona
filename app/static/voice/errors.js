/**
 * One error type for the whole voice layer.
 *
 * Engines speak different dialects — the Web Speech API reports
 * `"not-allowed"`, a Deepgram socket reports a close code, Whisper reports an
 * HTTP status. Each adapter translates its own failures into these codes, so the
 * controller and the UI only ever branch on this vocabulary and a new provider
 * cannot introduce a new error shape they have to learn.
 */

/** @enum {string} */
export const VoiceErrorCode = {
  /** The browser has no engine for this capability. */
  UNSUPPORTED: "unsupported",
  /** Microphone access was refused, by the user or by policy. */
  PERMISSION_DENIED: "permission-denied",
  /** No microphone, or the OS handed us a dead input device. */
  NO_MICROPHONE: "no-microphone",
  /** The mic opened but nobody said anything. */
  NO_SPEECH: "no-speech",
  /** Recognition ran past its allotted time. */
  TIMEOUT: "timeout",
  /** The engine needs the network and could not reach it. Retryable. */
  NETWORK: "network",
  /** Recognition died mid-session for a reason we can retry through. */
  INTERRUPTED: "interrupted",
  /** Speech synthesis failed. */
  SYNTHESIS_FAILED: "synthesis-failed",
  /** Anything an adapter could not classify. */
  UNKNOWN: "unknown",
};

/** Codes worth silently retrying before bothering the user. */
const RETRYABLE = new Set([
  VoiceErrorCode.NETWORK,
  VoiceErrorCode.INTERRUPTED,
]);

/** Codes that mean "stop trying until the user fixes something". */
const FATAL = new Set([
  VoiceErrorCode.UNSUPPORTED,
  VoiceErrorCode.PERMISSION_DENIED,
  VoiceErrorCode.NO_MICROPHONE,
]);

/**
 * What to say to a human. Kept beside the codes rather than in the UI so a new
 * engine that raises an existing code gets a sensible message for free.
 */
const MESSAGES = {
  [VoiceErrorCode.UNSUPPORTED]:
    "This browser can't do voice. Chrome, Edge or Safari will work — you can still type.",
  [VoiceErrorCode.PERMISSION_DENIED]:
    "Microphone access is blocked. Allow it from the padlock in the address bar, then try again.",
  [VoiceErrorCode.NO_MICROPHONE]:
    "No microphone found. Plug one in or pick one in your system sound settings.",
  [VoiceErrorCode.NO_SPEECH]: "Didn't catch that — tap the mic and try again.",
  [VoiceErrorCode.TIMEOUT]: "Stopped listening after a while of quiet.",
  [VoiceErrorCode.NETWORK]:
    "Speech recognition couldn't reach the network. Check your connection and retry.",
  [VoiceErrorCode.INTERRUPTED]: "Listening was interrupted. Try again.",
  [VoiceErrorCode.SYNTHESIS_FAILED]:
    "Couldn't read that out loud. Voice replies are off for now.",
  [VoiceErrorCode.UNKNOWN]: "Voice hit a snag. Try again, or type instead.",
};

export class VoiceError extends Error {
  /**
   * @param {string} code       One of {@link VoiceErrorCode}.
   * @param {object} [options]
   * @param {string} [options.message] Overrides the default human-readable text.
   * @param {unknown} [options.cause]  The original engine-level error/event.
   */
  constructor(code, { message, cause } = {}) {
    super(message || MESSAGES[code] || MESSAGES[VoiceErrorCode.UNKNOWN]);
    this.name = "VoiceError";
    this.code = code;
    this.cause = cause;
  }

  /** True when retrying on its own is reasonable. */
  get isRetryable() {
    return RETRYABLE.has(this.code);
  }

  /** True when retrying is pointless until the user changes something. */
  get isFatal() {
    return FATAL.has(this.code);
  }
}

/** Wraps anything thrown by an engine so callers only ever see a VoiceError. */
export function toVoiceError(value, fallbackCode = VoiceErrorCode.UNKNOWN) {
  if (value instanceof VoiceError) return value;
  return new VoiceError(fallbackCode, { cause: value });
}
