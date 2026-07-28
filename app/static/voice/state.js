/**
 * The voice feature's state machine.
 *
 * Voice has four things happening at once — a microphone, a speaker, an HTTP
 * stream and a user clicking buttons — and every race in a feature like this
 * comes from two of them believing different things about the current state. So
 * state lives in exactly one place, changes only through declared transitions,
 * and an illegal move is refused rather than applied. `listening -> speaking`
 * cannot happen, which is what stops the synthesiser from talking into an open
 * microphone.
 */

/** @enum {string} */
export const VoiceState = {
  IDLE: "idle",
  LISTENING: "listening",
  PROCESSING: "processing",
  SPEAKING: "speaking",
  ERROR: "error",
  PERMISSION_DENIED: "permission-denied",
};

/**
 * Legal moves. Anything absent is a bug somewhere else, and refusing it keeps
 * that bug from becoming a stuck microphone.
 *
 * Note what is deliberately missing: nothing reaches LISTENING from SPEAKING
 * without passing through IDLE, so hands-free mode has to finish talking before
 * it can start hearing.
 */
const TRANSITIONS = {
  [VoiceState.IDLE]: [
    VoiceState.LISTENING,
    VoiceState.PROCESSING,
    VoiceState.SPEAKING,
    VoiceState.ERROR,
    VoiceState.PERMISSION_DENIED,
  ],
  [VoiceState.LISTENING]: [
    VoiceState.IDLE,
    VoiceState.PROCESSING,
    VoiceState.ERROR,
    VoiceState.PERMISSION_DENIED,
  ],
  [VoiceState.PROCESSING]: [
    VoiceState.IDLE,
    VoiceState.SPEAKING,
    VoiceState.LISTENING,
    VoiceState.ERROR,
  ],
  [VoiceState.SPEAKING]: [
    VoiceState.IDLE,
    VoiceState.PROCESSING,
    VoiceState.ERROR,
  ],
  [VoiceState.ERROR]: [
    VoiceState.IDLE,
    VoiceState.LISTENING,
    VoiceState.PROCESSING,
  ],
  [VoiceState.PERMISSION_DENIED]: [
    VoiceState.IDLE,
    VoiceState.LISTENING,
  ],
};

/** States in which the microphone is, or is about to be, open. */
export const MIC_ACTIVE_STATES = new Set([VoiceState.LISTENING]);

export class VoiceStateMachine {
  /** @param {(snapshot: VoiceSnapshot) => void} [onChange] */
  constructor(onChange) {
    this._state = VoiceState.IDLE;
    this._error = null;
    this._listeners = new Set();
    if (onChange) this._listeners.add(onChange);
  }

  get state() {
    return this._state;
  }

  get error() {
    return this._error;
  }

  /** @returns {VoiceSnapshot} */
  get snapshot() {
    return { state: this._state, error: this._error };
  }

  is(...states) {
    return states.includes(this._state);
  }

  /** @returns {() => void} an unsubscribe function */
  subscribe(listener) {
    this._listeners.add(listener);
    return () => this._listeners.delete(listener);
  }

  /**
   * Attempt a transition.
   *
   * @param {string} next                  Target state.
   * @param {import("./errors.js").VoiceError} [error] Required for ERROR states.
   * @returns {boolean} whether the move was legal and applied.
   */
  transition(next, error = null) {
    if (next === this._state && next !== VoiceState.ERROR) return false;
    if (!TRANSITIONS[this._state]?.includes(next)) {
      // Not thrown: a rejected transition is a no-op by design, and voice must
      // never take the page down with it.
      console.warn(`[voice] refused transition ${this._state} -> ${next}`);
      return false;
    }
    this._state = next;
    this._error =
      next === VoiceState.ERROR || next === VoiceState.PERMISSION_DENIED
        ? error
        : null;
    this._emit();
    return true;
  }

  /** Force the machine back to a known-good state. Always legal. */
  reset() {
    if (this._state === VoiceState.IDLE && !this._error) return;
    this._state = VoiceState.IDLE;
    this._error = null;
    this._emit();
  }

  dispose() {
    this._listeners.clear();
  }

  _emit() {
    const snapshot = this.snapshot;
    for (const listener of this._listeners) {
      // One bad subscriber must not stop the others from updating.
      try {
        listener(snapshot);
      } catch (err) {
        console.error("[voice] state subscriber failed", err);
      }
    }
  }
}

/**
 * @typedef {object} VoiceSnapshot
 * @property {string} state
 * @property {import("./errors.js").VoiceError | null} error
 */
