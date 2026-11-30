"""Voiceover stage: turn runs/<slug>/04_script.json into one audio file per scene.

Usage (from the repo root):
    render/env.sh python render/voiceover.py runs/<slug> [--engine auto|kokoro|google] [--language en|es|fr|zh] [--voice af_nova] [--speed 0.95] [--min-seconds 420]

For each scene it speaks the narration one sentence at a time, measures each sentence, and joins them
with short pauses into runs/<slug>/audio/scene_NN.wav. Sentence start and end times go
to runs/<slug>/audio/timing.json so captions match the voice exactly. Sentences whose
text has not changed are not spoken again.

Voices:
  - kokoro (default): HyperFrames' local text-to-speech, free, runs on the Mac.
  - google: Google Cloud Text-to-Speech, Chirp 3 HD voices (for example en-US-Chirp3-HD-Charon),
    or a cloned voice when GOOGLE_VOICE_CLONING_KEY is set (Instant Custom Voice, allow-listed
    Google Cloud projects only). Turned on by VOICE_ENGINE=google in the repo's .env (see
    .env.example); it signs in with `gcloud auth application-default login`. If Google cannot be
    reached, the whole film falls back to Kokoro, so one film never mixes two voices.

The measured audio length is the scene length. Exit code 2 means the total is more than
15% away from the script's target (the sum of duration_sec), or below --min-seconds (the film's
hard minimum, 420 for a 7-minute film), so the script needs trimming or padding.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HF = ["npx", "--yes", "hyperframes@0.8.140"]
LEAD_IN_S = 0.4   # silence before the voice starts
PAUSE_S = 0.3     # silence between sentences
TAIL_S = 0.6      # silence after the voice ends
RATE = 48000
TOLERANCE = 0.15
REPO = Path(__file__).resolve().parent.parent
GOOGLE_API = os.environ.get("GOOGLE_TTS_ENDPOINT", "https://texttospeech.googleapis.com")


def load_env():
    """Settings from the repo's .env (KEY=value lines); real environment variables win."""
    env = {}
    path = REPO / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith(("GOOGLE_", "VOICE_"))})
    return env


class GoogleVoice:
    """Google Cloud Text-to-Speech: a Chirp 3 HD voice, or a cloned voice from a voice cloning key."""

    def __init__(self, env):
        self.project = env.get("GOOGLE_CLOUD_PROJECT", "")
        self.voice = env.get("GOOGLE_TTS_VOICE", "en-US-Chirp3-HD-Charon")
        self.clone_key = env.get("GOOGLE_VOICE_CLONING_KEY", "")
        self.language = env.get("GOOGLE_TTS_LANGUAGE", "en-US")
        self.rate = float(env.get("GOOGLE_TTS_SPEAKING_RATE", "1.0"))
        self.token = env.get("GOOGLE_ACCESS_TOKEN") or self._token()
        self.name = "google-clone" if self.clone_key else f"google:{self.voice}"

    @staticmethod
    def _token():
        out = subprocess.run(["gcloud", "auth", "application-default", "print-access-token"],
                             capture_output=True, text=True, timeout=60)
        if out.returncode != 0 or not out.stdout.strip():
            raise RuntimeError("no Google sign-in (run: gcloud auth application-default login)")
        return out.stdout.strip()

    def speak(self, text, out_path):
        audio = {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000, "speakingRate": self.rate}
        if self.clone_key:  # Instant Custom Voice (v1beta1, allow-listed projects)
            url = f"{GOOGLE_API}/v1beta1/text:synthesize"
            body = {"input": {"text": text}, "audioConfig": audio,
                    "voice": {"language_code": self.language, "voice_clone": {"voice_cloning_key": self.clone_key}}}
        else:
            url = f"{GOOGLE_API}/v1/text:synthesize"
            body = {"input": {"text": text}, "audioConfig": audio, "voice": {"languageCode": self.language, "name": self.voice}}
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json; charset=utf-8"}
        if self.project:
            headers["x-goog-user-project"] = self.project
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Google Text-to-Speech said {e.code}: {e.read().decode(errors='replace')[:300]}")
        out_path.write_bytes(base64.b64decode(data["audioContent"]))  # LINEAR16 comes back as a WAV file


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def silence(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"anullsrc=r={RATE}:cl=mono",
                    "-t", f"{seconds:.3f}", str(path)], check=True)


# Free local Kokoro voices per film language (Nova chosen by the team for English).
LANGUAGE_VOICES = {"en": "af_nova", "es": "ef_dora", "fr": "ff_siwis", "zh": "zf_xiaobei"}


def sentences(text):
    # A sentence ends at . ! ? or … before a capital (accented ones too), a digit, a quote, or Spanish ¿ ¡.
    # Chinese ends a sentence at 。！？ (and a closing quote after it) with no space before the next one.
    text = re.sub(r"([。！？][”」』）]?)(?=\S)", "\\1\n", text.strip())
    parts = [q for p in text.split("\n") for q in re.split(r"(?<=[.!?…])\s+(?=[¿¡«\"'“0-9A-ZÀ-ÖØ-Þ])", p)]
    return [p.strip() for p in parts if p.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--engine", choices=["auto", "kokoro", "google"], default="auto",
                    help="auto: google when VOICE_ENGINE=google in .env, else kokoro")
    ap.add_argument("--language", choices=sorted(LANGUAGE_VOICES), default="en", help="film language: picks the Kokoro voice")
    ap.add_argument("--voice", default=None, help="Kokoro voice (default: Nova for English, Dora for Spanish, Siwis for French)")
    ap.add_argument("--speed", type=float, default=0.95)
    ap.add_argument("--min-seconds", type=float, default=0, help="hard minimum for the whole film")
    args = ap.parse_args()
    args.voice = args.voice or LANGUAGE_VOICES[args.language]

    run = Path(args.run_dir).resolve()
    script = json.loads((run / "04_script.json").read_text())
    audio_dir = run / "audio"
    parts_dir = audio_dir / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    lead, pause, tail = parts_dir / "lead.wav", parts_dir / "pause.wav", parts_dir / "tail.wav"
    silence(lead, LEAD_IN_S); silence(pause, PAUSE_S); silence(tail, TAIL_S)

    env = load_env()
    engine = args.engine if args.engine != "auto" else ("google" if env.get("VOICE_ENGINE", "").lower() == "google" else "kokoro")
    google = None
    if engine == "google":
        try:
            google = GoogleVoice(env)
            probe = parts_dir / "google-probe.wav"
            google.speak("Testing.", probe)
            duration(probe); probe.unlink()
            print(f"voice: Google Cloud Text-to-Speech ({google.name})")
        except Exception as e:  # one film never mixes two voices
            print(f"WARNING: Google voice unavailable ({e}); using the local Kokoro voice for the whole film.")
            google = None
    voice_id = google.name if google else f"{args.voice}|{args.speed}"  # Kokoro keys match earlier runs, so their sentences are reused

    timing = {"voice": google.name if google else args.voice, "speed": google.rate if google else args.speed, "scenes": {}}
    target_total = 0.0
    for scene in script["scenes"]:
        name = f"scene_{int(scene['id']):02d}"
        target_total += float(scene.get("duration_sec", 0))
        files, lines, t = [lead], [], LEAD_IN_S
        for i, text in enumerate(sentences(scene["narration"])):
            key = hashlib.sha1(f"{voice_id}|{text}".encode()).hexdigest()[:10]
            raw, wav = parts_dir / f"{name}-{i:02d}-{key}.raw.wav", parts_dir / f"{name}-{i:02d}-{key}.wav"
            if not wav.exists():
                if google:
                    google.speak(text, raw)
                else:
                    subprocess.run(HF + ["tts", text, "-o", str(raw), "-v", args.voice, "-s", str(args.speed)],
                                   check=True, capture_output=True)
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-ar", str(RATE), "-ac", "1", str(wav)], check=True)
                raw.unlink()
            d = duration(wav)
            lines.append({"text": text, "start": round(t, 3), "end": round(t + d, 3)})
            files += [wav, pause]
            t += d + PAUSE_S
        files[-1] = tail
        concat = parts_dir / f"{name}.txt"
        concat.write_text("".join(f"file '{f.name}'\n" for f in files))
        out = audio_dir / f"{name}.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
                        "-c:a", "pcm_s16le", str(out)], check=True)
        d = round(duration(out), 3)
        timing["scenes"][name] = {"audio_file": str(out.relative_to(run.parent.parent)), "duration": d, "lines": lines}
        print(f"{name}: {d:.1f}s (target {scene.get('duration_sec')}s), {len(lines)} sentences")

    (audio_dir / "timing.json").write_text(json.dumps(timing, indent=2) + "\n")
    # Subtitle file for the whole film (scenes back to back), for players and uploads.
    def ts(x):
        h, rem = divmod(x, 3600); m, sec = divmod(rem, 60)
        return f"{int(h):02d}:{int(m):02d}:{int(sec):02d},{int(round((sec % 1) * 1000)) % 1000:03d}"
    srt, k, offset = [], 1, 0.0
    for name in sorted(timing["scenes"]):
        sc = timing["scenes"][name]
        for line in sc["lines"]:
            srt.append(f"{k}\n{ts(offset + line['start'])} --> {ts(offset + line['end'])}\n{line['text']}\n")
            k += 1
        offset += sc["duration"]
    (audio_dir / "subtitles.srt").write_text("\n".join(srt))
    total = sum(s["duration"] for s in timing["scenes"].values())
    off = (total - target_total) / target_total if target_total else 0
    print(f"total: {total:.1f}s vs script target {target_total:.0f}s ({off:+.0%})")
    if abs(off) > TOLERANCE:
        print(f"LENGTH {'LONG' if off > 0 else 'SHORT'}: ask the script writer to adjust; per-scene lengths are above.")
        sys.exit(2)
    if total < args.min_seconds:
        print(f"LENGTH SHORT: {total:.1f}s is below the {args.min_seconds:.0f}s minimum; ask the script writer to add "
              f"about {args.min_seconds - total + 10:.0f}s of narration from verified facts.")
        sys.exit(2)
    print("LENGTH OK")


if __name__ == "__main__":
    main()
