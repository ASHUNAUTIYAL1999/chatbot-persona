/**
 * The contract every speech engine implements. Types only — no runtime code.
 *
 * This file is the whole extensibility story. The controller and the UI depend
 * on these shapes and never on a concrete engine, so adding Deepgram, Whisper,
 * ElevenLabs, Azure or an OpenAI Realtime session means writing one adapter and
 * registering it. Nothing above this line changes.
 *
 * Two rules make that hold:
 *
 * 1. **Engines report, they never decide.** An adapter emits transcripts and
 *    errors; whether that means "stop listening" or "retry" is the controller's
 *    call. A streaming provider with different timing therefore needs no policy
 *    changes.
 * 2. **Engines own their own quirks.** Chrome truncating long utterances, iOS
 *    needing a user gesture, a socket needing a keepalive — all of it stays
 *    inside the adapter, expressed through this interface.
 */

/**
 * A speech-to-text engine.
 *
 * Lifecycle: `new` -> `start()` -> events -> `stop()`/`abort()` -> reusable ->
 * `destroy()`. Implementations must serialise overlapping `start()`/`stop()`
 * calls internally: the caller is allowed to be impatient.
 *
 * @typedef {object} SttEngine
 * @property {() => Promise<void>} start
 *   Opens the microphone. Rejects with a {@link import("../errors.js").VoiceError}
 *   if it cannot. Calling `start()` while already running is a no-op, not an error.
 * @property {() => void} stop
 *   Graceful stop: finalise whatever was heard, then emit `onEnd`.
 * @property {() => void} abort
 *   Hard stop: discard pending audio. Used when the user takes over.
 * @property {() => boolean} isRunning
 * @property {() => void} destroy
 *   Releases the device and detaches every listener. Must be idempotent.
 *
 * Events are supplied as handlers on the options object at construction:
 * @typedef {object} SttHandlers
 * @property {() => void} [onStart]        Microphone is live.
 * @property {() => void} [onSpeechStart]  First audible speech in this session.
 * @property {(result: SttResult) => void} [onResult]
 * @property {() => void} [onSpeechEnd]    Engine believes the user stopped.
 * @property {() => void} [onEnd]          Session over, for any reason.
 * @property {(error: import("../errors.js").VoiceError) => void} [onError]
 *
 * @typedef {object} SttResult
 * @property {string} transcript  Everything heard this session, final + interim.
 * @property {boolean} isFinal    Whether the engine considers `transcript` settled.
 * @property {number} [confidence]
 */

/**
 * A text-to-speech engine.
 *
 * @typedef {object} TtsEngine
 * @property {(text: string) => Promise<void>} speak
 *   Queues `text` and resolves when it has finished being spoken. Resolves —
 *   does not reject — when cancelled, because a cancel is a normal outcome.
 * @property {() => void} cancel        Stops immediately and drops the queue.
 * @property {() => boolean} isSpeaking
 * @property {() => void} [prime]
 *   Optional. Called from inside a user gesture so engines that need one (iOS
 *   Safari) can unlock playback before the first real utterance.
 * @property {() => void} destroy
 *
 * @typedef {object} TtsHandlers
 * @property {() => void} [onStart]  First audio of a queue is playing.
 * @property {() => void} [onEnd]    Queue drained or cancelled.
 * @property {(error: import("../errors.js").VoiceError) => void} [onError]
 */

export {};
