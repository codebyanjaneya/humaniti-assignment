# Class Recording Review

An app for the Humaniti AI build challenge. A reviewer uploads an online class recording and gets one rating (**Poor, Average, Good or Excellent**) with specific observations, each shown next to the exact transcript excerpt it relies on, with timestamp buttons that jump to that moment in a local preview.

> **Status.** The app has been tested on **synthetic media only**, locally and in a local Docker container. It has **not** been validated on real classes or on the organiser's dataset. The rubric and rating thresholds are **provisional**. **There is no hosted URL yet**; hosting is being arranged, so hosted behaviour and limits are unverified (see [Testing status and limits](#testing-status-and-limits)).

## What it does

1. **Upload** a video or audio recording in the browser.
2. **Transcribe** it. The default is local `faster-whisper` (model `small`) after FFmpeg audio extraction. An optional cloud backend (Deepgram) exists but is **off unless the server enables it**.
3. **Assess** the transcript with one call to a Groq model against four provisional criteria.
4. **Report**: an overall rating, four criterion results, and evidence you can check.

Processing runs as a bounded background job (one worker, two waiting slots); the page polls its status and shows the real stages: uploading, transcribing, assessing.

## Speech-only limitation

The assessment uses **speech evidence only**: what is said in the recording. It does **not** assess camera, lighting, background or on-screen content, or tone and energy, and the transcript has **no speaker labels**, so the app cannot tell who is speaking. The report and the page say so. Silence gaps are shown as context only and are never used as evidence for a score. Visual and tone signals may matter in real class reviews, and they are outside what this app can see.

## The rubric (provisional)

Four criteria, each scored **0–3** from observable anchors, or marked **insufficient evidence** when the transcript cannot show it:

| Criterion | What it looks for |
|---|---|
| Explanation clarity | Ideas explained in steps, with reasons or worked examples |
| Opportunities to practice or check understanding | A concrete task or question, and a cited attempt or follow-up |
| Responsiveness and feedback | Learner input that is judged, with a reason or correction |
| Lesson structure | A clear opening, development that progresses, and a closure or next steps |

- **Insufficient evidence is not zero.** Zero means the behaviour is absent from a transcript that covers the lesson. A criterion with insufficient evidence is left out of the overall mean.
- **Python computes the rating**, not the model. The mean of the scored criteria is mapped with thresholds kept in one place (`app/rubric.py`): below 1.00 Poor, below 1.75 Average, below 2.50 Good, otherwise Excellent. These are **provisional**. At least three criteria must be scored, otherwise the app returns a clear "not enough evidence" error.
- Rapport cues, homework mentions and questions addressed to individuals are shown as context and never decide a score on their own.

## How evidence is kept honest

- Every observation that supports a score must cite one or more transcript **segment IDs**.
- The **server** looks up the displayed excerpt and timestamps from the real transcript. The model never supplies a quote or a time. Unknown segment IDs reject the report.
- The model's output is validated (Pydantic). Silence cannot support a strength or concern, and notes may not contain timestamps.
- If the output fails validation, there is **one correction call** with the same transcript and the specific error, and the whole corrected report is revalidated. Both calls share one scoring deadline (90 s). If the correction also fails, or time runs out, the user gets a retryable error. Configuration and input errors never trigger a correction.
- Findings about something absent across the whole transcript are labelled **transcript-wide** and shown separately.
- The timestamp buttons seek to the segment start minus 0.2 s, because word-level end times can run slightly early.

## Reviewer workflow

1. Open the page. Local transcription is selected by default. The cloud option is disabled unless the server enables it, and it carries a notice that the audio is sent to Deepgram.
2. Choose a recording (the file name, size and the maximum size are shown) and press **Assess**. A local preview of the selected file appears; it is not sent anywhere except for the review.
3. Watch the stages. The button and the transcription choice are disabled while a review runs.
4. Read the **overall rating**, then each **criterion card**: score and what it means, the scoring model's reasoning, and each observation beside its **transcript excerpt**. Use the timestamp buttons to jump to the cited moment in the preview, and play it to check the audio.
5. Check **transcript-wide findings**, **insufficient evidence** badges and the "Context and review notes" section (silence gaps, what was not assessed, warnings such as role wording in notes).
6. On an error, read the plain-language message. Retryable scoring errors offer **Try scoring again** without re-uploading; other errors offer to choose a different recording.

## Data handling

- Recordings are deleted from the server as soon as transcription finishes, whether it succeeds or fails. Transcripts and reports are held **in memory only** and expire after 30 minutes.
- With local transcription, audio never leaves the server. **Transcript text is sent to Groq** for scoring.
- Optional Deepgram transcription **sends the recording's audio to Deepgram**. It is off by default.
- Do not commit recordings, transcripts or credentials. Organiser material must only be processed with services the organiser has permitted; that approval has **not** been confirmed, so only synthetic media has been used.

## Run locally

Requirements: Python 3.12 or newer, FFmpeg, Node 22 or newer. (Tests ran on Python 3.14 locally and 3.12 in Docker.)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cd frontend && npm ci && npm run build && cd ..

cp .env.example .env        # then fill in the values (names listed below)
python -m uvicorn server.main:app --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000
```

The first local transcription downloads the Whisper `small` model (about 460 MB) from the model hub. For UI development, run `npm run dev` in `frontend/` (it proxies `/api` to port 8000).

## Run with Docker

```bash
docker build -t humaniti-review:prod .

# docker.env holds the variable names below (it is Git-ignored and never copied into the image)
docker run -d --name humaniti-review -p 127.0.0.1:8000:8000 \
  --env-file ./docker.env --memory 4g --cpus 4 humaniti-review:prod
```

The image serves the built UI and the API from one origin in **one process**, which is required because jobs and transcripts are held in memory (do not add `--workers`). It runs as a non-root user with the Whisper model baked in, and contains no credentials. The Docker setup was tested on arm64 only, under Colima.

## Environment variables

| Name | Required | Purpose |
|---|---|---|
| `GROQ_API_KEY` | yes | Key for scoring. Server-side only. |
| `GROQ_MODEL` | yes | Scoring model ID; there is no default. Tested with `openai/gpt-oss-120b`. |
| `ENABLE_DEEPGRAM` | no | `true` enables the cloud transcription option. **Default off**; a key alone does not enable it. |
| `DEEPGRAM_API_KEY` | only if enabled | Key for Deepgram. |
| `DEEPGRAM_MODEL`, `DEEPGRAM_LANGUAGE` | no | Defaults `nova-3` and `en`. |
| `WHISPER_MODEL` | no | Local model size. Default `small`. |
| `MAX_UPLOAD_MB` | no | Upload limit. **Configured at 200 MB** (the Docker image sets it, and it is the code default). |

Values come from the process environment, or from `.env` in the project root (or `app/.env`) when not already set.

## Tests

```bash
python tests/test_evaluate.py     # rubric, validation, citations, correction call, deadline
python tests/test_server.py       # API, job queue, cleanup, backend switch (stubbed)
python tests/test_deepgram.py     # Deepgram conversion and errors (mocked HTTP; FFmpeg generates a tone)
cd frontend && npm run build      # strict TypeScript and the production bundle
```

85 tests pass. They use stubbed or saved responses and make no network calls. `scripts/` holds the helpers used for the synthetic checks (`make_synthetic.py` needs macOS `say`).

## Testing status and limits

| Area | Status |
|---|---|
| Automated tests (85) and frontend build | Pass locally |
| Browser runs in a **local Docker container** (synthetic 44-second video; local Whisper 11.1 s end to end, 816 MiB peak; Deepgram 10.1 s, 62 MiB peak) | Report rendered, timestamp seek worked, no temporary files left |
| Largest upload through the web page | **369 KB** |
| Largest file processed in testing | **about 5 MB**, a 10-minute synthetic recording transcribed inside the container (134.5 s, 1,306 MiB peak); it was **not** uploaded through the page |
| Upload limit | **200 MB is the configured limit.** It has not been tested at that size, and **hosting limits are unverified** |
| Hosted deployment | **Not available yet.** No live URL; hosted upload, timeouts and memory are unverified |
| Real classes or the organiser dataset | **Not validated** |
| Listening to a cited moment | Not done yet (seek was checked by video position and excerpt only) |

Local Whisper needs roughly 0.8–1.3 GiB for the tested clips. A linear extrapolation (not measured) suggests a 60-minute recording could need about 3–4 GiB, so give the host at least 4 GB of memory, or use the cloud option if the organiser permits it.

## Project layout

```
app/        transcription (FFmpeg, faster-whisper, optional Deepgram), rubric, evaluator
server/     FastAPI app and the bounded job manager
frontend/   React + TypeScript + Vite UI
tests/      unit and API tests (with small synthetic fixtures)
scripts/    helpers for synthetic media and comparisons
Dockerfile  production image; requirements.txt pins every dependency
```
