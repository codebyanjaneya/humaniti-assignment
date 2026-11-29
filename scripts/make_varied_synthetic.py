"""Generate a VARIED full-length synthetic class recording (about 40 minutes) with macOS `say` and FFmpeg.
Synthetic only: invented text, invented names, synthetic voices. Writes data/synthetic/varied_40min.mp4 and a manifest
(exact start time of every utterance) that serves as independent ground truth for timestamp checks.
usage: python scripts/make_varied_synthetic.py [target_minutes]"""
import json, random, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OUT = Path("data/synthetic"); OUT.mkdir(parents=True, exist_ok=True)
TARGET_MIN = float(sys.argv[1]) if len(sys.argv) > 1 else 40.0
rnd = random.Random(20261129)
T, STUDENTS = "Samantha", {"Mia": "Karen", "Omar": "Daniel", "Zed": "Alex", "Lina": "Tessa"}
ORD = {2: "halves", 3: "thirds", 4: "quarters", 5: "fifths", 6: "sixths", 8: "eighths", 10: "tenths"}
NUM = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
def fr(a, d): return f"{NUM.get(a, a)} {ORD[d][:-1] if a == 1 else ORD[d]}"
lines = []   # (speaker_label, voice, text, pause_after_seconds)

def T_(text, pause=None): lines.append(("Teacher", T, text, pause if pause is not None else rnd.choice([0.4, 0.6, 0.9])))
def S_(name, text, pause=None): lines.append((name, STUDENTS[name], text, pause if pause is not None else rnd.choice([0.5, 0.8])))
def student(): return rnd.choice(list(STUDENTS))

PRAISE_GENERIC = ["Good.", "Very good.", "Nice work.", "Well done.", "Yes, good."]
def feedback(correct, why_right, why_wrong, ans):
    if correct:
        T_(rnd.choice(PRAISE_GENERIC) if rnd.random() < 0.35 else f"Yes, {ans}. {why_right}")
    else:
        T_(f"Not quite. {why_wrong} Let us try it again together.")

def block_fractions():
    d = rnd.choice([4, 5, 6, 8, 10]); T_(f"Now we work with fractions that share the same denominator. Here the denominator is {d}, so every piece is one of {d} equal parts. When the bottom numbers match, we keep the bottom number and only add or subtract the top numbers.")
    for _ in range(rnd.randint(7, 9)):
        d = rnd.choice([4, 5, 6, 8, 10]); a, b = rnd.randint(1, d // 2), rnd.randint(1, d // 2 - 0)
        op = rnd.choice(["plus", "minus"]); b = min(b, a) if op == "minus" else b
        r = a + b if op == "plus" else a - b; n = student()
        T_(f"{n}, what is {fr(a, d)} {op} {fr(b, d)}?")
        ok = rnd.random() < 0.7; ans = r if ok else r + rnd.choice([1, -1]) if r > 1 else r + 1
        S_(n, f"{NUM.get(ans, ans)} {ORD[d]}." if ans != 1 else f"one {ORD[d][:-1]}.")
        feedback(ok, f"We keep the {ORD[d][:-1]} and {'add' if op == 'plus' else 'subtract'} {NUM.get(a, a)} and {NUM.get(b, b)} to get {NUM.get(r, r)}.",
                 f"The bottom number stays {d}, and the top numbers {NUM.get(a, a)} {op} {NUM.get(b, b)} give {NUM.get(r, r)}, not {NUM.get(ans, ans)}.", f"{NUM.get(r, r)} {ORD[d]}")

def block_decimals():
    T_("Next, decimals. The digits after the point are tenths, hundredths and so on, and we always line up the points before we add. Think of the point as a fence that does not move.")
    for _ in range(rnd.randint(7, 9)):
        x, y = rnd.randint(1, 9) + rnd.randint(1, 9) / 10, rnd.randint(1, 9) + rnd.randint(1, 9) / 10; n = student(); r = round(x + y, 1)
        T_(f"{n}, add {x} and {y}. Tell me the total.")
        ok = rnd.random() < 0.7; ans = r if ok else round(r + rnd.choice([0.1, -0.1, 1]), 1)
        S_(n, f"{ans}.")
        feedback(ok, f"Tenths add to tenths, and any carry goes into the ones, so the total is {r}.", f"Check the tenths column first. The tenths add up with a carry, so the correct total is {r}.", r)

def block_percent():
    T_("Percentages mean parts of one hundred. Ten percent is one tenth, twenty five percent is one quarter, and fifty percent is one half. So we can often find a percentage by dividing.")
    for _ in range(rnd.randint(7, 9)):
        p = rnd.choice([10, 20, 25, 50]); amt = rnd.choice([40, 60, 80, 120, 200]); r = int(amt * p / 100); n = student()
        T_(f"{n}, what is {p} percent of {amt}?")
        ok = rnd.random() < 0.7; ans = r if ok else r + rnd.choice([5, 10, -5])
        S_(n, f"{ans}.")
        feedback(ok, f"{p} percent of {amt} is {amt} times {p} over one hundred, which is {r}.", f"Divide {amt} by {int(100 / p)} for {p} percent, and that gives {r}.", r)

def block_words():
    T_("Word problems. Read the problem slowly, underline the numbers, and decide whether you need to add, subtract, multiply or divide before you calculate.")
    items = ["pens", "notebooks", "apples", "tickets", "stickers"]
    for _ in range(rnd.randint(6, 8)):
        item = rnd.choice(items); c, k = rnd.randint(3, 12), rnd.randint(3, 9); n = student(); r = c * k
        T_(f"A shop sells {item} for {c} rupees each. {n}, how much do {k} {item} cost, and which operation did you choose?")
        ok = rnd.random() < 0.7; ans = r if ok else r + rnd.choice([c, -c, 10])
        S_(n, f"I multiplied, so it is {ans} rupees.")
        feedback(ok, f"Multiplying is right because each of the {k} {item} costs the same, {c} times {k} is {r}.", f"Multiplication is the right operation, but {c} times {k} is {r}.", r)

def block_geometry():
    T_("Now some geometry. The perimeter is the distance around a shape, so we add all the sides. The area is the space inside, so for a rectangle we multiply the length by the width.")
    for _ in range(rnd.randint(6, 8)):
        l, w = rnd.randint(3, 12), rnd.randint(2, 9); n = student(); kind = rnd.choice(["perimeter", "area"]); r = 2 * (l + w) if kind == "perimeter" else l * w
        T_(f"A rectangle is {l} centimetres long and {w} wide. {n}, what is its {kind}?")
        ok = rnd.random() < 0.7; ans = r if ok else r + rnd.choice([l, w, -2])
        S_(n, f"{ans}.")
        why = f"Add all four sides, two times {l} plus two times {w}, to get {r}." if kind == "perimeter" else f"Length times width, {l} times {w}, is {r} square centimetres."
        feedback(ok, why, f"Remember what {kind} measures. {why}", r)

BLOCKS = [block_fractions, block_decimals, block_percent, block_words, block_geometry]

# ---- opening ----
T_("Hello everyone, welcome to today's maths class. Good evening, Mia. Good evening, Omar. I can see Zed and Lina have joined too.")
for n, g in (("Mia", "Hello teacher."), ("Omar", "Good evening."), ("Zed", "Hi."), ("Lina", "Hello, I am here.")): S_(n, g)
T_("Before we begin, is anyone new today who would like to introduce themselves?")
S_("Lina", "Yes, I am Lina and this is my second class.")
T_("Welcome, Lina, we are glad you are here. Today we are going to practise fractions, decimals, percentages, word problems and a little geometry, and at the end we will recap and I will set homework.")
T_("First, a quick reminder of last week. We learned that a fraction names equal parts of a whole. Does anyone remember what the bottom number tells us?")
S_("Omar", "It tells how many equal parts the whole is cut into.")
T_("Exactly right, Omar, the denominator counts the equal parts. Let us begin.")

# ---- body: distinct blocks until the target length is reached (estimated at ~150 words per minute) ----
def words(): return sum(len(t.split()) for _, _, t, _ in lines)
i = 0
special_done = set()
while words() / 150.0 < TARGET_MIN - 3.5:
    BLOCKS[i % len(BLOCKS)](); i += 1
    if i == 3 and "q" not in special_done:
        special_done.add("q")
        S_("Zed", "Teacher, why do we keep the denominator the same when we add fractions? I thought we add everything.")
        T_("That is a thoughtful question, Zed. Imagine slices of the same pizza. Two quarters and one quarter are three quarters, because the slice size stays the same. If you added the bottoms you would change the size of the slices, and that would make the pieces unequal.")
        T_("Can you tell me in your own words why the slice size has to stay the same?")
        S_("Zed", "Because the pieces must be equal parts, so only the number of pieces changes.")
        T_("Excellent explanation, that is exactly the idea.")
    if i == 6 and "e" not in special_done:
        special_done.add("e")
        T_("Time for a spot the mistake exercise. A student wrote that three fifths plus one fifth equals four tenths. Mia, what went wrong?")
        S_("Mia", "They added the bottom numbers as well.")
        T_("Correct, Mia. Five plus five is ten, but the denominator should stay five, so the answer is four fifths. Notice how the answer would be smaller than it should be if the pieces changed size.")
    if i == 9 and "r" not in special_done:
        special_done.add("r")
        T_("Let us pause for a short review. Tell me one thing you have learned today, and one thing that still feels tricky.")
        S_("Lina", "I learned that percentages are parts of a hundred, and tricky for me is decimals with carrying.")
        T_("Thank you, Lina. We will practise carrying once more, slowly, before we finish.")

# ---- closing ----
T_("We are nearly at the end, so let us recap what we covered today. We added and subtracted fractions with the same denominator, lined up decimal points, found percentages of amounts, chose operations for word problems, and measured perimeter and area.")
T_("Your homework is exercise nine on page forty two, questions one to six, and write one sentence for each explaining which operation you used and why.")
T_("Next class we will start fractions with different denominators, so please bring one example of a fraction you see at home. Does anyone have a question before we finish?")
S_("Mia", "No, thank you teacher.")
T_("Thank you everyone, great effort today. See you next week, goodbye.")
for n in ("Omar", "Zed"): S_(n, "Goodbye teacher.", 0.5)

print(f"{len(lines)} utterances, about {words()} words, estimated {words() / 150:.1f} min", flush=True)

# ---- synthesis ----
work = Path(tempfile.mkdtemp(prefix="varied_"))
def synth(i):
    sp, voice, text, _ = lines[i]
    aiff, wav = work / f"u{i:04d}.aiff", work / f"u{i:04d}.wav"
    subprocess.run(["say", "-v", voice, "-r", "158" if voice == T else "172", "-o", str(aiff), text], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(aiff), "-ar", "16000", "-ac", "1", str(wav)], check=True)
    return wav
with ThreadPoolExecutor(4) as ex: wavs = list(ex.map(synth, range(len(lines))))

def dur(p): return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)]))
sil = {}
def silence(sec):
    key = round(sec, 1)
    if key not in sil:
        p = work / f"sil_{key}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", str(key), str(p)], check=True)
        sil[key] = p
    return sil[key]
manifest, t, concat = [], 0.0, []
for (sp, voice, text, pause), w in zip(lines, wavs):
    d = dur(w); manifest.append({"start": round(t, 2), "end": round(t + d, 2), "speaker": sp, "text": text})
    concat += [w, silence(pause)]; t += d + round(pause, 1)
(work / "list.txt").write_text("\n".join(f"file '{p}'" for p in concat))
audio = work / "all.wav"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"), "-c", "copy", str(audio)], check=True)
total = dur(audio)
out = OUT / "varied_40min.mp4"
subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x1d2b3a:s=640x360:r=5", "-i", str(audio), "-t", f"{total:.2f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "35", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "48k", "-shortest", str(out)], check=True)
(OUT / "varied_40min.manifest.json").write_text(json.dumps({"duration_s": round(total, 2), "utterances": manifest}, indent=1))
print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {total / 60:.1f} min) and manifest with {len(manifest)} utterances")
