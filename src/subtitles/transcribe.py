#!/usr/bin/env python3
"""Offline Whisper transcription: video -> <stem>.<lang>.srt.

Run with the venv made by tools/setup_whisper.sh:
    ~/.local/share/ksync/whisper-venv/bin/python transcribe.py VIDEO OUT_DIR

Standalone on purpose: imports nothing from kSync. Progress is printed as JSON
lines on stdout. faster_whisper is imported inside main() so the pure helpers
(cue grouping, SRT formatting) can be unit-tested under any python.
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time

MAX_LINE_CHARS = 42
MAX_LINES = 2
MAX_CUE_SECONDS = 6.0
MIN_CUE_SECONDS = 1.0
GAP_BREAK_SECONDS = 0.4
HARD_GAP_SECONDS = 1.0
SENTENCE_END = (".", "!", "?", "…", "。", "！", "？")
COMMA_END = (",", ";", ":", "，", "、", "；")
MODEL_DIR = os.path.expanduser("~/.local/share/ksync/whisper-models")


# ---------------------------------------------------------------- pure helpers

def format_timestamp(seconds):
    """Seconds -> HH:MM:SS,mmm."""
    ms = int(round(max(0.0, seconds) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def wrap_text(words, max_chars=MAX_LINE_CHARS, max_lines=MAX_LINES):
    """Split a list of word strings into at most max_lines lines of <= max_chars.

    Returns a list of lines, or None if it cannot fit.
    """
    text = " ".join(words)
    if len(text) <= max_chars:
        return [text]
    if max_lines < 2 or any(len(w) > max_chars for w in words):
        return None
    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        if len(a) > max_chars or len(b) > max_chars:
            continue
        # prefer balanced lines; small bonus for breaking after punctuation
        score = abs(len(a) - len(b)) - (6 if a.endswith(COMMA_END + SENTENCE_END) else 0)
        if best is None or score < best[0]:
            best = (score, [a, b])
    return best[1] if best else None


def _fits(words):
    if not words:
        return True
    if words[-1]["end"] - words[0]["start"] > MAX_CUE_SECONDS:
        return False
    return wrap_text([w["word"] for w in words]) is not None


def _best_break(words):
    """Index (exclusive end) at which to cut a full cue, preferring sentence
    punctuation, then commas, then gaps > 0.4 s. Falls back to all words."""
    n = len(words)
    min_end = words[0]["start"] + MIN_CUE_SECONDS
    cands = [i for i in range(1, n) if words[i - 1]["end"] >= min_end or i >= max(1, n // 2)]
    for pred in (
        lambda i: words[i - 1]["word"].endswith(SENTENCE_END),
        lambda i: words[i - 1]["word"].endswith(COMMA_END),
        lambda i: words[i]["start"] - words[i - 1]["end"] > GAP_BREAK_SECONDS,
    ):
        hits = [i for i in cands if pred(i)]
        if hits:
            return hits[-1]
    return n


def group_words(words):
    """Group [{"word","start","end"}] into cues [{"start","end","lines"}].

    Cues have <= 2 lines of <= 42 chars, <= 6 s, >= 1 s where possible, and
    never overlap.
    """
    # Whisper marks a new word with a leading space. A piece without one that starts
    # with punctuation ("%", ".3", "-unquote") belongs to the word before it.
    glued = []
    for w in words:
        raw = w["word"]
        text = raw.strip()
        if not text:
            continue
        if glued and not raw[:1].isspace() and not text[0].isalnum():
            glued[-1]["word"] += text
            glued[-1]["end"] = max(glued[-1]["end"], float(w["end"]))
            continue
        glued.append({"word": text, "start": float(w["start"]), "end": float(w["end"])})
    words = glued
    for w in words:
        if w["end"] < w["start"]:
            w["end"] = w["start"]
    cues_words = []
    cur = []
    for w in words:
        if cur and w["start"] - cur[-1]["end"] > HARD_GAP_SECONDS:
            cues_words.append(cur)
            cur = []
        cur.append(w)
        while not _fits(cur) and len(cur) > 1:
            k = _best_break(cur[:-1])
            cues_words.append(cur[:k])
            cur = cur[k:]
        if (
            len(cur) > 1
            and w["word"].endswith(SENTENCE_END)
            and cur[-1]["end"] - cur[0]["start"] >= MIN_CUE_SECONDS
        ):
            cues_words.append(cur)
            cur = []
    if cur:
        cues_words.append(cur)

    cues = []
    for cw in cues_words:
        lines = wrap_text([w["word"] for w in cw]) or [" ".join(w["word"] for w in cw)]
        cues.append({"start": cw[0]["start"], "end": cw[-1]["end"], "lines": lines})

    # enforce minimum length (without overlapping the next cue)
    for i, c in enumerate(cues):
        nxt = cues[i + 1]["start"] if i + 1 < len(cues) else None
        if c["end"] - c["start"] < MIN_CUE_SECONDS:
            c["end"] = c["start"] + MIN_CUE_SECONDS
        if nxt is not None and c["end"] > nxt:
            c["end"] = nxt
    for i in range(len(cues) - 1):
        if cues[i + 1]["start"] < cues[i]["end"]:
            cues[i + 1]["start"] = cues[i]["end"]
    for c in cues:
        if c["end"] <= c["start"]:
            c["end"] = c["start"] + 0.001
    return cues


def format_srt(cues):
    out = []
    for i, c in enumerate(cues, 1):
        out.append(str(i))
        out.append("%s --> %s" % (format_timestamp(c["start"]), format_timestamp(c["end"])))
        out.extend(c["lines"])
        out.append("")
    return "\n".join(out) + ("\n" if out else "")


def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------------------------------------------------------------------- helpers

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def fail(message):
    emit({"error": message})
    sys.exit(1)


def has_audio(video):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
             "stream=index", "-of", "csv=p=0", video],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return True  # cannot check; let Whisper try
    return r.returncode != 0 or bool(r.stdout.strip())


def preload_cuda_libs():
    """Load pip-installed cuBLAS/cuDNN so CTranslate2 can find them."""
    import ctypes
    import site
    roots = list(site.getsitepackages())
    for pattern in ("nvidia/cublas/lib/libcublasLt.so.12", "nvidia/cublas/lib/libcublas.so.12",
                    "nvidia/cuda_nvrtc/lib/libnvrtc.so.12", "nvidia/cudnn/lib/libcudnn.so.9"):
        for root in roots:
            for p in glob.glob(os.path.join(root, pattern)):
                try:
                    ctypes.CDLL(p, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    pass


def transcribe(video, language, model_name, device):
    from faster_whisper import WhisperModel
    compute = "float16" if device == "cuda" else "int8"
    model = WhisperModel(model_name, device=device, compute_type=compute,
                         download_root=MODEL_DIR)
    segments, info = model.transcribe(
        video, language=language, vad_filter=True, word_timestamps=True)
    duration = float(info.duration or 0) or None
    words = []
    for seg in segments:
        for w in seg.words or []:
            words.append({"word": w.word, "start": w.start, "end": w.end})
        if duration:
            emit({"progress": round(min(1.0, seg.end / duration), 3)})
    return words, info.language


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("out_dir")
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--language", default="auto")
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    a = ap.parse_args(argv)

    if not os.path.isfile(a.video):
        fail("That video file could not be found.")
    if not has_audio(a.video):
        fail("This video has no sound to transcribe.")
    os.makedirs(a.out_dir, exist_ok=True)
    started = time.time()
    language = None if a.language == "auto" else a.language

    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        fail("The transcription tools are not installed. Run tools/setup_whisper.sh.")

    devices = ["cuda", "cpu"] if a.device == "auto" else [a.device]
    words = lang = used = None
    last_err = None
    for dev in devices:
        try:
            if dev == "cuda":
                preload_cuda_libs()
            words, lang = transcribe(a.video, language, a.model, dev)
            used = dev
            break
        except Exception as e:  # CUDA missing/broken -> try the next device
            last_err = e
    if used is None:
        fail("Transcription failed: %s" % (str(last_err).splitlines() or ["unknown error"])[0][:200])

    cues = group_words(words)
    if not cues:
        fail("No speech was found in this video.")
    lang = (lang or "und")[:2]
    name = "%s.%s.srt" % (os.path.splitext(os.path.basename(a.video))[0], lang)
    write_atomic(os.path.join(a.out_dir, name), format_srt(cues))
    emit({"done": name, "language": lang, "device": used,
          "seconds": round(time.time() - started, 1)})


if __name__ == "__main__":
    main()
