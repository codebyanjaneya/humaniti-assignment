import type { ApiErrorBody, JobStatus, Transcriber } from "./types";

export class ApiError extends Error {
  body: ApiErrorBody;
  status: number;
  constructor(body: ApiErrorBody, status: number) {
    super(body.message);
    this.body = body;
    this.status = status;
  }
}

/** Base URL of the API when the frontend is hosted separately (set VITE_API_BASE at build time). Empty = same origin. */
const API = ((import.meta.env.VITE_API_BASE as string | undefined) ?? "").replace(/\/+$/, "");

const NETWORK: ApiErrorBody = {
  code: "network",
  message: "Could not reach the server. Check your connection and try again.",
  retryable: true,
};

function parseError(text: string, status: number): ApiError {
  try {
    const j = JSON.parse(text);
    if (j?.error?.message) return new ApiError(j.error as ApiErrorBody, status);
  } catch {
    /* fall through */
  }
  return new ApiError(
    { code: "server_error", message: "The server returned an unexpected response. Please try again.", retryable: true },
    status,
  );
}

/** Upload with real progress (fetch cannot report upload progress). Resolves with the job id. */
export function uploadRecording(file: File, transcriber: Transcriber, onProgress: (fraction: number) => void): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API}/api/reviews`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      if (xhr.status === 202) {
        try {
          resolve(JSON.parse(xhr.responseText).id as string);
          return;
        } catch {
          /* fall through */
        }
      }
      reject(parseError(xhr.responseText, xhr.status));
    };
    xhr.onerror = () => reject(new ApiError(NETWORK, 0));
    xhr.onabort = () => reject(new ApiError(NETWORK, 0));
    const form = new FormData();
    form.append("file", file);
    form.append("transcriber", transcriber);
    xhr.send(form);
  });
}

async function json<T>(res: Response): Promise<T> {
  const text = await res.text();
  if (!res.ok) throw parseError(text, res.status);
  return JSON.parse(text) as T;
}

export async function getReview(id: string): Promise<JobStatus> {
  try {
    return await json<JobStatus>(await fetch(`${API}/api/reviews/${id}`));
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(NETWORK, 0);
  }
}

export async function retryReview(id: string): Promise<void> {
  try {
    await json<{ id: string }>(await fetch(`${API}/api/reviews/${id}/retry`, { method: "POST" }));
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(NETWORK, 0);
  }
}

export interface Health {
  scoring_configured: boolean;
  deepgram_enabled: boolean;
  deepgram_configured: boolean;
  deepgram_available: boolean;
  max_upload_mb: number;
  cloud_only: boolean;
  ready: boolean;
  missing: string[];
  transcribers: string[];
}

export async function getHealth(): Promise<Health | null> {
  try {
    return await json(await fetch(`${API}/api/health`));
  } catch {
    return null;
  }
}
