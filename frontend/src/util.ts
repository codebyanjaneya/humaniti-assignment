export function formatTime(seconds: number): string {
  const s = Math.max(0, seconds);
  const m = Math.floor(s / 60);
  const r = Math.floor(s % 60);
  return `${m}:${String(r).padStart(2, "0")}`;
}

export function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** Display-only: product wording instead of provider, model and key names that can appear in server messages. */
export function neutral(text: string): string {
  return text
    .replace(/\bDEEPGRAM_API_KEY\b/g, "the transcription service key")
    .replace(/\b(ANTHROPIC|GROQ)_API_KEY\b/g, "the assessment engine key")
    .replace(/\bdeepgram\/nova-3\b/gi, "AI-powered transcription")
    .replace(/\bDeepgram\b/gi, "the transcription service")
    .replace(/\b(Anthropic|Claude|Groq|Sonnet|Opus|gpt-oss[\w-]*)\b[\w.-]*/gi, "the assessment engine")
    .replace(/\s*\((?:Authentication|Rate|Api|API|Permission|InternalServer)\w*Error\)/g, "");
}
