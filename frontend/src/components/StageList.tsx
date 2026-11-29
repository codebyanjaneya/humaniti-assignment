export type Phase = "idle" | "uploading" | "queued" | "transcribing" | "assessing" | "done" | "error";

interface Props {
  phase: Phase;
  uploadFraction: number;
  stageSeconds: Partial<Record<"transcribing" | "assessing", number>>;
  failedAt: "uploading" | "transcribing" | "assessing" | null;
}

const ORDER = ["uploading", "transcribing", "assessing"] as const;
const LABEL = { uploading: "Uploading", transcribing: "AI-powered transcription", assessing: "AI assessment" } as const;

export default function StageList({ phase, uploadFraction, stageSeconds, failedAt }: Props) {
  const current = phase === "queued" ? "transcribing" : phase;
  const idx = ORDER.indexOf(current as (typeof ORDER)[number]);
  return (
    <ol className="stages" aria-label="Processing stages">
      {ORDER.map((s, i) => {
        let status: "done" | "active" | "pending" | "failed" = "pending";
        if (failedAt === s) status = "failed";
        else if (phase === "done" || (idx > i && idx !== -1) || (failedAt && ORDER.indexOf(failedAt) > i)) status = "done";
        else if (idx === i) status = "active";
        let detail = "";
        if (s === "uploading" && status === "active") detail = `${Math.round(uploadFraction * 100)}%`;
        if (s === "transcribing" && phase === "queued") detail = "waiting for a free slot";
        else if (s !== "uploading" && (status === "active" || status === "done" || status === "failed")) {
          const secs = stageSeconds[s];
          if (secs !== undefined) detail = `${secs.toFixed(0)} s`;
        }
        return (
          <li key={s} className={`stage ${status}`} aria-current={status === "active" ? "step" : undefined}>
            <span className="stage-dot" aria-hidden="true">
              {status === "done" ? "✓" : status === "failed" ? "!" : i + 1}
            </span>
            <span className="stage-name">{LABEL[s]}</span>
            <span className="stage-detail">{detail}</span>
            <span className="visually-hidden">
              {status === "done" ? " complete" : status === "active" ? " in progress" : status === "failed" ? " failed" : " not started"}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
