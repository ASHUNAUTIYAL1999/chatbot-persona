/**
 * VoiceController — the only thing that decides what voice does.
 *
 * Engines report; the UI renders; this decides. That split is what keeps the
 * feature swappable: silence thresholds, retry policy, barge-in, hands-free
 * resumption and auto-send all live here, expressed in terms of the engine
 * contract, so replacing Web Speech with Deepgram or an OpenAI Realtime session
 * changes no policy and no pixels.
 *
 * It talks to the host application through callbacks only — it never touches the
 * chat DOM, never knows the input element, never calls fetch. That is what makes
 * it droppable into the existing chat without the two knowing about each other.
 *
 * The invariants worth stating, because the whole class exists to hold them:
 *
 * - The microphone is never open while the speaker is playing. Feedback loops in
 *   hands-free mode are otherwise guaranteed.
 * - At most one recognition session exists. `_starting` serialises entry,
 *   `_intent` fences late events, and the engine serialises the device.
 * - Every timer is registered by name and cleared on any exit path, so no
 *   dangling callback can reopen a mic after teardown.
 */
import { VoiceError, VoiceErrorCode, toVoiceError } from "./errors.js";
import {
  createSttEngine,
  createTtsEngine,
  isSttSupported,
  isTtsSupported,
} from "./engines/registry.js";
import { VoiceState, VoiceStateMachine } from "./state.js";
import { createSentenceStream } from "./text.js";
import { queryMicrophonePermission } from "./engines/web-speech-stt.js";

/** Pause before hands-free reopens the mic, so the reply's last word isn't clipped. */
const RESUME_DELAY_MS = 350;
/** Backoff for retryable recognition failures. */
const RETRY_DELAYS_MS = [400, 1200];

const DEFAULT_CONFIG = {
  sttEngine: "web-speech",
  ttsEngine: "web-speech",
  language: "en-US",
  silenceMs: 1500,
  noSpeechMs: 7000,
  maxSessionMs: 60000,
  autoSend: false,
  outputEnabled: true,
};

export class VoiceController {
  /**
   * @param {object} options
   * @param {Partial<typeof DEFAULT_CONFIG>} [options.config]
   * @param {(text: string, meta: {isFinal: boolean}) => void} [options.onTranscript]
   *   Called with the text the draft should now contain.
   * @param {() => void} [options.onSubmit] Auto-send request.
   * @param {(message: string, level: "info"|"error") => void} [options.onNotice]
   * @param {() => string} [options.getDraft]
   *   Current draft text, read once when listening starts so dictation appends
   *   to what the user already typed instead of destroying it.
   */
  constructor({ config, onTranscript, onSubmit, onNotice, getDraft } = {}) {
    this._config = { ...DEFAULT_CONFIG, ...config };
    this._host = {
      onTranscript: onTranscript ?? (() => {}),
      onSubmit: onSubmit ?? (() => {}),
      onNotice: onNotice ?? (() => {}),
      getDraft: getDraft ?? (() => ""),
    };

    this._machine = new VoiceStateMachine(() => this._notify());
    this._listeners = new Set();
    this._timers = new Map();

    this._capabilities = { stt: isSttSupported(), tts: isTtsSupported() };

    // User-facing switches.
    this._outputEnabled = this._config.outputEnabled && this._capabilities.tts;
    this._handsFree = false;
    this._chatReady = false;

    // Recognition session bookkeeping.
    /** "listen" while we want audio; "stop" the moment we don't. Fences events. */
    this._intent = "stop";
    this._starting = null;
    this._draftBase = "";
    this._transcript = "";
    this._heardSpeech = false;
    this._pendingAutoSend = false;
    this._retries = 0;

    // Reply / speech bookkeeping.
    this._replyStreaming = false;
    this._replyBuffer = "";
    this._lastReply = "";
    this._destroyed = false;

    this._sentences = createSentenceStream({
      onSentence: (sentence) => this._speak(sentence),
    });

    this._stt = null;
    this._tts = null;
    // Built up front: constructing a recogniser is the slow half of the first
    // listen, and paying it now makes the first mic click feel immediate.
    if (this._capabilities.stt) this._ensureStt();
    if (this._capabilities.tts) this._ensureTts();
  }

  // ---------- public surface: read ----------

  get state() {
    return this._machine.state;
  }

  get error() {
    return this._machine.error;
  }

  get capabilities() {
    return { ...this._capabilities };
  }

  get isSupported() {
    return this._capabilities.stt || this._capabilities.tts;
  }

  get outputEnabled() {
    return this._outputEnabled;
  }

  get handsFree() {
    return this._handsFree;
  }

  get chatReady() {
    return this._chatReady;
  }

  get hasReplay() {
    return Boolean(this._lastReply);
  }

  /** @returns {VoiceUiSnapshot} everything the UI renders from. */
  get snapshot() {
    return {
      state: this._machine.state,
      error: this._machine.error,
      capabilities: this.capabilities,
      outputEnabled: this._outputEnabled,
      handsFree: this._handsFree,
      chatReady: this._chatReady,
      hasReplay: this.hasReplay,
      heardSpeech: this._heardSpeech,
    };
  }

  /** @param {(snapshot: VoiceUiSnapshot) => void} listener @returns {() => void} */
  subscribe(listener) {
    this._listeners.add(listener);
    listener(this.snapshot);
    return () => this._listeners.delete(listener);
  }

  // ---------- public surface: host integration ----------

  /**
   * Whether a conversation is live. Gates the mic the same way the existing chat
   * gates its input, so voice can never send into a null conversation.
   */
  setChatReady(ready) {
    if (this._chatReady === ready) return;
    this._chatReady = ready;
    if (!ready) {
      this._handsFree = false;
      this.cancelListening();
      this.stopSpeaking();
      this._lastReply = "";
      this._machine.reset();
    }
    this._notify();
  }

  /** New conversation: forget the previous reply so replay can't cross chats. */
  resetConversation() {
    this._lastReply = "";
    this._replyBuffer = "";
    this._sentences.reset();
    this.cancelListening();
    this.stopSpeaking();
    this._machine.reset();
    this._notify();
  }

  /**
   * Call the instant a message is sent, from any source.
   *
   * Doing the teardown here rather than in `startListening` is what satisfies
   * "stop speaking if the user sends another message" for typed messages too —
   * the existing send path gets the behaviour without knowing about voice.
   */
  handleUserMessageSent() {
    this._sentences.reset();
    this._replyBuffer = "";
    this._replyStreaming = true;
    this._transcript = "";
    this._draftBase = "";
    this.stopSpeaking({ silent: true });
    this.cancelListening();
    this._machine.transition(VoiceState.PROCESSING);
  }

  /** Feed each SSE token so speech can start before generation finishes. */
  handleReplyToken(text) {
    if (!text) return;
    this._replyBuffer += text;
    if (this._outputEnabled) this._sentences.push(text);
  }

  /** Reply stream closed cleanly. */
  handleReplyComplete() {
    this._replyStreaming = false;
    if (this._outputEnabled) this._sentences.flush();
    else this._sentences.reset();

    const reply = this._replyBuffer.trim();
    this._replyBuffer = "";
    if (reply) this._lastReply = reply;

    // If audio is still playing, the speaker's onEnd finishes the turn instead —
    // otherwise hands-free would reopen the mic over the tail of the reply.
    if (!this._isSpeaking()) this._finishTurn();
    else this._notify();
  }

  /** Reply stream failed or was cut short. */
  handleReplyError() {
    this._replyStreaming = false;
    this._sentences.reset();
    this._replyBuffer = "";
    if (!this._isSpeaking()) this._finishTurn();
  }

  /**
   * Unlock audio playback from inside a user gesture. iOS Safari stays mute
   * otherwise; everywhere else this is a no-op.
   */
  primeAudio() {
    this._tts?.prime?.();
  }

  // ---------- public surface: user actions ----------

  toggleListening() {
    if (this._machine.is(VoiceState.LISTENING)) {
      // A manual stop is a manual stop: keep the transcript for editing.
      this._pendingAutoSend = false;
      return this.stopListening();
    }
    return this.startListening();
  }

  /**
   * Open the microphone.
   *
   * @returns {Promise<void>} resolves once the attempt settled, success or not.
   *   Never rejects — failure arrives as state + a notice.
   */
  startListening() {
    if (this._destroyed) return Promise.resolve();
    if (this._starting) return this._starting;
    if (this._machine.is(VoiceState.LISTENING)) return Promise.resolve();

    this._starting = this._startListening().finally(() => {
      this._starting = null;
    });
    return this._starting;
  }

  async _startListening() {
    if (!this._capabilities.stt) {
      this._fail(new VoiceError(VoiceErrorCode.UNSUPPORTED));
      return;
    }
    if (!this._chatReady) {
      this._host.onNotice("Pick a persona first — then the mic will work.", "info");
      return;
    }

    // Barge-in: the user reaching for the mic outranks whatever we were saying,
    // and the mic must not open while the speaker is live.
    this.stopSpeaking({ silent: true });

    const permission = await queryMicrophonePermission();
    if (permission === "denied") {
      this._fail(new VoiceError(VoiceErrorCode.PERMISSION_DENIED));
      return;
    }

    this._intent = "listen";
    this._heardSpeech = false;
    this._transcript = "";
    this._pendingAutoSend = false;
    this._draftBase = this._host.getDraft().trim();

    try {
      await this._ensureStt().start();
      // The engine's onStart also does this; whichever lands first wins and the
      // second is a no-op, which keeps the button responsive on slow starts.
      this._machine.transition(VoiceState.LISTENING);
      this._armListeningTimers();
    } catch (err) {
      this._intent = "stop";
      this._fail(toVoiceError(err));
    }
  }

  /** Graceful stop — lets the engine deliver its final transcript first. */
  stopListening() {
    if (!this._machine.is(VoiceState.LISTENING) && this._intent !== "listen") return;
    this._intent = "stop";
    this._clearTimers();
    this._stt?.stop();
  }

  /** Hard stop — discards whatever was in flight. */
  cancelListening() {
    if (this._intent !== "listen" && !this._machine.is(VoiceState.LISTENING)) return;
    this._intent = "stop";
    this._pendingAutoSend = false;
    this._clearTimers();
    this._stt?.abort();
    if (this._machine.is(VoiceState.LISTENING)) this._machine.transition(VoiceState.IDLE);
  }

  /** @param {boolean} enabled */
  setVoiceOutputEnabled(enabled) {
    const next = enabled && this._capabilities.tts;
    if (this._outputEnabled === next) return;
    this._outputEnabled = next;
    if (!next) {
      this._sentences.reset();
      this.stopSpeaking({ silent: true });
    }
    this._notify();
  }

  toggleVoiceOutput() {
    this.setVoiceOutputEnabled(!this._outputEnabled);
  }

  /**
   * Hands-free: reopen the mic after every reply and send on silence, because
   * there is no keyboard in that loop. One switch rather than two, since
   * continuous listening without auto-send just strands the user mid-turn.
   */
  setHandsFree(enabled) {
    const next = enabled && this._capabilities.stt;
    if (this._handsFree === next) return;
    this._handsFree = next;
    this._notify();
    if (!next) {
      this.cancelListening();
      return;
    }
    // Turning it on mid-idle should start the conversation, not wait for a reply.
    if (this._chatReady && this._machine.is(VoiceState.IDLE)) this.startListening();
  }

  toggleHandsFree() {
    this.setHandsFree(!this._handsFree);
  }

  /** @param {{silent?: boolean}} [options] */
  stopSpeaking({ silent = false } = {}) {
    if (!this._tts) return;
    const wasSpeaking = this._isSpeaking();
    this._sentences.reset();
    this._tts.cancel();
    if (!wasSpeaking) return;
    if (this._machine.is(VoiceState.SPEAKING)) {
      this._machine.transition(
        this._replyStreaming ? VoiceState.PROCESSING : VoiceState.IDLE,
      );
    }
    if (!silent) this._host.onNotice("Stopped reading aloud.", "info");
  }

  /**
   * Read the most recent reply again.
   *
   * Works even with voice output switched off: an explicit press is a clearer
   * signal of intent than the toggle's last position.
   */
  replayLast() {
    if (!this._lastReply || !this._capabilities.tts) return;
    this.cancelListening();
    this._tts?.cancel();
    this._speak(this._lastReply, { force: true });
  }

  /** Retry after an error, from the UI's retry button. */
  retry() {
    if (this._machine.is(VoiceState.ERROR, VoiceState.PERMISSION_DENIED)) {
      this._machine.transition(VoiceState.IDLE);
    }
    this.startListening();
  }

  dispose() {
    if (this._destroyed) return;
    this._destroyed = true;
    this._clearTimers();
    this._intent = "stop";
    this._stt?.destroy();
    this._tts?.destroy();
    this._stt = null;
    this._tts = null;
    this._machine.dispose();
    this._listeners.clear();
  }

  // ---------- engines ----------

  _ensureStt() {
    if (this._stt) return this._stt;
    this._stt = createSttEngine(this._config.sttEngine, {
      language: this._config.language,
      onStart: () => this._onSttStart(),
      onSpeechStart: () => this._onSpeechStart(),
      onResult: (result) => this._onSttResult(result),
      onSpeechEnd: () => this._onSpeechEnd(),
      onEnd: () => this._onSttEnd(),
      onError: (error) => this._onSttError(error),
    });
    return this._stt;
  }

  _ensureTts() {
    if (this._tts) return this._tts;
    this._tts = createTtsEngine(this._config.ttsEngine, {
      language: this._config.language,
      onStart: () => {
        if (this._machine.transition(VoiceState.SPEAKING)) return;
        this._notify();
      },
      onEnd: () => this._onSpeechOutputEnd(),
      onError: (error) => {
        // A broken synthesiser shouldn't keep interrupting the conversation.
        console.warn("[voice] synthesis failed", error);
        this._outputEnabled = false;
        this._host.onNotice(error.message, "error");
        this._notify();
      },
    });
    return this._tts;
  }

  // ---------- speech output ----------

  _isSpeaking() {
    return Boolean(this._tts?.isSpeaking());
  }

  _speak(text, { force = false } = {}) {
    if (!text || this._destroyed) return;
    if (!force && !this._outputEnabled) return;
    if (!this._capabilities.tts) return;
    this._ensureTts().speak(text);
    this._machine.transition(VoiceState.SPEAKING);
  }

  _onSpeechOutputEnd() {
    // Mid-stream drain: more sentences are still coming, so the turn isn't over.
    if (this._replyStreaming) {
      if (this._machine.is(VoiceState.SPEAKING)) {
        this._machine.transition(VoiceState.PROCESSING);
      }
      return;
    }
    this._finishTurn();
  }

  /** End of a full turn: settle to idle, and resume the loop if hands-free. */
  _finishTurn() {
    if (this._machine.is(VoiceState.SPEAKING, VoiceState.PROCESSING)) {
      this._machine.transition(VoiceState.IDLE);
    } else {
      this._notify();
    }
    if (this._handsFree && this._chatReady && this._machine.is(VoiceState.IDLE)) {
      this._setTimer("resume", () => this.startListening(), RESUME_DELAY_MS);
    }
  }

  // ---------- speech input events ----------

  _onSttStart() {
    if (this._intent !== "listen") return;
    this._machine.transition(VoiceState.LISTENING);
    this._armListeningTimers();
  }

  _onSpeechStart() {
    if (this._intent !== "listen") return;
    this._heardSpeech = true;
    this._retries = 0; // a working session clears the retry budget
    this._clearTimer("noSpeech");
    this._notify();
  }

  _onSttResult({ transcript, isFinal }) {
    if (this._intent !== "listen") return;
    this._heardSpeech = true;
    this._transcript = transcript;
    this._clearTimer("noSpeech");
    this._host.onTranscript(this._composeDraft(transcript), { isFinal });
    // Every result restarts the silence clock; the user is still talking.
    this._armSilenceTimer();
  }

  _onSpeechEnd() {
    if (this._intent !== "listen") return;
    // The engine believes the user stopped. Trust it, but still wait out the
    // silence window — engines fire this between words often enough that acting
    // immediately cuts people off mid-sentence.
    this._armSilenceTimer();
  }

  _onSttEnd() {
    this._clearTimer("silence");
    this._clearTimer("noSpeech");
    this._clearTimer("maxSession");

    const wanted = this._intent === "listen";
    this._intent = "stop";

    const transcript = this._transcript.trim();

    if (this._pendingAutoSend && transcript) {
      this._pendingAutoSend = false;
      this._submit();
      return;
    }
    this._pendingAutoSend = false;

    if (this._machine.is(VoiceState.LISTENING)) {
      this._machine.transition(VoiceState.IDLE);
    } else {
      this._notify();
    }

    // The engine ended a session we still wanted — iOS Safari does this after
    // every utterance. In hands-free that means "go again", not "give up".
    if (wanted && this._handsFree && this._chatReady) {
      if (transcript) this._submit();
      else this._setTimer("resume", () => this.startListening(), RESUME_DELAY_MS);
    }
  }

  _onSttError(error) {
    const wasListening = this._intent === "listen";
    this._clearTimers();

    if (error.code === VoiceErrorCode.PERMISSION_DENIED) {
      this._intent = "stop";
      this._handsFree = false; // pointless to keep retrying a blocked mic
      this._fail(error);
      return;
    }

    if (error.isRetryable && wasListening && this._retries < RETRY_DELAYS_MS.length) {
      const delay = RETRY_DELAYS_MS[this._retries];
      this._retries += 1;
      this._intent = "stop";
      this._setTimer("retry", () => this.startListening(), delay);
      return;
    }

    this._intent = "stop";
    this._retries = 0;

    if (error.code === VoiceErrorCode.NO_SPEECH) {
      // Nothing was said. Not really an error state — but a hands-free loop with
      // nobody in the room should stand down rather than hold the mic open.
      if (this._handsFree) {
        this._handsFree = false;
        this._host.onNotice("Hands-free off — I didn't hear anything.", "info");
      }
      if (this._machine.is(VoiceState.LISTENING)) {
        this._machine.transition(VoiceState.IDLE);
      }
      this._notify();
      return;
    }

    this._fail(error);
  }

  // ---------- helpers ----------

  _submit() {
    this._transcript = "";
    try {
      this._host.onSubmit();
    } catch (err) {
      console.error("[voice] submit failed", err);
      this._machine.transition(VoiceState.IDLE);
    }
  }

  /** Dictation appends to whatever the user had already typed. */
  _composeDraft(transcript) {
    return this._draftBase ? `${this._draftBase} ${transcript}` : transcript;
  }

  _fail(error) {
    const voiceError = toVoiceError(error);
    const target =
      voiceError.code === VoiceErrorCode.PERMISSION_DENIED
        ? VoiceState.PERMISSION_DENIED
        : VoiceState.ERROR;
    if (!this._machine.transition(target, voiceError)) {
      // Illegal from here (mid-teardown, say) — still tell the user.
      this._notify();
    }
    this._host.onNotice(voiceError.message, "error");
  }

  _armListeningTimers() {
    this._setTimer(
      "noSpeech",
      () => {
        if (this._heardSpeech) return;
        this._pendingAutoSend = false;
        this._intent = "stop";
        this._stt?.stop();
        this._onSttError(new VoiceError(VoiceErrorCode.NO_SPEECH));
      },
      this._config.noSpeechMs,
    );
    this._setTimer(
      "maxSession",
      () => {
        this._pendingAutoSend = Boolean(this._transcript.trim()) && this._shouldAutoSend();
        this.stopListening();
        this._host.onNotice("Stopped listening — that was a long one.", "info");
      },
      this._config.maxSessionMs,
    );
  }

  _armSilenceTimer() {
    this._setTimer(
      "silence",
      () => {
        this._pendingAutoSend = this._shouldAutoSend() && Boolean(this._transcript.trim());
        this.stopListening();
      },
      this._config.silenceMs,
    );
  }

  _shouldAutoSend() {
    return this._handsFree || this._config.autoSend;
  }

  _setTimer(name, fn, ms) {
    this._clearTimer(name);
    const id = setTimeout(() => {
      this._timers.delete(name);
      if (this._destroyed) return;
      try {
        fn();
      } catch (err) {
        console.error(`[voice] timer ${name} failed`, err);
      }
    }, ms);
    this._timers.set(name, id);
  }

  _clearTimer(name) {
    const id = this._timers.get(name);
    if (id === undefined) return;
    clearTimeout(id);
    this._timers.delete(name);
  }

  _clearTimers() {
    for (const id of this._timers.values()) clearTimeout(id);
    this._timers.clear();
  }

  _notify() {
    if (this._destroyed) return;
    const snapshot = this.snapshot;
    for (const listener of this._listeners) {
      try {
        listener(snapshot);
      } catch (err) {
        console.error("[voice] listener failed", err);
      }
    }
  }
}

/**
 * @typedef {object} VoiceUiSnapshot
 * @property {string} state
 * @property {VoiceError | null} error
 * @property {{stt: boolean, tts: boolean}} capabilities
 * @property {boolean} outputEnabled
 * @property {boolean} handsFree
 * @property {boolean} chatReady
 * @property {boolean} hasReplay
 * @property {boolean} heardSpeech
 */
