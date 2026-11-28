"""Build a short synthetic class video (macOS `say` + FFmpeg). No real data involved.

Writes data/synthetic/class_synthetic.mp4 and class_synthetic.truth.json
(ground-truth line start/end times, used later to check transcript timestamps).
"""
import json, subprocess, sys, tempfile
from pathlib import Path

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/synthetic")
LESSON = sys.argv[2] if len(sys.argv) > 2 else "class_synthetic"   # or "class_weak"
OUT.mkdir(parents=True, exist_ok=True)

# (speaker, voice, text, silence_after_seconds)
SCRIPT = [
    ("teacher", "Samantha", "Hello everyone. Today we are learning how to add fractions with the same denominator.", 0.6),
    ("teacher", "Samantha", "Here is a worked example. One quarter plus two quarters. The denominators are both four, so we keep the four and add the top numbers. One plus two is three. The answer is three quarters.", 0.8),
    ("teacher", "Samantha", "Now it is your turn. What is two fifths plus one fifth?", 5.0),   # practice question + pause
    ("student", "Daniel",   "Is it three tenths?", 0.8),                                        # wrong answer
    ("teacher", "Samantha", "Good try, but not quite. We keep the denominator, which is five. We only add the numerators. Two plus one is three, so the answer is three fifths.", 0.6),
    ("teacher", "Samantha", "Great. Let us recap. When the bottom numbers match, add the top numbers and keep the bottom number the same.", 0.5),
]

# Contrasting lesson: vague explanation, no worked example, no question, no learner turn.
WEAK = [
    ("teacher", "Samantha", "Okay so today it is fractions. Fractions are parts of things. You add them, basically.", 0.5),
    ("teacher", "Samantha", "The top and the bottom, you do something with them. It is just how it works. Then there is the other kind which is different.", 0.5),
    ("teacher", "Samantha", "Anyway, so that is fractions. We covered it. Some of it is in the book.", 0.5),
    ("teacher", "Samantha", "Next week we will do something else. Okay, that is all. Bye.", 0.3),
]
# Middle lesson: clear opening, basic explanation, practice prompt with NO substantive follow-up.
MIDDLE = [
    ("teacher", "Samantha", "Good morning everyone. Today we are going to learn how to add fractions that have the same bottom number.", 0.6),
    ("teacher", "Samantha", "When the bottom numbers are the same, you add the top numbers and keep the bottom number. For example, one fifth plus two fifths is three fifths.", 0.8),
    ("teacher", "Samantha", "Now try this one on your own. What is two sevenths plus three sevenths?", 4.0),
    ("teacher", "Samantha", "Okay, let us move on.", 0.6),
    ("teacher", "Samantha", "That is all for today. Goodbye.", 0.3),
]
if LESSON == "class_weak":
    SCRIPT = WEAK
elif LESSON == "class_middle":
    SCRIPT = MIDDLE

tmp = Path(tempfile.mkdtemp())
def run(*a): subprocess.run(a, check=True, capture_output=True)
def dur(p): return float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",str(p)]))

wavs, truth, t = [], [], 0.0
for i, (spk, voice, text, gap) in enumerate(SCRIPT):
    aiff, wav = tmp/f"l{i}.aiff", tmp/f"l{i}.wav"
    run("say", "-v", voice, "-o", str(aiff), text)
    run("ffmpeg","-y","-i",str(aiff),"-ar","16000","-ac","1",str(wav))
    d = dur(wav)
    truth.append({"line": i, "speaker": spk, "text": text, "start": round(t,2), "end": round(t+d,2)})
    wavs.append(wav); t += d
    if gap:
        sil = tmp/f"s{i}.wav"
        run("ffmpeg","-y","-f","lavfi","-i","anullsrc=r=16000:cl=mono","-t",str(gap),str(sil))
        wavs.append(sil); t += gap

lst = tmp/"list.txt"; lst.write_text("".join(f"file '{w}'\n" for w in wavs))
audio = tmp/"all.wav"
run("ffmpeg","-y","-f","concat","-safe","0","-i",str(lst),"-c","copy",str(audio))
total = dur(audio)
video = OUT/f"{LESSON}.mp4"
run("ffmpeg","-y","-f","lavfi","-i",f"color=c=0x203040:s=640x360:r=10:d={total}","-i",str(audio),
    "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-shortest",str(video))
(OUT/f"{LESSON}.truth.json").write_text(json.dumps({"duration": round(total,2), "lines": truth}, indent=1))
print(f"wrote {video}  duration={total:.2f}s")
for l in truth: print(l["line"], l["speaker"], l["start"], l["end"])
