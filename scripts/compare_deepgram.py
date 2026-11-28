"""One Deepgram request on the existing SYNTHETIC video, compared with the saved Whisper transcript and ground truth."""
import json, re, sys
from pathlib import Path
sys.path.insert(0, "app")
import transcribe_deepgram as D

NUM = {"0":"zero","1":"one","2":"two","3":"three","4":"four","5":"five","6":"six","7":"seven","8":"eight","9":"nine"}
def words(s):
    s = re.sub(r"\d", lambda m: f" {NUM[m.group()]} ", s.lower())
    return re.sub(r"[^a-z ]", " ", s).split()
def edit(a, b):
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        p, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            p, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, p + (x != y))
    return d[-1]

video = Path("data/synthetic/class_synthetic.mp4")
whisper = json.load(open("data/synthetic/transcripts/class_synthetic.transcript.json"))
truth = json.load(open("data/synthetic/class_synthetic.truth.json"))["lines"]
dg = D.transcribe_deepgram(video)
Path("data/synthetic/transcripts/class_synthetic.deepgram.json").write_text(json.dumps(dg, indent=1, ensure_ascii=False))

print("Deepgram:", dg["model"], dg["device"], "| media", dg["duration_s"], "s | timing", dg["timing_s"], "| segments", len(dg["segments"]))
print("Whisper (saved, Entry 10 run):", whisper["model"], whisper["device"], whisper["compute_type"], "| timing", whisper["timing_s"], "| segments", len(whisper["segments"]))
for name, tr in (("DEEPGRAM", dg), ("WHISPER", whisper)):
    print(f"\n--- {name} segments")
    for s in tr["segments"]: print(f'  {s["id"]} [{s["start"]:6.2f},{s["end"]:6.2f}] {s["text"]}')

def ov(a0, a1, b0, b1): return max(0, min(a1, b1) - max(a0, b0))
targets = {"practice question": truth[2], "student answer": truth[3], "corrective feedback": truth[4]}
result = {}
for name, tr in (("deepgram", dg), ("whisper", whisper)):
    print(f"\n=== {name.upper()} vs ground truth")
    for label, line in targets.items():
        segs = [s for s in tr["segments"] if ov(s["start"], s["end"], line["start"], line["end"]) > 0.3 * (s["end"] - s["start"])]
        if not segs: print(f"  {label}: NO SEGMENT"); continue
        text = " ".join(s["text"] for s in segs); st, en = min(s["start"] for s in segs), max(s["end"] for s in segs)
        wd = edit(words(text), words(line["text"]))
        print(f'  {label}: segs {[s["id"] for s in segs]} | start err {st-line["start"]:+.2f}s end err {en-line["end"]:+.2f}s | word edits vs script: {wd}')
        print(f'      text: {text}')
        result[(name, label)] = {"segments": [s["id"] for s in segs], "start_err": round(st - line["start"], 2), "end_err": round(en - line["end"], 2), "word_edits": wd, "text": text}
print("\n(single segment containing more than one truth line would show the same ID under two labels)")
json.dump({f"{k[0]}|{k[1]}": v for k, v in result.items()}, open("data/synthetic/deepgram_comparison.json", "w"), indent=1)
