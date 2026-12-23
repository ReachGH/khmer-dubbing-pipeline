# Khmer Dubbing Pipeline

A Windows command-line pipeline for producing and validating Khmer voiceovers for the opening routes of Cyberpunk 2077. This source release includes the opening-route runner, from asset mapping through verified archive packaging.

## How it works

1. **Map and extract.** WolvenKit reads a selected lifepath from your local install. The runner matches scene dialogue to English subtitle records and voice paths. vgmstream decodes the selected WEMs to WAV.
2. **Translate.** The runner uses the game's English subtitle text and falls back to a local Whisper model for missing or manually flagged lines. You can edit Khmer scripts locally or explicitly send selected dialogue and scene context to a signed-in LLM through Codex CLI.
3. **Render and validate.** VoxPocket synthesizes speech on your GPU using approved references. The runner checkpoints translations and passing audio, reuses matching recordings, checks for silence and timing mismatches, and bounds retries. You can also supply your own recorded WAVs.
4. **Package.** The packer checks source sample counts and timing metadata, builds an audio-only archive, then unpacks and decodes the result for verification. Outputs go under the local project folder.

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
| `models/en/` | Download the [faster-whisper-tiny.en](https://huggingface.co/Systran/faster-whisper-tiny.en) snapshot for English fallback. |
| `models/km/` | Download the [Khmer Whisper CTranslate2 model](https://huggingface.co/PhanithLIM/whisper-small-khmer-ct2) for local speech review. |
| `models/voice/` | Download the [VoxPocket-TTS-Khmer](https://huggingface.co/muyleanging/VoxPocket-TTS-Khmer) checkpoint under `checkpoints/final-43200`, then put that checkpoint's contents directly in `models/voice/`. |

You can set the absolute tool paths with `DUB_WOLVENKIT`, `DUB_VGMSTREAM`, and `DUB_WEM_TOOLS`. The last one points to the encoder checkout directory. For the optional online translation step, install and sign in to the [Codex CLI](https://developers.openai.com/codex/cli/) and put it on your PATH. Set `DUB_TRANSLATION_MODEL` or `DUB_REPAIR_MODEL` to select a model available to your account. Omit them to use the CLI's default model.

## Process a short opening route

Run from the repository root in PowerShell. Replace the placeholder game path with your install location.

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py .\pipeline\dub.py --project MyDub auto --opening nomad --seconds 60 --game "C:\Games\Cyberpunk 2077" --english
& $py .\pipeline\dub.py --project MyDub status
```

Choose `nomad`, `streetkid`, or `corpo`. The time budget counts authored dialogue sections, including alternate branches. Set `variant` to `male` or `female` in `pipeline/Projects/MyDub/Plan.json` before extraction and use a different project for another variant.

Add reviewed Khmer scripts under `pipeline/Projects/MyDub/Dialogue/<section>.txt`. Each line is `LINE_ID|Khmer text`. The status command lists source lines and IDs, and `Manifest.json` gives each line's section. To draft missing translations through Codex instead, explicitly request a send.

```powershell
& $py .\pipeline\dub.py --project MyDub translate --send --missing --available
```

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

```powershell
& $py .\pipeline\dub.py --project MyDub render
& $py .\pipeline\dub.py --project MyDub pack
```

Render is local by default. `--luna-paraphrase` opts into online timing repairs and sends the current Khmer line with scene context. To pause translation or rendering, run `pause-render` in another terminal. Rerun the same stage with `--resume` once it exits. The online stage can also wait for a reported usage reset and retry the saved request. Use `status`, `RenderReview.json` and `Previews` to inspect coverage and remaining holds before packaging. Verified archives are saved in `Packages` within the project. Installation and playback testing are separate steps.

## Results from the original project

The source release was checked on Windows with a fresh project and a generated test WAV. It exercised the recorded-audio override path, WEM encoding and decoding, exact sample-count verification, and archive pack/unpack. The original project results below cover a different, full local setup.

- An offline replay of a 4,972-entry batch reduced translation requests from 1,971 to 521 using deduplication and mocked model replies.
- Seven WEM clips passed local encode/decode verification after fixing an assumption that every loop ends at the final sample. The encoder preserved the original loop markers and sample counts.
- A runner update recognized 4,861 saved render entries. The original project also produced playable opening-route audio.

Project folders, extracted dialogue, recordings, model weights, binaries, and credentials belong in ignored local storage. The original Act 1 inventory and private production state are outside this source release.

*Unofficial fan project. Independent of CD PROJEKT RED.*
