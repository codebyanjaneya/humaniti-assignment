import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, getHealth, getReview, retryReview, uploadRecording } from "./api";
import ErrorPanel from "./components/ErrorPanel";
import ReportView from "./components/ReportView";
import StageList, { type Phase } from "./components/StageList";
import type { ApiErrorBody, JobStatus, Report, Transcriber } from "./types";
import { formatSize } from "./util";

const POLL_MS = 1000;
const MAX_POLL_FAILURES = 5;
const RUNNING: Phase[] = ["uploading", "queued", "transcribing", "assessing"];

export default function App() {
  const [file, setFile] = useState<File | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [uploadFraction, setUploadFraction] = useState(0);
  const [stageSeconds, setStageSeconds] = useState<JobStatus["stage_seconds"]>({});
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<ApiErrorBody | null>(null);
  const [canRetryScoring, setCanRetryScoring] = useState(false);
  const [failedAt, setFailedAt] = useState<"uploading" | "transcribing" | "assessing" | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [pollTick, setPollTick] = useState(0); // bump to (re)start polling for the current job
  const [scoringConfigured, setScoringConfigured] = useState<boolean | null>(null);
  const [cloud, setCloud] = useState({ enabled: false, available: false });
  const [cfg, setCfg] = useState<{ loaded: boolean; cloudOnly: boolean; ready: boolean; missing: string[] }>({ loaded: false, cloudOnly: false, ready: true, missing: [] });
  const [maxUploadMb, setMaxUploadMb] = useState<number | null>(null);
  const [transcriber, setTranscriber] = useState<Transcriber>("whisper");
  const [usedTranscription, setUsedTranscription] = useState<string | null>(null);

  const busy = useRef(false); // synchronous guard against double submits
  const videoRef = useRef<HTMLVideoElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const running = RUNNING.includes(phase);

  useEffect(() => {
    getHealth().then((h) => {
      setScoringConfigured(h ? h.scoring_configured : null);
      setCloud({ enabled: !!h?.deepgram_enabled, available: !!h?.deepgram_available });
      setMaxUploadMb(h?.max_upload_mb ?? null);
      setCfg({ loaded: true, cloudOnly: !!h?.cloud_only, ready: h ? h.ready !== false : true, missing: h?.missing ?? [] });
    });
  }, []);

  useEffect(() => () => { if (previewUrl) URL.revokeObjectURL(previewUrl); }, [previewUrl]);

  const reset = () => {
    setReport(null);
    setError(null);
    setCanRetryScoring(false);
    setFailedAt(null);
    setStageSeconds({});
    setUploadFraction(0);
    setJobId(null);
    setUsedTranscription(null);
  };

  const onPick = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (busy.current) return;
    const f = e.target.files?.[0] ?? null;
    reset();
    setPhase("idle");
    setFile(f);
    setPreviewUrl(f ? URL.createObjectURL(f) : null);
    e.target.value = ""; // allow choosing the same file again after an error
  };

  const fail = useCallback((err: ApiErrorBody, at: "uploading" | "transcribing" | "assessing", canRetry = false) => {
    setError(err);
    setFailedAt(at);
    setCanRetryScoring(canRetry);
    setPhase("error");
    busy.current = false;
  }, []);

  const submit = async () => {
    if (busy.current || !file) return;
    busy.current = true;
    reset();
    setPhase("uploading");
    try {
      const id = await uploadRecording(file, cfg.cloudOnly ? "deepgram" : transcriber, setUploadFraction);
      setUploadFraction(1);
      setJobId(id);
      setPhase("queued");
      setPollTick((t) => t + 1);
    } catch (e) {
      const body = e instanceof ApiError ? e.body : { code: "network", message: "Could not upload the recording.", retryable: true };
      fail(body, "uploading");
    }
  };

  // Poll the background job. Stops on done / error; tolerates a few failed polls.
  useEffect(() => {
    if (!jobId || pollTick === 0) return;
    let stopped = false;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const st = await getReview(jobId);
        failures = 0;
        if (stopped) return;
        setStageSeconds(st.stage_seconds);
        if (st.transcription) setUsedTranscription(`${st.transcription.model ?? st.transcription.provider}${st.transcription.device === "cloud" ? " (cloud)" : " (local)"}`);
        if (st.state === "done" && st.report) {
          setReport(st.report);
          setPhase("done");
          busy.current = false;
          return;
        }
        if (st.state === "error" && st.error) {
          fail(st.error, st.stage_seconds.assessing !== undefined ? "assessing" : "transcribing", !!st.can_retry);
          return;
        }
        setPhase(st.state === "queued" ? "queued" : st.state === "assessing" ? "assessing" : "transcribing");
      } catch (e) {
        if (stopped) return;
        failures += 1;
        if (e instanceof ApiError && e.body.code === "not_found") {
          fail(e.body, "transcribing");
          return;
        }
        if (failures >= MAX_POLL_FAILURES) {
          fail({ code: "network", message: "Lost connection to the server while the review was running. Your review may still be in progress.", retryable: true }, "transcribing");
          return;
        }
      }
      timer = setTimeout(tick, POLL_MS);
    };
    tick();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [jobId, pollTick, fail]);

  const retryScoring = async () => {
    if (!jobId || busy.current) return;
    busy.current = true;
    setError(null);
    setCanRetryScoring(false);
    setFailedAt(null);
    setPhase("assessing");
    try {
      await retryReview(jobId);
      setPollTick((t) => t + 1);
    } catch (e) {
      fail(e instanceof ApiError ? e.body : { code: "network", message: "Could not reach the server.", retryable: true }, "assessing");
    }
  };

  const resubmit = () => {
    // After a lost connection the job may still be running: resume watching it instead of uploading again.
    if (error?.code === "network" && jobId) {
      busy.current = true;
      setError(null);
      setFailedAt(null);
      setPhase("transcribing");
      setPollTick((t) => t + 1);
      return;
    }
    void submit();
  };

  const chooseAnother = () => inputRef.current?.click();

  const seek = (t: number) => {
    const v = videoRef.current;
    if (!v) return;
    v.currentTime = t;
    v.scrollIntoView({ block: "nearest", behavior: "smooth" });
  };

  return (
    <div className="page">
      <header className="top">
        <h1>Class recording review</h1>
        <p>Upload an online class recording to get a Poor, Average, Good or Excellent rating with evidence you can check.</p>
      </header>

      <p className="speech-note" role="note">
        <strong>Speech evidence only.</strong> The assessment uses what is said in the recording. It does not assess camera, lighting,
        background or tone, and it cannot tell who is speaking.
      </p>

      {!cfg.cloudOnly && scoringConfigured === false && (
        <p className="notice" role="status">
          Scoring is not configured on this server yet, so assessments will stop after transcription.
        </p>
      )}

      {!cfg.ready && (
        <p className="error-panel" role="alert" data-testid="not-ready">
          <strong>This server is not fully set up.</strong> {cfg.missing.join(" and ")} {cfg.missing.length > 1 ? "are" : "is"} not configured. Please contact the administrator.
        </p>
      )}

      <main className="layout">
        <section className="panel" aria-label="Recording">
          <div className="picker card">
            <input ref={inputRef} id="file" type="file" accept="video/*,audio/*,.mkv,.mov" onChange={onPick} disabled={running} className="visually-hidden" />
            <label htmlFor="file" className={`btn ${running ? "disabled" : ""}`} aria-disabled={running}>
              {file ? "Choose a different recording" : "Choose a recording"}
            </label>
            {maxUploadMb !== null && <p className="hint" data-testid="max-size">Maximum file size: {maxUploadMb} MB.</p>}
            <p className="filename" data-testid="filename">
              {file ? (
                <>
                  <span className="name">{file.name}</span> <span className="size">{formatSize(file.size)}</span>
                </>
              ) : (
                "No recording selected"
              )}
            </p>
            {cfg.cloudOnly ? (
              <p className="transcriber-fixed" data-testid="cloud-only-note">
                <span className="label">Transcription</span>
                <strong>Deepgram (cloud).</strong> <span className="hint">The recording's audio is sent to Deepgram for transcription.</span>
              </p>
            ) : (
            <fieldset className="transcriber" disabled={running}>
              <legend className="label">Transcription</legend>
              <label className="radio">
                <input type="radio" name="transcriber" value="whisper" checked={transcriber === "whisper"} onChange={() => setTranscriber("whisper")} />
                <span>
                  <strong>Local (faster-whisper)</strong>
                  <span className="hint">The audio stays on this server.</span>
                </span>
              </label>
              <label className={`radio ${cloud.available ? "" : "off"}`}>
                <input type="radio" name="transcriber" value="deepgram" checked={transcriber === "deepgram"} disabled={!cloud.available} onChange={() => setTranscriber("deepgram")} />
                <span>
                  <strong>Deepgram (cloud)</strong>
                  <span className="hint">{cloud.available
                      ? "Faster. The recording's audio is sent to Deepgram."
                      : cloud.enabled
                        ? "Not configured on this server."
                        : "Turned off on this server."}</span>
                </span>
              </label>
            </fieldset>
            )}
            <button className="btn primary assess" onClick={submit} disabled={!file || running || !cfg.loaded || !cfg.ready}>
              {running ? "Assessing…" : "Assess"}
            </button>
          </div>

          {previewUrl && (
            <div className="card preview">
              <p className="label">Local preview (never uploaded anywhere except for the review)</p>
              <video ref={videoRef} src={previewUrl} controls preload="metadata" data-testid="preview" />
            </div>
          )}

          {(running || phase === "error" || phase === "done") && (
            <div className="card" aria-live="polite">
              <StageList phase={phase} uploadFraction={uploadFraction} stageSeconds={stageSeconds} failedAt={failedAt} />
            </div>
          )}
        </section>

        <section className="results" aria-label="Results">
          {phase === "error" && error && (
            <ErrorPanel
              error={error}
              canRetryScoring={canRetryScoring}
              canResubmit={!!file}
              onRetryScoring={retryScoring}
              onResubmit={resubmit}
              onChooseAnother={chooseAnother}
            />
          )}
          {phase === "done" && report && (
            <>
              {usedTranscription && (
                <p className="hint" data-testid="transcribed-with">
                  Transcribed with {usedTranscription}.
                </p>
              )}
              <ReportView report={report} onSeek={seek} />
            </>
          )}
          {phase === "idle" && (
            <div className="card empty">
              <h2>How it works</h2>
              <ol>
                <li>Choose a recording and press Assess.</li>
                <li>The recording is transcribed, then assessed against four provisional criteria.</li>
                <li>Each finding is shown next to the exact transcript excerpt it relies on. Use the time buttons to jump to that moment in the preview.</li>
              </ol>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
