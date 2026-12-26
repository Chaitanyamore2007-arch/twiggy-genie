/**
 * Browser Web Speech API helpers (recognition + synthesis) with graceful fallbacks.
 */

export const SPEECH_LANGS = [
  { code: "en-IN", label: "English (en-IN)" },
  { code: "hi-IN", label: "Hindi (hi-IN)" },
];

export function getSpeechRecognitionCtor() {
  if (typeof window === "undefined") return null;
  return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

export function isSpeechRecognitionSupported() {
  return Boolean(getSpeechRecognitionCtor());
}

export function isSpeechSynthesisSupported() {
  return (
    typeof window !== "undefined" &&
    "speechSynthesis" in window &&
    typeof window.SpeechSynthesisUtterance !== "undefined"
  );
}

/**
 * Strip markdown tokens from Genie replies so spoken output sounds natural.
 */
export function formatReplyForSpeech(text) {
  if (!text) return "";
  return String(text)
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/[`*_~]/g, "")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^\s*[-+•]\s+/gm, "")
    .replace(/\s+/g, " ")
    .trim();
}

export function stopSpeaking() {
  if (!isSpeechSynthesisSupported()) return;
  try {
    window.speechSynthesis.cancel();
  } catch {
    // Ignore browser speech synthesis cancellation failures.
  }
}

function pickVoiceForLang(voices, lang) {
  if (!Array.isArray(voices) || voices.length === 0) return null;
  const target = lang.toLowerCase();
  const prefix = target.split("-")[0];
  return (
    voices.find((v) => (v.lang || "").toLowerCase() === target) ||
    voices.find((v) => (v.lang || "").toLowerCase().startsWith(`${prefix}-`)) ||
    voices.find((v) => (v.lang || "").toLowerCase() === prefix) ||
    null
  );
}

/**
 * Speak a completed assistant reply aloud via Web Speech Synthesis.
 */
export function speakReply(text, lang = "en-IN") {
  if (!isSpeechSynthesisSupported()) return false;
  const cleaned = formatReplyForSpeech(text);
  if (!cleaned) return false;

  try {
    window.speechSynthesis.cancel();
    const utterance = new window.SpeechSynthesisUtterance(cleaned);
    utterance.lang = lang;
    const voice = pickVoiceForLang(window.speechSynthesis.getVoices(), lang);
    if (voice) {
      utterance.voice = voice;
    }
    window.speechSynthesis.speak(utterance);
    return true;
  } catch {
    return false;
  }
}

function describeSpeechError(code) {
  if (code === "not-allowed" || code === "service-not-allowed") {
    return "Microphone permission denied. Allow mic access or type your message.";
  }
  if (code === "audio-capture") {
    return "No microphone detected. Please check your audio device or type below.";
  }
  if (code === "no-speech") {
    return "No speech detected. Try speaking again or type your message.";
  }
  if (code === "network") {
    return "Speech service network error. Please try again or type your message.";
  }
  return "Voice input could not complete. Please try again or type below.";
}

/**
 * Start single-utterance Web Speech recognition for en-IN or hi-IN.
 */
export function startSpeechRecognition({
  lang = "en-IN",
  onTranscript,
  onError,
  onEnd,
}) {
  const Ctor = getSpeechRecognitionCtor();
  if (!Ctor) {
    onError?.("Voice input is not supported in this browser.");
    onEnd?.();
    return null;
  }

  let ended = false;
  const recognition = new Ctor();
  recognition.lang = lang;
  recognition.interimResults = true;
  recognition.continuous = false;
  recognition.maxAlternatives = 1;

  let finalized = "";

  recognition.onresult = (event) => {
    let interim = "";
    for (let i = event.resultIndex; i < event.results.length; i += 1) {
      const piece = event.results[i]?.[0]?.transcript || "";
      if (event.results[i].isFinal) {
        finalized = `${finalized} ${piece}`.trim();
      } else {
        interim = `${interim} ${piece}`.trim();
      }
    }
    const combined = [finalized, interim].filter(Boolean).join(" ").trim();
    onTranscript?.(combined);
  };

  recognition.onerror = (event) => {
    const code = event?.error || "";
    if (code !== "aborted") {
      onError?.(describeSpeechError(code));
    }
  };

  recognition.onend = () => {
    if (ended) return;
    ended = true;
    onEnd?.();
  };

  try {
    recognition.start();
  } catch {
    ended = true;
    onError?.("Unable to start microphone input in this browser.");
    onEnd?.();
    return null;
  }

  return {
    stop() {
      try {
        recognition.stop();
      } catch {
        // Ignore stop errors if recognition has already ended.
      }
    },
    abort() {
      try {
        recognition.abort();
      } catch {
        // Ignore abort errors on cleanup.
      }
    },
  };
}
