# Rendering: from `04_script.json` to `final.mp4`

Voice, scenes and sound, rendered with [HyperFrames](https://hyperframes.heygen.com). The `/make-video` workflow runs these steps; `./setup.sh` does the one-time setup.

## One-time setup (about 10 minutes)

Run this **inside the project folder** (the one that contains `environment.yml`):

```bash
conda env create -f environment.yml
```

- `EnvironmentFileNotFound`: you are in the wrong folder. `cd` into the project folder first.
- `prefix already exists`: the environment is already installed. Nothing to do.
- `conda: command not found`: install Miniconda or Anaconda first.

This creates a conda environment called `video` with Node 22+, FFmpeg and Python. Every command below runs inside it through `render/env.sh`, which works even when conda is not activated (for example in the Claude desktop app). The first voiceover downloads the voice model (about 27 MB); the first render downloads HyperFrames' browser and fonts.

## Steps

Replace `<slug>` with the run folder name. The `/make-video` workflow runs these in order.

**1. Voiceover** (needs `runs/<slug>/04_script.json`):

```bash
render/env.sh python render/voiceover.py runs/<slug>
```

Writes `audio/scene_NN.wav`, `audio/timing.json` (when each sentence starts and ends) and `audio/subtitles.srt`. Each sentence is voiced separately, so subtitles and shots match the voice exactly; unchanged sentences are reused on the next run. Options: `--voice af_nova` (default, chosen by the team), `--speed 0.95` (default). Exit code 2 means the total is more than 15% away from the script's target.

**2. Storyboard** (the `storyboard` agent) writes `05_storyboard.json`; check it with `python3 .claude/skills/make-video/check_storyboard.py runs/<slug>`.

**3. Scenes** (one `scene-builder` agent per scene) write `scenes/scene_NN/scene.html`. Check one scene without rendering:

```bash
render/env.sh python render/render.py runs/<slug> --scene 3 --check-only
```

**4. Render and sound**:

```bash
render/env.sh python render/render.py runs/<slug>
```

For each scene it places the scene's fragment into `templates/film/shell.html` with the storyboard's shot timing and palette, runs `hyperframes check`, renders it, joins all scenes, then `render/sound.py` adds a synthesised music bed (the storyboard's `music.mood`, lowered under the voice) and the shots' sound effects. Output: **`runs/<slug>/final.mp4`** (1920×1080, H.264 + AAC).

- `--scene 3`: re-render only scene 3, then join and mix again if every scene is rendered.
- `--draft`: faster, lower-quality render for previews.
- `--no-music`: voice and sound effects only, no music bed.
- It stops at the first scene that fails `hyperframes check` and prints why.

## Narration voice

The default voice is Kokoro: free and local. For a more natural voice, set `VOICE_ENGINE=google` in `.env` (copy `.env.example`) to use Google Cloud Text-to-Speech's Chirp 3 HD voices, or a cloned voice with `GOOGLE_VOICE_CLONING_KEY` (Google's Instant Custom Voice, allow-listed projects only). It needs a Google Cloud project with billing and the Text-to-Speech API enabled, and a one-time `gcloud auth application-default login`. Pricing at the time of writing: Chirp 3 HD free for the first million characters a month, then about 30 dollars per million; cloned voices about 60 dollars per million (a 7-minute film is about 6,500 characters). If Google cannot be reached, `voiceover.py` uses Kokoro for the whole film and says so. Changing the voice re-voices every sentence.

## Where things go

| Path | What |
|---|---|
| `runs/<slug>/audio/` | Voiceover files, `timing.json` and `subtitles.srt` |
| `runs/<slug>/scenes/` | Scene fragments from the scene builders (the film's source) |
| `runs/<slug>/build/` | One HyperFrames project and MP4 per scene, plus the sound files |
| `runs/<slug>/final.mp4` | The finished video |

Runs stay on your computer: `runs/` is not part of the repository. A finished example is in `examples/snow-white/`.
