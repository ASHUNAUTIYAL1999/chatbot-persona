/**
 * Turning chat text into speakable text.
 *
 * Two jobs, both about latency and listenability:
 *
 * - **Sanitising.** Personas write like people text — emoji, "lol", stretched
 *   vowels, stray asterisks. Synthesisers read emoji out by name ("smiling face
 *   with tears of joy") and spell URLs character by character, which ruins an
 *   otherwise good reply. Strip that before it reaches an engine.
 * - **Streaming.** Replies arrive as SSE tokens. Waiting for the last token
 *   before speaking adds the model's entire generation time to time-to-first-
 *   audio. Emitting whole sentences as they close removes that wait.
 */

/**
 * Emoji, pictographs, variation selectors and ZWJ. Kept as one class so a
 * sequence like a ZWJ family renders as nothing rather than three names.
 */
const EMOJI = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE00}-\u{FE0F}\u{1F1E6}-\u{1F1FF}\u{200D}\u{2190}-\u{21FF}\u{2B00}-\u{2BFF}]/gu;

/**
 * Make `text` pleasant to hear.
 *
 * Deliberately conservative: it never rewrites words, only removes things that
 * are visual-only. The transcript the user reads on screen is untouched — this
 * output goes to the speaker and nowhere else.
 */
export function sanitizeForSpeech(text) {
  if (!text) return "";
  return (
    String(text)
      .replace(EMOJI, " ")
      // Links read as gibberish; name them instead.
      .replace(/https?:\/\/\S+/gi, " link ")
      // Markdown emphasis and code fences are typography, not speech.
      .replace(/```[\s\S]*?```/g, " code block ")
      .replace(/[*_`~]+/g, "")
      // "!!!!" and "????" make some engines pause absurdly long.
      .replace(/([!?.,])\1{1,}/g, "$1")
      .replace(/\s+/g, " ")
      .trim()
  );
}

/**
 * Split text into pieces an utterance can safely carry.
 *
 * Chrome truncates or stalls on long utterances, so callers cap length. Splits
 * prefer sentence ends, then clause punctuation, then word gaps — never
 * mid-word, which is audible.
 *
 * @param {string} text
 * @param {number} [maxChars]
 * @returns {string[]}
 */
export function chunkForUtterance(text, maxChars = 180) {
  const clean = text.trim();
  if (!clean) return [];
  if (clean.length <= maxChars) return [clean];

  const chunks = [];
  let rest = clean;
  while (rest.length > maxChars) {
    const window = rest.slice(0, maxChars);
    const cut =
      lastIndexOfAny(window, /[.!?]\s/g) ??
      lastIndexOfAny(window, /[,;:—-]\s/g) ??
      window.lastIndexOf(" ");
    // No boundary at all (one enormous "word") — a hard cut is the only option.
    const at = cut > maxChars * 0.4 ? cut + 1 : maxChars;
    chunks.push(rest.slice(0, at).trim());
    rest = rest.slice(at).trim();
  }
  if (rest) chunks.push(rest);
  return chunks.filter(Boolean);
}

function lastIndexOfAny(haystack, pattern) {
  let found = null;
  for (const match of haystack.matchAll(pattern)) found = match.index;
  return found;
}

/**
 * A sentence boundary: terminal punctuation followed by whitespace.
 *
 * The lookbehind rejects decimals ("3.5") and single-letter initials, the two
 * false positives that actually show up in casual chat.
 */
const SENTENCE_END = /(?<![0-9A-Z])([.!?]+)(["')\]]*)\s/g;

/**
 * Accumulates streamed tokens and emits complete sentences as they close.
 *
 * @param {object} options
 * @param {(sentence: string) => void} options.onSentence
 * @param {number} [options.minChars]
 *   Hold back a sentence shorter than this and let it merge with the next one —
 *   a persona replying "lol." then "anyway how are you" reads better as one
 *   utterance than as two with a prosody reset between them.
 *
 *   Kept deliberately small. These personas are tuned to write short messages
 *   (the voice profile targets a median around 7 words), so a threshold set for
 *   prose-length sentences would hold back nearly every *whole reply* and give
 *   back all the latency this streaming exists to save. 12 catches genuine
 *   fragments — "ok.", "lol." — and nothing else. `flush()` ignores it entirely,
 *   so no text is ever dropped.
 * @returns {{ push: (chunk: string) => void, flush: () => void, reset: () => void }}
 */
export function createSentenceStream({ onSentence, minChars = 12 } = {}) {
  let buffer = "";

  const emit = (sentence) => {
    const text = sentence.trim();
    if (!text) return;
    try {
      onSentence?.(text);
    } catch (err) {
      console.error("[voice] sentence handler failed", err);
    }
  };

  return {
    push(chunk) {
      if (!chunk) return;
      buffer += chunk;

      // Emit every complete sentence the buffer now holds, oldest first.
      let guard = 0;
      while (guard++ < 100) {
        SENTENCE_END.lastIndex = 0;
        const match = SENTENCE_END.exec(buffer);
        if (!match) break;
        const end = match.index + match[0].length;
        // Short fragment: wait for the next sentence to join it — unless enough
        // has piled up behind it that waiting costs more than the merge gains.
        if (end < minChars && buffer.length < minChars * 3) break;
        emit(buffer.slice(0, end));
        buffer = buffer.slice(end);
      }
    },

    flush() {
      const remaining = buffer;
      buffer = "";
      emit(remaining);
    },

    reset() {
      buffer = "";
    },
  };
}
