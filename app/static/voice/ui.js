/**
 * The voice UI: buttons, status bar, keyboard shortcuts.
 *
 * A pure view over {@link VoiceUiSnapshot}. It reads state and writes DOM; it
 * owns no state of its own beyond the last thing it painted. Which means the
 * controller can be driven by a different engine, a test, or nothing at all, and
 * this file does not change.
 *
 * Two performance rules it holds to:
 *
 * - **Diff before writing.** A render pass compares against the previous
 *   descriptor and touches only what differs. Recognition emits results several
 *   times a second; blindly rewriting the status bar would restart its CSS
 *   animation and re-fire the aria-live announcement on every partial word.
 * - **Transcripts bypass rendering entirely.** They go straight to the input
 *   element from the controller's callback, never through a render pass.
 */
import { VoiceState } from "./state.js";

const ICONS = {
  mic: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15a3.5 3.5 0 0 0 3.5-3.5V6a3.5 3.5 0 1 0-7 0v5.5A3.5 3.5 0 0 0 12 15Zm6-3.5a6 6 0 0 1-5 5.91V21h-2v-3.59a6 6 0 0 1-5-5.91h2a4 4 0 0 0 8 0h2Z"/></svg>',
  stop: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7h10v10H7z"/></svg>',
  speakerOn:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9v6h3.5L12 19V5L7.5 9H4Zm11.5-.6a4.5 4.5 0 0 1 0 7.2v-1.7a2.8 2.8 0 0 0 0-3.8V8.4Zm0-3.4a8 8 0 0 1 0 14v-1.7a6.3 6.3 0 0 0 0-10.6V5Z"/></svg>',
  speakerOff:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9v6h3.5L12 19V5L7.5 9H4Zm11.2 0L14 10.2l1.8 1.8L14 13.8l1.2 1.2 1.8-1.8 1.8 1.8L20 13.8 18.2 12 20 10.2 18.8 9 17 10.8 15.2 9Z"/></svg>',
  replay:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5V2L7 6l5 4V7a5 5 0 1 1-5 5H5a7 7 0 1 0 7-7Z"/></svg>',
  handsFree:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a7 7 0 0 0-7 7v5a3 3 0 0 0 3 3h1v-8H7v-.2A5 5 0 0 1 17 10v.8h-2v8h2a3 3 0 0 0 3-3v-5a7 7 0 0 0-7-7Z"/></svg>',
};

/** Modifier check that treats Ctrl and Cmd alike without colliding with Cmd+M. */
function hasPrimaryModifier(event) {
  return event.ctrlKey || event.metaKey;
}

export class VoiceUI {
  /**
   * @param {object} options
   * @param {import("./controller.js").VoiceController} options.controller
   * @param {object} options.elements
   * @param {HTMLButtonElement} options.elements.micBtn
   * @param {HTMLButtonElement} options.elements.speakerBtn
   * @param {HTMLButtonElement} options.elements.handsFreeBtn
   * @param {HTMLButtonElement} options.elements.replayBtn
   * @param {HTMLElement} options.elements.status
   * @param {() => boolean} [options.shortcutsEnabled]
   *   Lets the host veto shortcuts — while a modal is open, Escape belongs to the
   *   modal, not to us.
   */
  constructor({ controller, elements, shortcutsEnabled = () => true }) {
    this._controller = controller;
    this._el = elements;
    this._shortcutsEnabled = shortcutsEnabled;
    this._last = null;
    this._disposers = [];

    this._buildStatus();
    this._buildButtons();
    this._bindEvents();
    this._disposers.push(controller.subscribe((snapshot) => this.render(snapshot)));
  }

  // ---------- one-time DOM construction ----------

  _buildStatus() {
    const status = this._el.status;
    status.innerHTML = "";

    this._eq = document.createElement("span");
    this._eq.className = "voice-eq";
    this._eq.setAttribute("aria-hidden", "true");
    this._eq.innerHTML = "<span></span><span></span><span></span><span></span>";

    // Reuses the chat's existing typing-dots styling rather than inventing a
    // second "working on it" animation.
    this._dots = document.createElement("span");
    this._dots.className = "typing";
    this._dots.setAttribute("aria-hidden", "true");
    this._dots.innerHTML = "<span></span><span></span><span></span>";

    this._text = document.createElement("span");
    this._text.className = "voice-status__text";

    this._hint = document.createElement("span");
    this._hint.className = "voice-status__hint";
    this._text.appendChild(document.createTextNode(""));
    this._textNode = this._text.firstChild;
    this._text.appendChild(this._hint);

    this._action = document.createElement("button");
    this._action.type = "button";
    this._action.className = "voice-status__action";

    status.append(this._eq, this._dots, this._text, this._action);
  }

  _buildButtons() {
    const { micBtn, speakerBtn, handsFreeBtn, replayBtn } = this._el;
    micBtn.innerHTML = ICONS.mic;
    speakerBtn.innerHTML = `${ICONS.speakerOn}<span class="voice-btn__label">Voice</span>`;
    handsFreeBtn.innerHTML = `${ICONS.handsFree}<span class="voice-btn__label">Hands-free</span>`;
    replayBtn.innerHTML = ICONS.replay;
  }

  _bindEvents() {
    this._on(this._el.micBtn, "click", () => {
      this._controller.primeAudio();
      this._controller.toggleListening();
    });
    this._on(this._el.speakerBtn, "click", () => {
      // Toggling must count as the unlocking gesture, or iOS stays silent until
      // the second reply.
      this._controller.primeAudio();
      this._controller.toggleVoiceOutput();
    });
    this._on(this._el.handsFreeBtn, "click", () => {
      this._controller.primeAudio();
      this._controller.toggleHandsFree();
    });
    this._on(this._el.replayBtn, "click", () => {
      this._controller.primeAudio();
      this._controller.replayLast();
    });
    this._on(this._action, "click", () => this._runAction());

    // Capture phase: Escape must be claimable before the chat's own handler
    // closes a modal, but only when voice actually has something to stop.
    this._on(
      document,
      "keydown",
      (event) => this._onKeydown(event),
      { capture: true },
    );
  }

  _on(target, type, handler, options) {
    target.addEventListener(type, handler, options);
    this._disposers.push(() => target.removeEventListener(type, handler, options));
  }

  // ---------- interaction ----------

  _onKeydown(event) {
    if (!this._shortcutsEnabled()) return;
    const state = this._controller.state;

    if (event.key === "Escape") {
      const busy =
        state === VoiceState.LISTENING || state === VoiceState.SPEAKING;
      if (!busy) return; // leave Escape to the modals
      event.preventDefault();
      event.stopPropagation();
      this._controller.cancelListening();
      this._controller.stopSpeaking();
      return;
    }

    if (!hasPrimaryModifier(event) || event.altKey) return;
    // `code` not `key`: Shift turns "m" into "M".
    if (event.code !== "KeyM") return;

    event.preventDefault();
    this._controller.primeAudio();
    if (event.shiftKey) this._controller.toggleVoiceOutput();
    else this._controller.toggleListening();
  }

  _runAction() {
    const state = this._controller.state;
    if (state === VoiceState.LISTENING) this._controller.stopListening();
    else if (state === VoiceState.SPEAKING) this._controller.stopSpeaking();
    else this._controller.retry();
  }

  // ---------- rendering ----------

  /**
   * Describe what the status bar should show. Pure, so rendering is a diff of
   * two plain objects rather than a pile of conditional DOM writes.
   *
   * @param {import("./controller.js").VoiceUiSnapshot} snapshot
   */
  _describe(snapshot) {
    const { state, error, heardSpeech } = snapshot;
    switch (state) {
      case VoiceState.LISTENING:
        return {
          visible: true,
          variant: "listening",
          indicator: "eq",
          text: "Listening…",
          hint: heardSpeech
            ? "Pause when you're done."
            : "Go ahead — I'll stop when you pause.",
          action: "Stop",
        };
      case VoiceState.PROCESSING:
        return {
          visible: true,
          variant: "processing",
          indicator: "dots",
          text: "Thinking…",
          hint: "",
          action: "",
        };
      case VoiceState.SPEAKING:
        return {
          visible: true,
          variant: "speaking",
          indicator: "eq",
          text: "Speaking…",
          hint: "Esc, or tap the mic to interrupt.",
          action: "Stop",
        };
      case VoiceState.PERMISSION_DENIED:
      case VoiceState.ERROR:
        return {
          visible: true,
          variant: "error",
          indicator: "none",
          text: error?.message ?? "Voice hit a snag.",
          hint: "",
          action: error?.isFatal && state !== VoiceState.PERMISSION_DENIED ? "" : "Retry",
        };
      default:
        return { visible: false, variant: "", indicator: "none", text: "", hint: "", action: "" };
    }
  }

  /** @param {import("./controller.js").VoiceUiSnapshot} snapshot */
  render(snapshot) {
    const next = { ...this._describe(snapshot), ...this._buttonState(snapshot) };
    const prev = this._last;
    this._last = next;

    this._renderStatus(next, prev);
    this._renderButtons(next, prev);
  }

  _buttonState(snapshot) {
    const { state, capabilities, chatReady, outputEnabled, handsFree, hasReplay } =
      snapshot;
    const listening = state === VoiceState.LISTENING;
    return {
      micVisible: capabilities.stt,
      micDisabled: !chatReady,
      micListening: listening,
      micError: state === VoiceState.PERMISSION_DENIED || state === VoiceState.ERROR,
      micLabel: listening
        ? "Stop voice input (Ctrl+M)"
        : "Start voice input (Ctrl+M)",
      speakerVisible: capabilities.tts,
      outputEnabled,
      handsFreeVisible: capabilities.stt,
      handsFree,
      handsFreeDisabled: !chatReady,
      replayVisible: capabilities.tts,
      replayDisabled: !hasReplay,
      speaking: state === VoiceState.SPEAKING,
    };
  }

  _renderStatus(next, prev) {
    const status = this._el.status;

    if (!prev || next.visible !== prev.visible) status.hidden = !next.visible;
    if (!next.visible) return;

    if (!prev || next.variant !== prev.variant) {
      status.className = `voice-status is-${next.variant}`;
    }
    if (!prev || next.indicator !== prev.indicator) {
      this._eq.hidden = next.indicator !== "eq";
      this._dots.hidden = next.indicator !== "dots";
    }
    // Guarded because rewriting this node re-announces it to screen readers.
    if (!prev || next.text !== prev.text) this._textNode.nodeValue = next.text;
    if (!prev || next.hint !== prev.hint) {
      this._hint.textContent = next.hint;
      this._hint.hidden = !next.hint;
    }
    if (!prev || next.action !== prev.action) {
      this._action.hidden = !next.action;
      this._action.textContent = next.action;
    }
  }

  _renderButtons(next, prev) {
    const { micBtn, speakerBtn, handsFreeBtn, replayBtn } = this._el;

    if (!prev || next.micVisible !== prev.micVisible) micBtn.hidden = !next.micVisible;
    if (!prev || next.micDisabled !== prev.micDisabled) micBtn.disabled = next.micDisabled;
    if (!prev || next.micListening !== prev.micListening) {
      micBtn.classList.toggle("is-listening", next.micListening);
      micBtn.setAttribute("aria-pressed", String(next.micListening));
      micBtn.innerHTML = next.micListening ? ICONS.stop : ICONS.mic;
    }
    if (!prev || next.micError !== prev.micError) {
      micBtn.classList.toggle("is-error", next.micError);
    }
    if (!prev || next.micLabel !== prev.micLabel) {
      micBtn.setAttribute("aria-label", next.micLabel);
      micBtn.title = next.micLabel;
    }

    if (!prev || next.speakerVisible !== prev.speakerVisible) {
      speakerBtn.hidden = !next.speakerVisible;
    }
    if (!prev || next.outputEnabled !== prev.outputEnabled) {
      speakerBtn.setAttribute("aria-pressed", String(next.outputEnabled));
      const label = next.outputEnabled
        ? "Spoken replies on — turn off (Ctrl+Shift+M)"
        : "Spoken replies off — turn on (Ctrl+Shift+M)";
      speakerBtn.setAttribute("aria-label", label);
      speakerBtn.title = label;
      speakerBtn.innerHTML = `${
        next.outputEnabled ? ICONS.speakerOn : ICONS.speakerOff
      }<span class="voice-btn__label">Voice</span>`;
    }

    if (!prev || next.handsFreeVisible !== prev.handsFreeVisible) {
      handsFreeBtn.hidden = !next.handsFreeVisible;
    }
    if (!prev || next.handsFreeDisabled !== prev.handsFreeDisabled) {
      handsFreeBtn.disabled = next.handsFreeDisabled;
    }
    if (!prev || next.handsFree !== prev.handsFree) {
      handsFreeBtn.setAttribute("aria-pressed", String(next.handsFree));
      const label = next.handsFree
        ? "Hands-free on — mic reopens after each reply"
        : "Hands-free off — turn on for a spoken conversation";
      handsFreeBtn.setAttribute("aria-label", label);
      handsFreeBtn.title = label;
    }

    if (!prev || next.replayVisible !== prev.replayVisible) {
      replayBtn.hidden = !next.replayVisible;
    }
    if (!prev || next.replayDisabled !== prev.replayDisabled) {
      replayBtn.disabled = next.replayDisabled;
      const label = next.replayDisabled
        ? "Nothing to replay yet"
        : "Replay the last reply";
      replayBtn.setAttribute("aria-label", label);
      replayBtn.title = label;
    }
  }

  dispose() {
    for (const dispose of this._disposers) {
      try {
        dispose();
      } catch (err) {
        console.error("[voice] ui teardown failed", err);
      }
    }
    this._disposers = [];
  }
}
