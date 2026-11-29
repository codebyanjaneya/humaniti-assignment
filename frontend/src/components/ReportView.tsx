import type { Ref } from "react";
import type { Citation, CriterionResult, Observation, Report } from "../types";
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
            Mean of {scored} scored {scored === 1 ? "criterion" : "criteria"}: {report.mean_score.toFixed(2)} out of 3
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

export default function ReportView({ report, onSeek }: Props) {
  return (
    <section className="report" aria-label="Assessment by criterion">
      {report.criteria.map((c) => (
        <CriterionCard key={c.criterion} c={c} onSeek={onSeek} />
      ))}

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
