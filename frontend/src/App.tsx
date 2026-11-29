import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, getHealth, getReview, retryReview, uploadRecording } from "./api";
import ErrorPanel from "./components/ErrorPanel";
import ReportView, { RatingBand } from "./components/ReportView";
import StageList, { type Phase } from "./components/StageList";
import type { ApiErrorBody, JobStatus, Report, Transcriber } from "./types";
import { neutral, formatSize } from "./util";

const POLL_MS = 1000;
const MAX_POLL_FAILURES = 5;
const RUNNING: Phase[] = ["uploading", "queued", "transcribing", "assessing"];

/** True in the single-column layout (under 900 px), where the long page buries the result on a phone. */
const NARROW = "(max-width: 899px)";
function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => typeof matchMedia === "function" && matchMedia(NARROW).matches);
  useEffect(() => {
    const m = matchMedia(NARROW);
    const on = () => setNarrow(m.matches);
    on();
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return narrow;
}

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

  const [previewOpen, setPreviewOpen] = useState(false); // the preview fold, used only in the compact (phone) result view
  const narrow = useNarrow();

  const busy = useRef(false); // synchronous guard against double submits
  const videoRef = useRef<HTMLVideoElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const bandRef = useRef<HTMLElement>(null);
  const running = RUNNING.includes(phase);
  // Compact result view: single-column layout with a finished report. The upload controls shrink to a filename row,
  // the rating comes first and the preview sits just below it.
  const compact = narrow && phase === "done" && !!report;
  const narrowRef = useRef(narrow);
  narrowRef.current = narrow;

  // Once the assessment finishes on a phone, bring the rating into view (and move focus there for keyboard and
  // screen reader users). Only when the phase changes, so rotating the phone later does not jump the page.
  useEffect(() => {
    if (phase !== "done" || !narrowRef.current) return;
    const el = bandRef.current;
    if (!el) return;
    const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ block: "start", behavior: reduce ? "auto" : "smooth" });
    el.focus({ preventScroll: true });
  }, [phase]);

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
    setPreviewOpen(false);
  };

  const onPick = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (busy.current) return;
    const f = e.target.files?.[0] ?? null;
    reset();
    setPhase("idle");
    setFile(f);
    setPreviewUrl(f ? URL.createObjectURL(f) : null);
    e.target.value = ""; // allow choosing the same file again after an error
    if (narrowRef.current) window.scrollTo({ top: 0 });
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
        if (st.transcription) setUsedTranscription(st.transcription.device === "cloud" ? "AI-powered cloud transcription" : "local transcription");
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
    // In the compact view the preview may be folded: open it first. The video element stays mounted (and keeps loading
    // its metadata) while folded, so the first tap works; if metadata has not arrived yet, seek as soon as it does.
    if (compact && !previewOpen) setPreviewOpen(true);
    const v = videoRef.current;
    if (!v) return;
    const apply = () => {
      v.currentTime = t;
    };
    if (v.readyState >= 1) apply();
    else v.addEventListener("loadedmetadata", apply, { once: true });
    requestAnimationFrame(() => v.scrollIntoView({ block: "nearest", behavior: "smooth" }));
  };

  const picker = (label: string, cls = "btn") => (
    <>
      <input ref={inputRef} id="file" type="file" accept="video/*,audio/*,.mkv,.mov" onChange={onPick} disabled={running} className="visually-hidden" />
      <label htmlFor="file" className={`${cls} ${running ? "disabled" : ""}`} aria-disabled={running}>
        {label}
      </label>
    </>
  );

  const previewVideo = previewUrl && <video ref={videoRef} src={previewUrl} controls preload="metadata" data-testid="preview" />;
  const done = phase === "done" && !!report;

  return (
    <div className="app">
      <header className="topbar">
        <div className="inner nav">
          <span className="brand">
            <span className="brand-mark" aria-hidden="true" />
            <span className="brand-name">Class Review</span>
          </span>
          <span className="nav-note">Speech-based assessment · provisional</span>
        </div>
      </header>
      <section className="hero" aria-label="Introduction">
        <div className="inner">
          <h1>Recognise a great class</h1>
          <p>Upload an online class recording to get a Poor, Average, Good or Excellent rating with evidence you can check.</p>
          <ul className="legend" aria-label="The four possible ratings">
            <li className="pill p-poor">Poor</li>
            <li className="pill p-average">Average</li>
            <li className="pill p-good">Good</li>
            <li className="pill p-excellent">Excellent</li>
          </ul>
        </div>
      </section>

      {compact && file && (
        <div className="inner file-row-wrap">
          <div className="card file-row" data-testid="file-row">
            <p className="filename" data-testid="filename">
              <span className="name">{file.name}</span> <span className="size">{formatSize(file.size)}</span>
            </p>
            {picker("Choose another recording")}
          </div>
        </div>
      )}

      {done && report && <RatingBand report={report} transcribedWith={usedTranscription} bandRef={bandRef} onSeek={seek} />}

      {compact && previewUrl && (
        <div className="preview-dock">
          <div className="inner">
            <details className="card preview fold" open={previewOpen} onToggle={(e) => setPreviewOpen(e.currentTarget.open)}>
              <summary>
                Local preview <span className="hint">(never uploaded anywhere except for the review)</span>
              </summary>
              {previewVideo}
            </details>
          </div>
        </div>
      )}

      <div className="inner page">
        {!done && (
          <p className="speech-note" role="note">
            <strong>Speech evidence only.</strong> The assessment uses what is said in the recording. It does not assess camera, lighting,
            background or tone, and it cannot tell who is speaking.
          </p>
        )}

        {!cfg.cloudOnly && scoringConfigured === false && (
          <p className="notice" role="status">
            Scoring is not configured on this server yet, so assessments will stop after transcription.
          </p>
        )}

        {!cfg.ready && (
          <p className="error-panel" role="alert" data-testid="not-ready">
            <strong>This server is not fully set up.</strong> {neutral(cfg.missing.join(" and "))} {cfg.missing.length > 1 ? "are" : "is"} not configured. Please contact the administrator.
          </p>
        )}

        <main className={`layout ${phase === "idle" ? "layout-idle" : ""}`}>
          {!compact && (
            <section className="panel" aria-label="Recording">
              <div className="picker card">
                {picker(file ? "Choose a different recording" : "Choose a recording")}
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
                    <strong>AI-powered transcription.</strong> <span className="hint">The recording's audio is sent to a cloud transcription service.</span>
                  </p>
                ) : (
                <fieldset className="transcriber" disabled={running}>
                  <legend className="label">Transcription</legend>
                  <label className="radio">
                    <input type="radio" name="transcriber" value="whisper" checked={transcriber === "whisper"} onChange={() => setTranscriber("whisper")} />
                    <span>
                      <strong>Local transcription</strong>
                      <span className="hint">The audio stays on this server.</span>
                    </span>
                  </label>
                  <label className={`radio ${cloud.available ? "" : "off"}`}>
                    <input type="radio" name="transcriber" value="deepgram" checked={transcriber === "deepgram"} disabled={!cloud.available} onChange={() => setTranscriber("deepgram")} />
                    <span>
                      <strong>AI-powered cloud transcription</strong>
                      <span className="hint">{cloud.available
                          ? "Faster. The recording's audio is sent to a cloud transcription service."
                          : cloud.enabled
                            ? "Not configured on this server."
                            : "Turned off on this server."}</span>
                    </span>
                  </label>
                </fieldset>
                )}
                <button className="btn primary assess" onClick={submit} disabled={!file || running || !cfg.loaded || !cfg.ready}>
                  {running ? "Analysing…" : "Assess"}
                </button>
              </div>

              {previewUrl && (
                <div className="card preview">
                  <p className="label">Local preview (never uploaded anywhere except for the review)</p>
                  {previewVideo}
                </div>
              )}

              {(running || phase === "error" || phase === "done") && (
                <div className="card" aria-live="polite">
                  {phase !== "error" && <p className="stage-title" data-testid="stage-title">{running ? "Analysing your class recording…" : "Assessment complete"}</p>}
                  <StageList phase={phase} uploadFraction={uploadFraction} stageSeconds={stageSeconds} failedAt={failedAt} />
                </div>
              )}
            </section>
          )}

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
            {done && report && (
              <>
                <ReportView report={report} onSeek={seek} />
                {compact && (
                  <details className="card extras">
                    <summary>Processing steps and timings</summary>
                    <StageList phase={phase} uploadFraction={uploadFraction} stageSeconds={stageSeconds} failedAt={failedAt} />
                  </details>
                )}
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
    </div>
  );
}
