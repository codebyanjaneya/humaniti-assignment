"""Machine check: cut clips at FINAL word-level transcript timestamps, re-transcribe, compare.
Writes data/synthetic/machine_check_clips.json. This is NOT human playback."""
import json, re, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, "app")
import transcribe as T

NUM = {"0":"zero","1":"one","2":"two","3":"three","4":"four","5":"five","6":"six","7":"seven","8":"eight","9":"nine"}
def words(s):
    s = re.sub(r"\d", lambda m: f" {NUM[m.group()]} ", s.lower())
    return re.sub(r"[^a-z ]", " ", s).split()

video = Path("data/synthetic/class_synthetic.mp4")
full = T.transcribe(video)                     # fresh run with the final pipeline
segs = full["segments"]
truth = json.load(open("data/synthetic/class_synthetic.truth.json"))["lines"]
out = {"pipeline": {k: full[k] for k in ("model","device","compute_type")}, "checks": []}
model = T.load_model("small", "cpu", "int8")
for sid in ("seg-0003", "seg-0007"):
    s = next(x for x in segs if x["id"] == sid)
    with tempfile.TemporaryDirectory() as td:
        clip = Path(td) / "c.wav"
        subprocess.run(["ffmpeg","-y","-v","error","-ss",str(s["start"]),"-to",str(s["end"]),
                        "-i",str(video),"-vn","-ac","1","-ar","16000",str(clip)], check=True)
        got = " ".join(x.text for x in model.transcribe(str(clip), vad_filter=True)[0]).strip()
    a, b = words(s["text"]), words(got)
    ref = " ".join(l["text"] for l in truth).lower()
    in_script = " ".join(a) in " ".join(words(ref))
    out["checks"].append({"segment": sid, "start": s["start"], "end": s["end"],
        "transcript": s["text"], "clip_text": got, "identical_after_number_normalisation": a == b,
        "segment_text_found_in_script": in_script})
    print(sid, s["start"], s["end"], "identical:", a == b, "| in script:", in_script)
    print("  transcript:", s["text"]); print("  clip text :", got)
out["all_pass"] = all(c["identical_after_number_normalisation"] for c in out["checks"])
out["human_playback"] = "PENDING"
Path("data/synthetic/machine_check_clips.json").write_text(json.dumps(out, indent=1))
print("all_pass:", out["all_pass"])
