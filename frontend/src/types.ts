export interface Citation {
  segment_id: string;
  start: number;
  end: number;
  play_start: number;
  play_end: number;
  excerpt: string;
}

export interface Observation {
  criterion: string;
  kind: "strength" | "concern" | "context";
  scope: "segments" | "transcript_wide";
  element: "opening" | "development" | "closure" | "next_steps" | null;
  note: string;
  scope_label: string | null;
  role_wording: string[];
  citations: Citation[];
}

export interface CriterionResult {
  criterion: string;
  title: string;
  status: "scored" | "insufficient_evidence";
  score: number | null;
  anchor: string | null;
  rationale: string;
  evidence_gap: string | null;
  observations: Observation[];
}

export interface Pause {
  after_segment: string;
  before_segment: string;
  start: number;
  end: number;
  seconds: number;
}

export interface Sampling {
  sampled: boolean;
  reviewed_ranges?: { start: number; end: number; segments: number }[];
  reviewed_seconds?: number;
  total_seconds?: number;
  reviewed_fraction?: number | null;
  reviewed_segments?: number;
  total_segments?: number;
}

export interface Report {
  ok: true;
  provisional: boolean;
  rubric_version: string;
  rating: "Poor" | "Average" | "Good" | "Excellent";
  mean_score: number;
  summary: string;
  criteria: CriterionResult[];
  warnings: string[];
  scope_notes: { not_assessed: string[]; context_only_signals: string[] };
  context_signals: { pauses: Pause[]; segments: number; speech_seconds: number; note: string };
  scoring?: { calls: number; corrected: boolean };
  sampling?: Sampling;
}

export interface ApiErrorBody {
  code: string;
  message: string;
  retryable: boolean;
  kind?: "input" | "scoring" | "service" | "server";
}

export type Transcriber = "whisper" | "deepgram";

export type ServerState = "queued" | "transcribing" | "assessing" | "done" | "error";

export interface JobStatus {
  id: string;
  state: ServerState;
  elapsed_s: number;
  stage_seconds: Partial<Record<"transcribing" | "assessing", number>>;
  transcriber?: Transcriber;
  transcription?: { provider: string; model: string | null; device: string | null };
  report?: Report;
  error?: ApiErrorBody;
  can_retry?: boolean;
}
