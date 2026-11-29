import type { Ref } from "react";
import type { Citation, Cue, CriterionResult, Observation, Report } from "../types";
import { formatTime } from "../util";

interface Props {
  report: Report;
  onSeek: (seconds: number) => void;
}

function SeekButton({ c, onSeek }: { c: Citation; onSeek: (s: number) => void }) {
  return (
    <button
      type="button"
      className="ts-btn"
      onClick={() => onSeek(c.play_start)}
      aria-label={`Play the preview from ${formatTime(c.start)}, ${c.segment_id}`}
      data-seek={c.play_start}
    >
      ▶ {formatTime(c.start)}–{formatTime(c.end)}
    </button>
  );
}

function CitationRow({ c, onSeek, example }: { c: Citation; onSeek: (s: number) => void; example?: boolean }) {
  return (
    <figure className="citation">
      <figcaption>
        <SeekButton c={c} onSeek={onSeek} />
        <span className="seg-id">{c.segment_id}</span>
        {example && <span className="chip subtle">example, not proof</span>}
      </figcaption>
      <blockquote>{c.excerpt}</blockquote>
    </figure>
  );
}

const KIND_LABEL = { strength: "Strength", concern: "Concern", context: "Context" } as const;

function ObservationItem({ o, onSeek }: { o: Observation; onSeek: (s: number) => void }) {
  return (
    <li className={`obs ${o.kind}`}>
      <div className="obs-note">
        <span className={`chip ${o.kind}`}>{KIND_LABEL[o.kind]}</span>
        {o.element && <span className="chip subtle">{o.element.replace("_", " ")}</span>}
        <p>{o.note}</p>
      </div>
      <div className="obs-evidence">
        <p className="label">Transcript excerpt{o.citations.length > 1 ? "s" : ""}</p>
        {o.citations.map((c) => (
          <CitationRow key={c.segment_id} c={c} onSeek={onSeek} />
        ))}
      </div>
    </li>
  );
}

/** The score badge only; the longer explanations live in the card body so the badge can sit beside the title. */
function ScoreResult({ c }: { c: CriterionResult }) {
  if (c.status === "insufficient_evidence") {
    return (
      <div className="result insufficient" data-testid="insufficient">
        <span className="result-main">Insufficient evidence</span>
      </div>
    );
  }
  const score = c.score ?? 0;
  return (
    <div className={`result scored s${score}`} data-testid="scored">
      <span className="result-main">Score {score} of 3</span>
      <span className="meter" aria-hidden="true">
        {[1, 2, 3].map((n) => (
          <span key={n} className={n <= score ? "pip on" : "pip"} />
        ))}
      </span>
    </div>
  );
}

function CriterionCard({ c, onSeek }: { c: CriterionResult; onSeek: (s: number) => void }) {
  const segmentObs = c.observations.filter((o) => o.scope === "segments");
  const wideObs = c.observations.filter((o) => o.scope === "transcript_wide");
  const insufficient = c.status === "insufficient_evidence";
  const hasEvidence = segmentObs.length + wideObs.length > 0;
  return (
    <article className="card criterion" aria-labelledby={`h-${c.criterion}`}>
      <header>
        <h3 id={`h-${c.criterion}`}>{c.title}</h3>
        <ScoreResult c={c} />
      </header>
      {insufficient && <p className="hint prose">Not scored and not counted in the overall rating. This is not a zero.</p>}
      {!insufficient && c.score === 0 && <p className="hint prose">Zero means the behaviour is absent across the transcript.</p>}

      {segmentObs.length > 0 && (
        <>
          <h4>Observations and their evidence</h4>
          <ul className="obs-list">
            {segmentObs.map((o, i) => (
              <ObservationItem key={i} o={o} onSeek={onSeek} />
            ))}
          </ul>
        </>
      )}
      {wideObs.length > 0 && (
        <section className="wide" aria-label="Transcript-wide findings">
          <h4>Transcript-wide findings</h4>
          {wideObs.map((o, i) => (
            <div key={i} className="obs wide-obs">
              <span className="chip wide">Transcript-wide</span>
              <p>{o.note}</p>
              <p className="hint">{o.scope_label}</p>
              {o.citations.map((cit) => (
                <CitationRow key={cit.segment_id} c={cit} onSeek={onSeek} example />
              ))}
            </div>
          ))}
        </section>
      )}

      {/* A native details element: keyboard operable (Tab, then Enter or Space) with no script. Open by default only
          when there is no evidence to show, so the explanation is not hidden when it is all there is. */}
      <details className="why" open={!hasEvidence}>
        <summary>{insufficient ? "Why it could not be assessed" : "Why this score"}</summary>
        {!insufficient && c.anchor && (
          <p className="anchor prose">
            <span className="label">What this score means</span> {c.anchor}
          </p>
        )}
        {insufficient && c.evidence_gap && (
          <p className="anchor prose">
            <span className="label">Why it could not be assessed</span> {c.evidence_gap}
          </p>
        )}
        <p className="rationale prose">
          <span className="label">Scoring model's reasoning</span> {c.rationale}
        </p>
      </details>
    </article>
  );
}

/** Full-width band: rating, summary and the one speech-only scope note. The inner box aligns with the page content. */
function SamplingNotice({ sampling, onSeek }: { sampling: NonNullable<Report["sampling"]>; onSeek?: (s: number) => void }) {
  const ranges = sampling.reviewed_ranges ?? [];
  const pct = sampling.reviewed_fraction != null ? Math.round(sampling.reviewed_fraction * 100) : null;
  return (
    <div className="sampling-note" role="note" data-testid="sampling-note">
      <p>
        <strong>Scored from parts of this recording.</strong> To fit the scoring service's limit, only{" "}
        {formatTime(sampling.reviewed_seconds ?? 0)} of {formatTime(sampling.total_seconds ?? 0)}
        {pct !== null ? ` (${pct}%)` : ""} was reviewed, in {ranges.length} part{ranges.length === 1 ? "" : "s"}. Every observation cites one of
        these parts; nothing outside them was assessed, so the rating describes the reviewed parts only. Times below are positions in the full recording.
      </p>
      <p className="sampling-ranges">
        {ranges.map((r) => (
          <button key={r.start} type="button" className="ts-btn" onClick={() => onSeek?.(r.start)} data-seek={r.start} aria-label={`Play the preview from ${formatTime(r.start)}`}>
            ▶ {formatTime(r.start)}–{formatTime(r.end)}
          </button>
        ))}
      </p>
    </div>
  );
}

export function RatingBand({ report, transcribedWith, bandRef, onSeek }: { report: Report; transcribedWith: string | null; bandRef?: Ref<HTMLElement>; onSeek?: (s: number) => void }) {
  const scored = report.criteria.filter((c) => c.status === "scored").length;
  return (
    <section ref={bandRef} tabIndex={-1} className={`band band-rating r-${report.rating.toLowerCase()}`} aria-label="Overall rating" data-testid="rating-band">
      <div className="inner rating-grid">
        <div className="rating-head">
          <p className="label">Overall rating</p>
          <p className="rating-word" data-testid="rating">
            {report.rating}
          </p>
          <p className="rating-sub">
            {report.dimensions
              ? `Weighted mean of ${report.dimensions.filter((d) => d.level != null).length} dimensions: ${report.mean_score.toFixed(2)} out of 3${report.gates && report.gates.length > 0 ? ", then limited by a fixed rule (see how the rating was reached)" : ""}`
              : `Mean of ${scored} scored ${scored === 1 ? "criterion" : "criteria"}: ${report.mean_score.toFixed(2)} out of 3`}
            {scored < report.criteria.length && ` (${report.criteria.length - scored} had insufficient evidence and are left out)`}
          </p>
          {report.sampling?.sampled ? (
            <p className="coverage-flag" data-testid="coverage-flag">
              Rating based on sampled portions of the recording, not the whole class
              {report.sampling.reviewed_fraction != null ? ` (${Math.round(report.sampling.reviewed_fraction * 100)}% reviewed)` : ""}.
            </p>
          ) : (
            report.sampling && <p className="hint" data-testid="coverage-flag">Reviewed the whole recording.</p>
          )}
          {report.provisional && <p className="hint">Provisional rubric ({report.rubric_version}); rating thresholds are provisional.</p>}
        </div>
        <div className="rating-body">
          <p className="summary prose">
            <span className="label">Summary written by the scoring model</span> {report.summary}
          </p>
          {report.sampling?.sampled && <SamplingNotice sampling={report.sampling} onSeek={onSeek} />}
          <p className="speech-note" role="note">
            <strong>Speech evidence only.</strong> This assessment is based on what is said in the recording. It does not assess camera,
            lighting, background or tone, and it cannot tell who is speaking.
          </p>
          {report.confidence && (
            <div className={`confidence conf-${report.confidence.level}`} data-testid="confidence">
              <p>
                <strong>Confidence in this band: {report.confidence.level === "low" ? "low" : "moderate"}.</strong>{" "}
                {report.confidence.reasons.length > 0 ? `Lowered because ${report.confidence.reasons.join("; ")}.` : "No specific reason to lower it was found, but it is never rated high."}
              </p>
              <ul>
                {report.confidence.limits.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </div>
          )}
          {transcribedWith && (
            <p className="hint" data-testid="transcribed-with">
              Transcribed with {transcribedWith}.
            </p>
          )}
        </div>
      </div>
    </section>
  );
}

function HowCard({ report, onSeek }: { report: Report; onSeek: (s: number) => void }) {
  const dims = report.dimensions ?? [];
  const src = { model: "model, checked against cited text", measured: "measured from timing", cue: "keyword cues" } as const;
  const top = report.talk_stretch?.longest[0];
  return (
    <section className="card" aria-label="How the rating was reached" data-testid="how-rating">
      <h3>How the rating was reached</h3>
      <p className="hint">A fixed rule combines these levels (0 to 3). The scoring model does not choose the band, and the same inputs always give the same band.</p>
      <ul>
        {dims.map((d) => (
          <li key={d.key}>
            <strong>{d.title}</strong>: {d.level == null ? "not scored (not enough evidence)" : `level ${d.level} of 3`} <span className="hint">({src[d.source]}{d.weight !== 1 ? `, half weight` : ""})</span>
          </li>
        ))}
      </ul>
      {top && (
        <p>
          Longest stretch of continuous lecture-style talk: about {Math.round(top.seconds)} seconds{" "}
          <button type="button" className="ts-btn" onClick={() => onSeek(top.start)} data-seek={top.start}>
            ▶ {formatTime(top.start)}
          </button>
        </p>
      )}
      {report.gates && report.gates.length > 0 && (
        <>
          <h4>Rules that limited the band</h4>
          <ul>
            {report.gates.map((g) => (
              <li key={g}>{g}</li>
            ))}
          </ul>
        </>
      )}
      {report.repeat_of_earlier_review && (
        <p className="hint">The same transcript was already reviewed in this server session, so the earlier report is shown again.</p>
      )}
      <p className="hint">{report.talk_stretch?.note}</p>
    </section>
  );
}

function ConditionsCard({ c, onSeek }: { c: NonNullable<Report["recording_conditions"]>; onSeek: (s: number) => void }) {
  return (
    <details className="card extras" data-testid="conditions" open>
      <summary>Recording conditions (not used in the rating)</summary>
      <ul>
        {c.speech_share != null && <li>Speech fills about {Math.round(c.speech_share * 100)}% of the recording.</li>}
        <li>
          {c.long_silences.count === 0
            ? `No silence of ${c.long_silences.threshold_s} seconds or longer between spoken parts.`
            : `${c.long_silences.count} silences of ${c.long_silences.threshold_s} seconds or longer (longest ${Math.round(c.long_silences.longest_s)} s). A silence may be learners working.`}{" "}
          {c.long_silences.listed.map((g) => (
            <button key={g.start} type="button" className="ts-btn" onClick={() => onSeek(g.start)} data-seek={g.start}>
              ▶ {formatTime(g.start)}
            </button>
          ))}
        </li>
        <li>{c.overlaps.count === 0 ? "No overlapping speech was found." : `${c.overlaps.count} places where speech overlaps, which may be interruptions or simultaneous answers.`}</li>
        {c.speech_rate && (
          <li>
            Speech pace: about {c.speech_rate.median_wpm} words per minute (median); {Math.round(c.speech_rate.share_fast * 100)}% of longer turns were clearly fast and{" "}
            {Math.round(c.speech_rate.share_slow * 100)}% clearly slow.
          </li>
        )}
        {c.recognition && (
          <li>
            Speech recognition confidence averaged {Math.round(c.recognition.mean_confidence * 100)}%; {Math.round(c.recognition.low_confidence_share * 100)}% of turns were low-confidence, so those may be mis-transcribed or hard to hear.
          </li>
        )}
        {c.background && (
          <li>
            Background level: {c.background.label} (speech about {c.background.margin_db} dB above the quiet between turns).
          </li>
        )}
      </ul>
      <p className="hint">{c.note}</p>
    </details>
  );
}

function CuesCard({ cues, onSeek }: { cues: NonNullable<Report["speech_cues"]>; onSeek: (s: number) => void }) {
  const entries = Object.entries(cues).filter(([, v]) => typeof v !== "string") as [string, Cue][];
  return (
    <details className="card extras" data-testid="speech-cues">
      <summary>Spoken cues found (context only)</summary>
      <ul>
        {entries.map(([k, v]) => (
          <li key={k}>
            {v.label}: {v.found ? "found " : "not found"}
            {v.found && v.start != null && (
              <button type="button" className="ts-btn" onClick={() => onSeek(v.start as number)} data-seek={v.start}>
                ▶ {formatTime(v.start)}
              </button>
            )}
          </li>
        ))}
      </ul>
      <p className="hint">{String(cues.note ?? "")}</p>
    </details>
  );
}

export default function ReportView({ report, onSeek }: Props) {
  return (
    <section className="report" aria-label="Assessment by criterion">
      {report.criteria.map((c) => (
        <CriterionCard key={c.criterion} c={c} onSeek={onSeek} />
      ))}

      {report.dimensions && <HowCard report={report} onSeek={onSeek} />}

      {report.next_steps && report.next_steps.length > 0 && (
        <section className="card" aria-label="What would raise each score" data-testid="next-steps">
          <h3>What would raise each score</h3>
          <ul>
            {report.next_steps.map((n) => (
              <li key={n.criterion}>
                <strong>{n.title}</strong> (now {n.current_score} of 3): to reach {n.next_score}, {n.to_reach_next.charAt(0).toLowerCase() + n.to_reach_next.slice(1)}
              </li>
            ))}
          </ul>
        </section>
      )}

      {report.recording_conditions && <ConditionsCard c={report.recording_conditions} onSeek={onSeek} />}
      {report.speech_cues && <CuesCard cues={report.speech_cues} onSeek={onSeek} />}

      <details className="card extras">
        <summary>Context and review notes</summary>
        <h4>Silence gaps (context only)</h4>
        {report.context_signals.pauses.length === 0 ? (
          <p>No silence of two seconds or longer was found between spoken segments.</p>
        ) : (
          <ul>
            {report.context_signals.pauses.map((p) => (
              <li key={p.after_segment}>
                <button type="button" className="ts-btn" onClick={() => onSeek(p.start)} data-seek={p.start}>
                  ▶ {formatTime(p.start)}
                </button>{" "}
                about {Math.round(p.seconds)} seconds of silence between {p.after_segment} and {p.before_segment}. The cause is
                unknown, and it is not used in any score.
              </li>
            ))}
          </ul>
        )}
        <h4>Not assessed</h4>
        <ul>
          {report.scope_notes.not_assessed.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
        <h4>Shown for context only, never decisive on their own</h4>
        <ul>
          {report.scope_notes.context_only_signals.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
        {report.warnings.length > 0 && (
          <>
            <h4>Review notes</h4>
            <ul>
              {report.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </>
        )}
        {report.scoring?.corrected && (
          <p className="hint">The first scoring attempt failed validation, so a single corrected attempt was used.</p>
        )}
      </details>
    </section>
  );
}
