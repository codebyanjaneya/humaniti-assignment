"""Check transcript timestamps against synthetic ground truth and by cutting clips.
Programmatic check only: cuts audio at transcript timestamps, re-transcribes the clip,
and runs ffmpeg silencedetect. (No human listening.)"""
import json, re, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, "app")
import transcribe as T

D = Path("data/synthetic")
tr = json.load(open(D/"transcript_run1.json"))["segments"]
truth = json.load(open(D/"class_synthetic.truth.json"))["lines"]
video = D/"class_synthetic.mp4"

def norm(s): return re.sub(r"[^a-z ]", "", s.lower()).split()
def overlap(a0,a1,b0,b1): return max(0, min(a1,b1)-max(a0,b0))

print("== A. segment vs ground-truth speech (best-overlap truth line) ==")
for s in tr:
    best = max(truth, key=lambda l: overlap(s["start"],s["end"],l["start"],l["end"]))
    print(f'{s["id"]} [{s["start"]:6.2f},{s["end"]:6.2f}] ~ truth line {best["line"]} [{best["start"]:5.2f},{best["end"]:5.2f}] '
          f'start_err={s["start"]-best["start"]:+.2f} end_err={s["end"]-best["end"]:+.2f}')

print("\n== B. cut clip at transcript timestamps, re-transcribe, compare text ==")
for sid in ("seg-0003", "seg-0007"):
    s = next(x for x in tr if x["id"] == sid)
    with tempfile.TemporaryDirectory() as td:
        clip = Path(td)/"clip.wav"
        subprocess.run(["ffmpeg","-y","-v","error","-ss",str(s["start"]),"-to",str(s["end"]),"-i",str(video),
                        "-vn","-ac","1","-ar","16000",str(clip)], check=True)
        m = T.load_model("small","cpu","int8")
        segs,_ = m.transcribe(str(clip), vad_filter=True)
        got = " ".join(x.text for x in segs)
    a, b = norm(s["text"]), norm(got)
    common = len(set(a)&set(b))/max(len(set(a)),1)
    print(f'{sid} [{s["start"]},{s["end"]}]\n  transcript: {s["text"]}\n  clip->text: {got.strip()}\n  word overlap={common:.0%}')

print("\n== C. pause check: ffmpeg silencedetect (noise -35dB, min 1.5s) ==")
r = subprocess.run(["ffmpeg","-i",str(video),"-af","silencedetect=noise=-35dB:d=1.5","-f","null","-"],capture_output=True,text=True)
for l in r.stderr.splitlines():
    if "silence_start" in l or "silence_end" in l: print(" ", l.split("] ")[-1])
print("  truth: practice question ends 20.47, student starts 25.47 (5.0s pause)")

print("\n== D. word_timestamps diagnostic on seg-0004 region ==")
m = T.load_model("small","cpu","int8")
segs,_ = m.transcribe(str(video), vad_filter=True, word_timestamps=True)
for s in segs:
    if 17 <= s.start < 26 and s.words:
        print(f'  seg [{s.start:.2f},{s.end:.2f}] last word "{s.words[-1].word.strip()}" ends {s.words[-1].end:.2f}')
