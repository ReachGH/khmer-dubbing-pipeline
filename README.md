# ![Khmer Dubbing Pipeline for Cyberpunk 2077](docs/hero.svg)

<p align="center">
  <a href="#how-it-works">🎙️ How it works</a> ·
  <a href="#setup-on-windows">🛠️ Setup</a> ·
  <a href="#first-run">▶️ First run</a> ·
  <a href="#results">📊 Results</a> ·
  <a href="#credits">🤝 Credits</a>
</p>

Turn spoken English dialogue into Khmer voiceovers while keeping the game’s subtitles, animations, and scene timing intact. This Windows command-line tool covers the **Nomad, Streetkid, and Corpo openings** of *Cyberpunk 2077*.

The challenge is keeping the performance natural. A joke can lose its punchline if the voice cuts out early. A long reply can talk over the next character. The runner checks each take against the original recording and saves the ones that pass.

## How it works

| Stage | What the runner does |
| --- | --- |
| 🎬 [Find dialogue](pipeline/discover.py) | Reads scenes from your local game with WolvenKit, matches subtitle text to voice files, and decodes audio with vgmstream. |
| 💬 [Translate](pipeline/translate.py) | Accepts your Khmer script or sends selected lines with scene context to an LLM when you opt in. [Local multilingual Whisper](pipeline/english.py) handles missing subtitles and explicitly flagged lines. It detects the spoken language and prepares English text for translation when needed. |
| 🎙️ [Record or synthesize](pipeline/voices.py) | Uses your own WAV files or generates Khmer speech on your GPU with VoxPocket and approved voice references. |
| 🎚️ [Check timing](pipeline/render.py) | Flags silence, possible cutoffs, and timing problems. The final decoded speech must be within 1.25 seconds of the original speech duration. Retries are limited. Saved takes can be reused when dialogue repeats. |
| 📦 [Verify the archive](pipeline/archive.py) | Packages audio replacements, then unpacks and decodes them to check sample counts and timing metadata. |

### Why check speech length?

![Illustrative waveforms showing an English line, a Khmer take ending too early, and a replacement that fits the scene](docs/timing.svg)

Padding a two-second performance with silence can make a nine-second file. The listener still hears seven empty seconds. The runner checks how long the **speech** lasts before fitting the **file** to the original sample count. Listen to the previews to judge meaning and delivery.

> [!IMPORTANT]
> This repository contains source code only. Keep game assets, scripts, recordings, model weights, tools, and credentials in private local storage. Translation with `--send` and repairs with `--luna-paraphrase` send text and context to the configured online model. Both are optional.

## Setup on Windows

Use Python 3.12 and a local Cyberpunk 2077 install. Automatic speech generation requires a compatible NVIDIA GPU, CUDA-enabled PyTorch and bfloat16 support. For rendering from your own WAVs, the Python audio dependencies suffice.

```powershell
py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install numpy scipy soundfile faster-whisper huggingface_hub
& $py .\pipeline\dub.py --help
```

For GPU synthesis, install the matching CUDA build of PyTorch and torchaudio from the [PyTorch installer](https://pytorch.org/get-started/locally/), then install the VoxCPM 1.5 runtime in the same environment with `& $py -m pip install "voxcpm==1.5.0"`. Use the original 44.1 kHz VoxPocket checkpoint described below. Later model versions can require different inference APIs or timing settings.

Set up these user-supplied files under the repository's ignored `local-assets` directory.

| Local path | Where to obtain it |
| --- | --- |
| `WolvenKit/WolvenKit.CLI.exe` | Extract the [WolvenKit CLI release](https://github.com/WolvenKit/WolvenKit/releases) with its companion files. |
| `vgmstream/vgmstream-cli.exe` | Extract the [vgmstream Windows CLI release](https://github.com/vgmstream/vgmstream/releases) with its companion files. |
| `wem-encoder/wav2wem.py` | Get the [kamus1 WEM encoder](https://github.com/kamus1/wem-encoder/tree/v0.1.0) source and place its Windows `encode.exe` in that checkout's `build` directory. Follow the upstream release instructions to verify the binary. |
| `models/whisper-small/` | Download the multilingual [faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) snapshot for subtitle fallback. Place `model.bin` and its companion files directly in this folder. |
| `models/km/` | Download the [Khmer Whisper CTranslate2 model](https://huggingface.co/PhanithLIM/whisper-small-khmer-ct2) for local speech review. |
| `models/voice/` | Download the [VoxPocket-TTS-Khmer](https://huggingface.co/muyleanging/VoxPocket-TTS-Khmer) checkpoint under `checkpoints/final-43200`, then put that checkpoint's contents directly in `models/voice/`. |

You can set the absolute tool paths with `DUB_WOLVENKIT`, `DUB_VGMSTREAM`, and `DUB_WEM_TOOLS`. The last one points to the encoder checkout directory. For the optional online translation step, install and sign in to the [Codex CLI](https://developers.openai.com/codex/cli/) and put it on your PATH. Set `DUB_TRANSLATION_MODEL` or `DUB_REPAIR_MODEL` to select a model available to your account. Omit them to use the CLI's default model.

## First run

### 1. Choose a route and voice variant

Run from the repository root in PowerShell.

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py .\pipeline\dub.py --project MyDub init
```

In `pipeline/Projects/MyDub/Plan.json`, set `variant` to `female` (default) or `male`. Use a separate project for each variant. Choose `nomad`, `streetkid`, or `corpo` and replace the game path below. The 60-second budget counts authored dialogue sections, including alternate branches, so gameplay time will vary.

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py .\pipeline\dub.py --project MyDub auto --opening nomad --seconds 60 --game "C:\Games\Cyberpunk 2077" --english
& $py .\pipeline\dub.py --project MyDub status
```

### Updating an existing project

Install the multilingual model above and rerun the `english` stage for your project.

```powershell
& $py ./pipeline/dub.py --project MyDub english
```

The runner checks the cache against the audio hash and model version and recomputes legacy Whisper results as needed. It keeps the original-language transcript for automatic voice references. If a fallback transcript changes, review the associated Khmer script or recording override before rendering again. Existing Khmer scripts and recordings are preserved. The private Act 1 queue and its reset data are outside this public release.

### 2. Prepare the Khmer script

Add reviewed Khmer scripts under `pipeline/Projects/MyDub/Dialogue/<section>.txt`. Each line is `LINE_ID|Khmer text`. The status command lists source lines and IDs, and `Manifest.json` gives each line's section. To draft missing translations through Codex instead, explicitly request a send.

```powershell
& $py .\pipeline\dub.py --project MyDub translate --send --missing --available
```

### 3. Choose a voice or supply a recording

For local speech synthesis, put a mono 48 kHz PCM16 WAV you have permission to use in the project's `References` folder. Add an entry to `cast` in `Plan.json` keyed by the exact speaker label. Replace the example basename and transcript with your own.

```json
{
  "SpeakerName": {
    "reference": "my-reference.wav",
    "transcript": "These are the words spoken in my reference.",
    "permission_confirmed": true
  }
}
```

To use a recorded replacement instead of synthesizing one, place it at `Overrides/<line-id>.wav` inside the project. Use only voice recordings you have permission to process. Automatic use of source voice references requires an explicit per-speaker opt-in with `allow-voices`.

### 4. Render and package

```powershell
& $py .\pipeline\dub.py --project MyDub render
& $py .\pipeline\dub.py --project MyDub pack
```

Render is local by default. `--luna-paraphrase` opts into online timing repairs and sends the current Khmer line with scene context.

### Pause and resume

To pause translation or rendering, run `pause-render` in another terminal. Rerun the same stage with `--resume` once it exits. The online stage can also wait for a reported usage reset and retry the saved request.

Use `status`, `RenderReview.json` and `Previews` to inspect coverage and remaining holds before packaging. Verified archives are saved in `Packages` within the project. Installation and playback testing are separate steps.

## Results

**Public runner** · A Windows test used a generated WAV to verify the recording override, WEM encoding and decoding, exact sample counts, and archive packing and unpacking.

**Original project** · These results come from the larger private setup. The Act 1 inventory and batch data are outside this release.

| What was tested | Result |
| --- | --- |
| Dialogue discovery | Cataloged **30,539 unique voice files** across candidate Act 1 scenes. This counts files found, not completed dubs. |
| Translation reuse | An offline replay of 4,972 entries reduced requests from 1,971 to 521 using mocked model replies. |
| Recovery | The runner recognized 4,861 previously saved render entries after an update. |
| Audio compatibility | Seven clips retained their loop markers and sample counts after encoding and decoding. Opening-route audio also played in game. |

## Credits

Built by **[ReachGH](https://github.com/ReachGH)**. Thanks to the developers and model authors behind the tools used here.

| Contribution | Project and authors |
| --- | --- |
| Khmer speech synthesis | [VoxPocket-TTS-Khmer by muyleanging](https://huggingface.co/muyleanging/VoxPocket-TTS-Khmer) · [VoxCPM by OpenBMB](https://github.com/OpenBMB/VoxCPM) · [PyTorch](https://pytorch.org/) |
| Speech recognition | [Whisper by OpenAI](https://github.com/openai/whisper) · [faster-whisper by SYSTRAN](https://github.com/SYSTRAN/faster-whisper) · [Khmer checkpoint by PhanithLIM](https://huggingface.co/PhanithLIM/whisper-small-khmer-ct2) |
| Optional translation and timing edits | [OpenAI Codex CLI](https://github.com/openai/codex) |
| Game archives and audio | [WolvenKit](https://github.com/WolvenKit/WolvenKit) · [vgmstream](https://github.com/vgmstream/vgmstream) · [WEM encoder by kamus1](https://github.com/kamus1/wem-encoder) |

*Cyberpunk 2077* is developed by CD PROJEKT RED. This is an independent fan project. Each external tool and model has its own license and terms of use.
