# Class Recording Review

An app for the Humaniti AI build challenge. A reviewer uploads an online class recording and gets one rating (**Poor, Average, Good or Excellent**) with specific observations, each shown next to the exact transcript excerpt it relies on, with timestamp buttons that jump to that moment in a local preview.

> **Live demo:** https://humaniti-assignment.web.app/ . The page is static, on **Firebase Hosting**; it calls the API on an **AWS EC2** server (Docker image from `Dockerfile.cloud` behind Caddy with HTTPS). The API uses **Deepgram** for transcription and **Anthropic `claude-sonnet-5-5`** for scoring, so whole classes are scored without sampling. An earlier Render deployment (Groq scoring with sampling for long recordings) is kept as a backup: https://humaniti-assignment.onrender.com/ .
>
> **Status.** **Hosted smoke tests** (Firebase page, AWS API, Anthropic scorer, rubric 0.4) used synthetic recordings of 44 seconds, 10 minutes 20 seconds and 45 minutes, plus a 154 MB upload: valid reports and working timestamp seek (the 45-minute lesson was scored whole and rated Good 2.25 in one run and Excellent 2.75 in a later run of the same file, so a band can move between runs; very long transcripts occasionally need the **Try scoring again** button). On the Groq-scored Render backup, a recording too long for Groq's per-minute token limit is scored from **sampled portions** (the opening, the ending and evenly spaced windows) and the report says how much was reviewed (27% in the 45-minute test). **Separate local holdout results** (same model as the hosted app, Anthropic Sonnet, but a newer rubric that is not deployed, on a small approved sample of organiser recordings that never touched the public demo): exact label agreement was **1 of 3**, and both misses were one band too high, so **the app tends to overrate real classes**. Real Poor is unverified. Groq's account limit (8,000 tokens per minute) leaves little headroom, so the cloud image caps Groq's reasoning and output (see below). The hosted app has **not** been validated on real classes. The rubric and rating thresholds are **provisional** (see [Testing status and limits](#testing-status-and-limits)).

## What it does

1. **Upload** a video or audio recording in the browser.
2. **Transcribe** it. In the full image the default is local `faster-whisper` (model `small`) after FFmpeg audio extraction, and an optional cloud backend (Deepgram) is **off unless the server enables it**. The **cloud-only image** uses FFmpeg and Deepgram `nova-3` only, with no local model.
3. **Assess** the transcript with one call to a scoring model against four provisional criteria. The cloud-only image defaults to **Anthropic `claude-sonnet-5-5`** (verified locally, see below); Groq is selectable with `SCORER=groq` and is the default outside that image. **The live demo (AWS API) uses Anthropic**; the earlier Render backup runs `SCORER=groq` with sampling (Anthropic scoring there returned HTTP 401 for the stored key, cause not established). Both providers stay in the codebase. The optional Groq settings `GROQ_REASONING_EFFORT` and `GROQ_MAX_COMPLETION_TOKENS` are set in the cloud image and unset elsewhere.
4. **Report**: an overall rating, four criterion results, and evidence you can check (quoted excerpts with timestamps that seek the preview). Beside the rating, and **never changing it**, the report also shows:
   - **Confidence** in the band (`low` or `moderate`, never `high`; a rule-based indicator, not a statistical probability and not validated), with the reasons (sampled, an unscored criterion, a mean near a band boundary, a short recording, low speech-recognition confidence) and the standing limits.
   - **Recording conditions** measured from the audio and transcript: share of time with speech, long silences, overlapping speech, speech pace, speech-recognition confidence and the background level between turns. These describe the recording, not the teaching: a silence may be learners working, and a quiet or noisy recording says nothing about teaching quality.
   - **Spoken cues** (keyword matches with timestamps): greeting, farewell, recap, homework, next class. Context only.
   - **Long stretches of continuous talk** (context only, never scored): the longest run of consecutive lecture-style segments, with a seek button. A long stretch is not a fault by itself.
   - **What would raise each score**: the rubric's own description of the next level for each criterion below 3.

Processing runs as a bounded background job (one worker, two waiting slots); the page polls its status and shows the real stages: uploading, transcribing, assessing.

## Speech-only limitation

**Production scoring engine: rubric `provisional-0.4`** (four criteria scored from the transcript, Python bands). The assessment uses **speech evidence only**: what is said in the recording. It cannot evaluate, and the report says so:

- tone, energy and enthusiasm of the voice, and rapport and warmth beyond keyword cues;
- camera presence, whether the teacher's face is visible, lighting, background and set-up (the app does not analyse video; sending classroom frames to an external service was not approved);
- what is on screen (slides, boards, shared videos);
- what learners do without speaking, and whether they were engaged;
- who is speaking (there are no speaker labels).

Recording conditions (silences, overlaps, speech pace, recognition confidence, background level) and long stretches of talk are shown as **context only** and never change the rating. Quiet learners are not treated as a fault; a missing learner voice gives "insufficient evidence", not zero.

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

1. Open the page. In the full image local transcription is selected by default; the cloud option is disabled unless the server enables it, and it carries a notice that the audio is sent to Deepgram. In the cloud-only image there is no local option: the page states that the audio is sent to Deepgram, and if a provider is not configured it shows a banner and disables **Assess**.
2. Choose a recording (the file name, size and the maximum size are shown) and press **Assess**. A local preview of the selected file appears; it is not sent anywhere except for the review.
3. Watch the stages. The button and the transcription choice are disabled while a review runs.
4. Read the **overall rating**, then each **criterion card**: score and what it means, the scoring model's reasoning, and each observation beside its **transcript excerpt**. Use the timestamp buttons to jump to the cited moment in the preview, and play it to check the audio.
5. Check **transcript-wide findings**, **insufficient evidence** badges and the "Context and review notes" section (silence gaps, what was not assessed, warnings such as role wording in notes).
6. On an error, read the plain-language message. Retryable scoring errors offer **Try scoring again** without re-uploading; other errors offer to choose a different recording.

## Data handling

- Recordings are deleted from the server as soon as transcription finishes, whether it succeeds or fails. Transcripts and reports are held **in memory only** and expire after 30 minutes.
- With local transcription (full image), audio never leaves the server. **Transcript text is sent to Groq** for scoring.
- In the **cloud-only image the recording's audio is always sent to Deepgram**, and the transcript text to the scoring provider (Anthropic by default there; Groq with `SCORER=groq`).
- Optional Deepgram transcription **sends the recording's audio to Deepgram**. It is off by default.
- Do not commit recordings, transcripts or credentials. Organiser material must only be processed with services the organiser has permitted; organiser recordings were evaluated only locally, with services the organiser approved (Deepgram and Anthropic), and never through the public demo. None are in this repository.

## Hosting layout (how the live demo is wired)

- **API:** the `Dockerfile.cloud` image on an AWS EC2 instance, `docker run --env-file` with the keys, behind Caddy (HTTPS). Upload limit `MAX_UPLOAD_MB` (350 on the demo).
- **Frontend:** `cd frontend && VITE_API_BASE=https://<api-host> npm run build`, then `firebase deploy --only hosting` (`frontend/firebase.json`). With `VITE_API_BASE` empty the API serves the page itself (same origin), which is how the Docker and Render setups work.
- **Cross-origin:** the browser calls the API from the Firebase address, so the API must allow that one origin: either `CORS_ORIGINS=https://<site>.web.app` (built into the server, tested) or an equivalent rule in the reverse proxy (including the preflight `OPTIONS` request the upload sends).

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

There are two images. Both serve the built UI and the API from one origin in **one process**, which is required because jobs and transcripts are held in memory (do not add `--workers`). Both run as a non-root user and contain no credentials; settings are passed at run time from an env file (`docker.env` is Git-ignored and never copied into an image).

**Full image** (`Dockerfile`): local Whisper by default, with the optional cloud backend.

```bash
docker build -t humaniti-review:prod .
docker run -d --name humaniti-review -p 127.0.0.1:8000:8000 \
  --env-file ./docker.env --memory 4g --cpus 4 humaniti-review:prod
```

**Cloud-only image** (`Dockerfile.cloud`): FFmpeg, then Deepgram `nova-3`, then Anthropic `claude-sonnet-5-5` by default (Groq with `SCORER=groq`). It does **not** contain `faster-whisper` or its model, so it is much smaller (808 MB against 2.17 GB). In this image the API refuses local transcription, the page hides the local option, and **uploads are refused with a clear 503 unless both providers are configured** (the message names the provider, never a secret, and the startup log names the missing variable).

```bash
docker build -f Dockerfile.cloud -t humaniti-review:cloud .
docker run -d --name humaniti-review -p 127.0.0.1:8000:8000 \
  --env-file ./docker.env --memory 2g humaniti-review:cloud
# docker.env needs DEEPGRAM_API_KEY and ANTHROPIC_API_KEY (with SCORER=groq it needs GROQ_API_KEY instead; GROQ_MODEL defaults to openai/gpt-oss-120b)
```

Both images were tested on arm64 only, under Colima. Pick a free host port if 8000 is taken.

## Environment variables

| Name | Required | Purpose |
|---|---|---|
| `GROQ_API_KEY` | yes | Key for scoring. Server-side only. |
| `GROQ_MODEL` | yes | Scoring model ID; there is no default. Tested with `openai/gpt-oss-120b`. |
| `ENABLE_DEEPGRAM` | no | `true` enables the cloud transcription option. **Default off**; a key alone does not enable it. |
| `DEEPGRAM_API_KEY` | only if enabled | Key for Deepgram. |
| `DEEPGRAM_MODEL`, `DEEPGRAM_LANGUAGE` | no | Defaults `nova-3` and `en`. |
| `WHISPER_MODEL` | no | Local model size. Default `small`. |
| `GROQ_REASONING_EFFORT`, `GROQ_MAX_COMPLETION_TOKENS`, `GROQ_SAMPLED_MAX_COMPLETION_TOKENS`, `GROQ_TPM_LIMIT` | no | Groq request settings. The cloud image sets `low`, `3000` (cap when the whole transcript is sent) and `2200` (cap for sampled requests); `GROQ_TPM_LIMIT` is the per-minute token limit used to decide when to sample (default `8000`). |
| `SCORER` | no | Scoring provider: `groq` (default) or `anthropic` (the default in `Dockerfile.cloud`). |
| `ANTHROPIC_API_KEY` | only if `SCORER=anthropic` | Key for Anthropic scoring. Server-side only. |
| `ANTHROPIC_MODEL`, `ANTHROPIC_MAX_OUTPUT_TOKENS`, `ANTHROPIC_EFFORT` | no | Defaults `claude-opus-5-5` (the cloud image sets `claude-sonnet-5-5`), `16000` (an explicit output-token budget sent on every call) and `medium`. |
| `CLOUD_ONLY` | no | `true` makes the server Deepgram + a cloud scorer only (set in `Dockerfile.cloud`). Local transcription is refused, and uploads get a 503 if either provider is unconfigured. |
| `MAX_UPLOAD_MB` | no | Upload limit. **Configured at 200 MB** (the Docker image sets it, and it is the code default). |

Values come from the process environment, or from `.env` in the project root (or `app/.env`) when not already set.

**Render Secret File fallback.** If `/etc/secrets/.env` exists (a Render *Secret File* named `.env`), the app also reads **only** `ANTHROPIC_API_KEY` and `DEEPGRAM_API_KEY` from it. A **non-empty runtime environment variable always wins**; a variable that is defined but empty is replaced by the file's value. Other names in that file are ignored, and the local `.env` behaviour above is unchanged. Nothing from the file is ever printed or logged. For troubleshooting, `GET /api/health` includes a `secret_file` object with **booleans and key names only** (`present`, `readable`, `error`, `keys_found`, `used`), and the startup log prints the same names when a provider is missing.

## Tests

```bash
python tests/test_evaluate.py     # rubric, validation, citations, correction call, deadline
python tests/test_server.py       # API, job queue, cleanup, backend switch (stubbed)
python tests/test_deepgram.py     # Deepgram conversion and errors (mocked HTTP; FFmpeg generates a tone)
python tests/test_anthropic.py    # Anthropic provider and provider-aware configuration (stubbed client)
python tests/test_envfile.py       # Render Secret File fallback (fake values only)
python tests/test_sampling.py     # token-budgeted sampling for small-limit providers
python tests/test_assessment.py   # recording conditions, spoken cues, confidence, next steps
python tests/test_talk.py         # longest stretch of continuous talk (context only)
cd frontend && npm run build      # strict TypeScript and the production bundle
```

203 tests pass (`python -m unittest discover -s tests`, or each module on its own). They use stubbed or saved responses and make no network calls. `scripts/` holds the helpers used for the synthetic checks (`make_synthetic.py` needs macOS `say`).

## Experimental findings (not in production)

Mapping used for the organiser's dataset analysis: Excellent, Good and Average map to themselves, **Weak is treated as a candidate Poor (unconfirmed)**, and **Quality-issue is kept separate** and excluded from the four-class check. Only 8 labelled real recordings were available (5 development, 3 holdouts), and no real Poor is confirmed.

1. **Speaker separation was tested and rejected.** Deepgram `diarize` on the 5 development classes was compared with the organiser's named captions. The most-talking voice was the teacher in all 5, and teacher words were attributed correctly 92% to 99% of the time in four classes, but only **54%** in the weak class, where the teacher's lecture voice and conversational voice were split into two speakers (longest teacher run measured 73 s; the captions show 447 s). Learner counts were wrong in every class (2 to 4 voices found for 3 to 10 learners). Nothing at run time can detect such a split, so **no teacher/learner interaction metric is used anywhere**.
2. **Rubric 1.0 was built and not deployed** (branch `feature/rubric-1.0`, kept for reference). It added a speaker-free "longest stretch of continuous lecture-style talk" dimension, opening and closing cues, fixed gates (Excellent needs three top-level dimensions and none below 2; a dimension at 0 caps the band at Average) and a repeat cache. Rules were fixed before the holdouts were run.
3. **Results (same model outputs; 3 runs per class; labels: organiser).**

   | Set | Old (0.4) exact | 1.0 exact | Notes |
   |---|---|---|---|
   | 4 development classes (in-sample) | 3/12 runs | 6/12 runs | Old always said Excellent. 1.0 got Good right and put the weak class at Average; one Average class was still Excellent in 2 of 3 runs. In-sample: the rules were designed after seeing these. |
   | 3 exposed holdouts | 3/9 runs | 3/9 runs | Both said Excellent for all three; the Good and Average classes look Excellent on every speech measure. |

   **1.0 did not generalise better**, and its long-talk rule risks penalising good teachers, so it was not deployed. The holdouts' features had been seen before the safeguard was applied, so they are exposed evidence, not untouched.
4. **Why the classifier is weak:** the organiser's feedback attributes labels mostly to tone and pleasantness, background and camera, rapport and homework; the speech-based criteria saturate (almost every real class scores 2 to 3 on all four). Moving band thresholds would only fit noise, so they were not changed.

## Testing status and limits

**Diagnosis of the overrating (honest summary).** On the 8 real, labelled classes available to me (Excellent, Good, Average, Weak and Quality-issue, from the organiser's sheet), the speech-based scores were nearly constant (mostly 2, 3, 3 and 2 or 3 across the four criteria, a mean of 2.5 to 2.75, so Excellent). Their ranking agrees only weakly with the organiser's labels (Spearman 0.54 on 7 classes, not significant), and the bands collapse into Excellent. The organiser's own feedback attributes the labels mostly to things a transcript cannot show: background and camera, energetic and pleasant tone, rapport and introductions, and homework. Moving the band thresholds could not separate them, so I did not tune them. Rubric 0.4 and its thresholds are unchanged in production. The app should be read as a speech-only estimate that tends to rate real classes too high; it has not been validated, and no real Poor class was available. See 'Experimental findings' above for what was tried.

| Area | Status |
|---|---|
| Automated tests (148) and frontend build | Pass locally |
| Browser runs in a **local Docker container** (synthetic 44-second video; local Whisper 11.1 s end to end, 816 MiB peak; Deepgram 10.1 s, 62 MiB peak) | Report rendered, timestamp seek worked, no temporary files left |
| **Cloud-only image, earlier build** in a local container (synthetic 44-second video, in a browser) | Image **792 MB** (the full image is 2.17 GB); **peak memory 62 MiB**; no local Whisper present; report rendered, seek worked (0:00 to 27.08 s beside the cited excerpt), temporary files cleaned. The **first scoring attempt failed validation twice** (see below), and **Try scoring again** then succeeded: about 9.1 s for upload, transcription and the failed first attempt, plus about 7.7 s for the retry |
| **Cloud-only image with Groq scoring** (narrow-claim prompt, correction prompt naming the offender), browser upload of the 44-second video | Report rendered (Excellent), seek worked (0:00 to 27.08 s beside the cited excerpt), peak memory 62 MiB, temporary files cleaned, no manual retry. **The first scoring attempt still failed validation** (an observation cited 7 segments; the cap is 4) and the **automatic correction call fixed it**: 2 model calls, 10.1 s from click to done. All 7 observations were supported by their excerpts |
| Same Groq build, browser upload of the **10-minute synthetic recording** (5.0 MB) | Deepgram transcribed it (about 20 s) but **scoring failed: HTTP 429 from Groq, a tokens-per-minute rate limit** (this account's tier allows 8,000 tokens per minute for the model). A retry failed identically, so it is not transient. No report was produced. Peak memory 86 MiB, temporary files cleaned |
| **Anthropic scoring** (`claude-sonnet-5-5`), replay of a saved 10-minute (619.7 s, 124-segment) synthetic transcript | **Valid report on the first attempt, no correction**: 6,215 input and 1,126 output tokens (budget 16,000), 8.2 s, Excellent. All 7 observations were supported by their excerpts |
| **Cloud-only image with Anthropic scoring**, browser upload of the **44-second** synthetic clip | **Valid report first time, no correction, no manual retry**: Excellent, 2,449 input and 880 output tokens, scoring 6.2 s, **10.4 s** from click to done, peak memory 74 MiB, seek 0:00 to 27.08 s beside the cited excerpt, temporary files cleaned. All 6 observations supported |
| Same image, browser upload of the **10-minute** (5.0 MB) synthetic recording | **Valid report first time, no correction, no manual retry**: Excellent, 6,215 input and 1,126 output tokens, Deepgram 11.0 s plus scoring 7.7 s, **19.4 s** from click to done, peak memory 96 MiB, seek 0:00 to 81.59 s of 619.7 s beside the cited recap, temporary files cleaned. 6 of 7 observations fully supported; 1 transcript-wide finding bundled two claims (its examples support only the repetition half) |
| Cloud-only "fail clearly" behaviour (real containers, no external calls) | With no keys, only Groq, or only Deepgram: health reports what is missing, uploads get a 503 with a plain message, nothing is saved, and the log names the variable |
| Largest upload through the web page | **5.0 MB**, the 10-minute synthetic recording, which produced a valid report with Anthropic scoring (it could not be scored with Groq) |
| Longest recording scored | **10 minutes 20 seconds (619.7 s)**, synthetic (the same 44-second lesson repeated 14 times, which the model noticed and reported). **Hour-long recordings are untested.** |
| Upload limit | **200 MB is the configured limit.** It has not been tested at that size, and **hosting limits are unverified** |
| **Live demo (Render Free, commit `ab29dc9`), Deepgram + Groq `openai/gpt-oss-120b`**, browser upload of the **44-second** synthetic clip | **Valid report on the first attempt** (one model call, no correction): Excellent, mean 3.00, Deepgram 3.5 s plus scoring 3.6 s, **9.3 s** from click to done; 1,726 input and 1,160 output tokens. Timestamp seek checked on three buttons (6.76 s, 37.22 s, 20.39 s, each beside its excerpt); seek is by video position only, not by listening. The report carried two warnings that notes use the word "learner" although the transcript has no speaker labels |
| Groq limits and settings (measured, local, saved 10-minute transcript, 124 segments) | The model supports `reasoning_effort` low/medium/high and `max_completion_tokens` (context 131,072). The prompt is **4,418 input tokens** by Groq's count (it reported "Requested 4418" for a 1-token completion). **Two failed probes had already used 6,160 of the 8,000 in that minute**, so that probe returned 429: this was my own test traffic, not the limit being exceeded by one request. With effort `low` and a 3,000-token cap, a scoring call after the window reset was **valid**: call 1 used 4,445 input and 1,002 output tokens and failed validation (a transcript-wide observation on an unscored criterion), the correction call (5,763 input, 700 output) fixed it, 5.0 s in total. All observations cited real segments whose excerpts support them; `responsiveness_feedback` was correctly "insufficient evidence". Rubric and citation validation were unchanged |
| **Live demo (commit `b20a340`)**, browser upload of the **10-minute (619.7 s, 5.0 MB)** synthetic recording | **Valid report on the first attempt, no correction**: Excellent (mean 2.67), Deepgram 5.1 s plus scoring 3.0 s, **11.3 s** from click to done; 4,445 input and 701 output tokens. Seek checked at 6.76 s (beside its excerpt) and at the pause markers 197.5 s and 596.5 s. **Longest verified hosted recording: 10 minutes 20 seconds** |
| Live demo (commit `b20a340`), the **44-second** clip again | **Valid report, but the first attempt failed validation and the automatic correction fixed it** (2 calls, 12.3 s): Excellent (mean 2.75); 1,726 + 2,477 input and 869 + 852 output tokens. Groq first attempts are not reliably valid, so a correction call (and its extra tokens) is normal on this path |
| **Live demo (commit `636a768`, token-budgeted sampling)**, browser upload of a **45-minute varied synthetic lesson** (552 utterances, 8.7 MB) | **Valid report**: Excellent 3.0 (a uniformly strong synthetic lesson, so this tests mechanics, not accuracy). **Sampled: 12:07 of 45:00 (27%) reviewed in 7 parts**, stated next to the rating and in a banner with a seek button per reviewed part. Transcription 13 s, scoring 64 s (one correction after the first attempt cited too many segments; the correction waited for Groq's token window). Clicking the late 44:42 citation moved the preview to 44:42 of 45:00. The same build also passed a 44-second and a 10-minute upload locally with the hosted settings (whole transcript, existing 3,000-token cap) |
| Live demo with **Anthropic** scoring | **Failed: HTTP 401 on every attempt** (key from a Render Secret File); the same code with the same key works locally. Cause unestablished |
| Live demo limits (timeouts, memory, the 200 MB limit, cold start timing) | **Unverified** |
| Real classes (small organiser sample) | Evaluated **locally only**, with a newer rubric than the hosted one: **1 of 3** exact label agreement on a frozen holdout, both misses one band high; real Poor **unverified**. **Not validated on the hosted app** |
| Listening to a cited moment | Not done yet (seek was checked by video position and excerpt only) |

**Known issues.**

1. **First-attempt validation failures are a Groq-path problem so far.** With Groq, the model's first report broke the 4-segment citation cap in both recent cloud runs (7 segments in one observation), and the correction call recovered it in one run but not the other. With Anthropic `claude-sonnet-5-5` the first report was valid in all three tests (the replay and both uploads). That is three runs, not a measured success rate, and the cap, the segments and the correction logic are unchanged.
2. **Groq's account tier is tight for long recordings** (8,000 tokens per minute for that model on the tested account). An earlier build with no output cap was rejected repeatably on the 10-minute recording (local run). With the reasoning and output caps, one local call and one hosted upload fit. **A first attempt that fails validation needs a correction call carrying the whole prompt again (about 5,800 input tokens for the 10-minute transcript), which can exceed the limit if it lands in the same minute as other traffic**; this did not happen in the two runs here. Recordings whose complete request cannot fit are **sampled** (see `app/sampling.py`): the opening, the ending and five evenly spaced windows within a token budget, scored with a 2,200-token completion cap, with the reviewed parts disclosed in the report and on the page; a correction call that cannot fit is compacted or refused, and waits for the token window when needed (a 45-minute test took about 64 s to score). **A sampled rating describes only the reviewed parts.** The fuller fix is a higher tier or Anthropic. Anthropic scoring avoids this in the tests so far: the real input for the 10-minute transcript was 6,215 tokens, and the whole call finished in 7.7 to 8.2 s. **Extrapolation, not tested:** input grew about 33 tokens per transcript segment between the 10-segment clip (2,449 tokens) and the 124-segment recording (6,215), so a 60-minute class of a few hundred segments might need roughly 10,000 to 30,000 input tokens, well inside the model's context window; Anthropic's own per-minute limits for this account were not checked. At the listed prices ($2 per million input tokens, $10 per million output tokens) the 10-minute review used tokens worth about two US cents (my arithmetic from the listed prices, not a billing figure).
3. **The server-side refusal fallback is not enabled** for the Anthropic provider (it is a beta parameter that could not be tested; a model refusal returns a clear error). Classroom transcripts are unlikely to be refused, but it has not been exercised.

Local Whisper needs roughly 0.8–1.3 GiB for the tested clips. A linear extrapolation (not measured) suggests a 60-minute recording could need about 3–4 GiB, so give the host at least 4 GB of memory, or use the cloud option if the organiser permits it.

## Project layout

```
app/        transcription (FFmpeg, faster-whisper, optional Deepgram), rubric, evaluator, sampling,
            audio_signals.py (recording conditions), assessment.py (confidence, spoken cues, next steps),
            talk.py (longest stretch of talk, context only)
server/     FastAPI app and the bounded job manager
frontend/   React + TypeScript + Vite UI
tests/      unit and API tests (with small synthetic fixtures)
scripts/    helpers for synthetic media and comparisons
Dockerfile, Dockerfile.cloud  full and cloud-only images; requirements.txt and requirements-cloud.txt pin every dependency
```
