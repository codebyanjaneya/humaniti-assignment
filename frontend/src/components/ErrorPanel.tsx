import type { ApiErrorBody } from "../types";
import { neutral } from "../util";

const TITLES: Record<string, string> = {
  unreadable_media: "This file can't be read",
  no_audio_stream: "No audio in this recording",
  silent_audio: "The recording is silent",
  no_speech_detected: "No speech was found",
  empty_file: "The file is empty",
  file_not_found: "The file could not be found",
  audio_extraction_failed: "The audio could not be extracted",
  unsupported_file_type: "Unsupported file type",
  file_too_large: "This recording is too large",
  insufficient_transcript: "Not enough speech to rate",
  insufficient_evidence: "Not enough evidence for a rating",
  scorer_not_configured: "Assessment is not available",
  scoring_timeout: "The assessment took too long",
  scoring_failed_after_correction: "The assessment did not produce a valid report",
  scorer_failed: "The assessment engine failed",
  server_busy: "The server is busy",
  network: "Connection problem",
  not_found: "This review has expired",
  upload_failed: "The upload failed",
  transcriber_unavailable: "Cloud transcription is unavailable",
  transcriber_auth_failed: "Cloud transcription is not available",
  transcriber_not_configured: "Cloud transcription is not set up",
  invalid_transcriber: "Unknown transcription option",
  service_not_configured: "This server is not fully set up",
  transcriber_not_available: "Local transcription is not available",
  internal_error: "Something went wrong",
};

interface Props {
  error: ApiErrorBody;
  canRetryScoring: boolean;
  canResubmit: boolean;
  onRetryScoring: () => void;
  onResubmit: () => void;
  onChooseAnother: () => void;
}

export default function ErrorPanel({ error, canRetryScoring, canResubmit, onRetryScoring, onResubmit, onChooseAnother }: Props) {
  const title = TITLES[error.code] ?? "The review could not be completed";
  return (
    <div className="error-panel" role="alert">
      <h2>{title}</h2>
      <p>{neutral(error.message)}</p>
      <div className="actions">
        {canRetryScoring && (
          <button className="btn primary" onClick={onRetryScoring}>
            Try the assessment again
          </button>
        )}
        {!canRetryScoring && canResubmit && error.retryable && (
          <button className="btn primary" onClick={onResubmit}>
            Try again
          </button>
        )}
        <button className="btn" onClick={onChooseAnother}>
          Choose a different recording
        </button>
      </div>
      {canRetryScoring && <p className="hint">Your recording does not need to be uploaded again.</p>}
    </div>
  );
}
