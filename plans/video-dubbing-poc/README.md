# video-dub — local video dubbing CLI

CLI + Python library: **subtitled video → Vietnamese dubbed video**, fully local.

Pipeline:
```
video + (optional sub) → Whisper ASR → LLM translate (length-aware)
                       → Supertonic TTS → align/trim → Demucs separate (optional)
                       → FFmpeg mix+mux → video-vi.mp4 + vn.srt
```

---

## Install

```bat
:: Windows
cd plans\video-dubbing-poc
install.bat
```
```bash
# Linux/macOS
cd plans/video-dubbing-poc
chmod +x install.sh && ./install.sh
```

Requirements: Python 3.10+, `uv`, `ffmpeg` on PATH, Supertonic WS server running at `ws://127.0.0.1:8765`.

API keys (optional, free tiers — see `.env.example`):
- `GROQ_API_KEY` — best translator (Groq llama-3.3-70b)
- `GEMINI_API_KEY` — alternative LLM
- `DEEPL_API_KEY` — classic MT
- (HuggingFace `HF_TOKEN` for diarization — disabled on Windows, see arch doc)

---

## Quick start

```bash
# Activate
.venv\Scripts\activate

# EN → VN, Whisper + Groq + Demucs (recommended)
video-dub video.mp4 --use-whisper --translator groq --audio-mode separated

# ZH → VN
video-dub video.mp4 video.srt --src-lang zh --translator groq

# Two-pass: review translation before TTS
video-dub video.mp4 --use-whisper --translator groq --review-only
# (edit  .video-dub/translation.json)
video-dub video.mp4 --use-whisper --translator groq --use-table --out final.mp4

# Multi-speaker via sub tags
video-dub video.mp4 video.srt --speaker-map "JOHN=M1,MARY=F2"

# Glossary to protect proper nouns
video-dub video.mp4 video.srt --glossary samples/glossary.json
```

---

## All CLI flags

| Flag | Default | Description |
|---|---|---|
| `--src-lang {en,zh,ja,ko,fr,de,es}` | `en` | Source language |
| `--translator {argos,google,deepl,ollama,gemini,groq}` | `argos` | MT backend |
| `--ollama-model NAME` | `qwen2.5:7b` | Ollama model |
| `--ollama-host URL` | `http://localhost:11434` | Ollama server |
| `--gemini-model NAME` | `gemini-2.0-flash-lite` | Gemini model |
| `--groq-model NAME` | `llama-3.3-70b-versatile` | Groq model |
| `--voice F1..M5` | `F1` | Default TTS voice |
| `--speaker-map "A=M1,B=F2"` | — | Override per-speaker voice |
| `--use-whisper` | off | Re-transcribe (recommended, overrides SRT) |
| `--whisper-model {tiny,base,small,medium,large-v3}` | `small` | Whisper size |
| `--refresh-whisper` | off | Force re-run Whisper even if cached |
| `--extract-sub` | off | Extract embedded SRT from video |
| `--glossary FILE` | — | Protect/force translate terms |
| `--merge` | off | Merge adjacent cues with small gap (rarely useful) |
| `--audio-mode {mute,duck,separated}` | `mute` | Original audio handling |
| `--review-only` | off | Stop after translate, dump `translation.json` |
| `--use-table` | off | Skip translate, load `translation.json` |
| `--out PATH` | `{name}-vi.mp4` | Output file |

---

## Recommended workflow

For YouTube/TikTok review with Groq (best quality):

```bash
# 1. First pass with Whisper + Groq + Demucs
video-dub video.mp4 --use-whisper --translator groq --audio-mode separated \
                    --voice F1 --review-only

# 2. Inspect/edit  .video-dub/translation.json  (or use the web editor)

# 3. Final render
video-dub video.mp4 --use-whisper --translator groq --audio-mode separated \
                    --use-table --out final.mp4
```

Total time on i5-10210U: ~5 min for 60s video (first run; ~2 min cached).

---

## Tuning constants (in `video_dub.py`)

| Constant | Value | Purpose |
|---|---|---|
| `SPEED_CAP` | 1.50 | Max TTS speed (avoid rushed) |
| `MAX_COMPRESS_RATIO` | 1.60 | Post-render rubberband cap |
| `VN_CHARS_PER_SEC_AT_DEFAULT` | 14.0 | Empirical VN speech rate |

Lower caps = more natural pace but more trim. Higher caps = less trim but rushed audio.

---

## Library API

```python
import asyncio, video_dub as vd

# 1. Sub (Whisper recommended)
vd.transcribe_with_whisper(video, work_dir/"whisper.srt", model_size="small", language="en")
segs = vd.load_srt(work_dir/"whisper.srt")

# 2. Compute effective slot (for speed estimate later)
vd.populate_effective_slot(segs)

# 3. Translate (length-aware with LLM)
tr = vd.make_translator("groq")  # or argos/gemini/ollama/google/deepl
for s in segs:
    if not s.skip:
        s.text_translated = tr.translate(s.text_original, "en", "vi", max_seconds=s.slot_duration)
        s.speed = vd.estimate_speed_for_slot(s.text_translated, s.effective_slot)

# 4. TTS (parallel)
asyncio.run(vd.tts_render(segs, voice="F1", target_lang="vi", out_dir=work_dir/"wavs"))

# 5. Align
for s in segs: vd.align_segment(s)

# 6. Compose
total = vd.ffprobe_duration(video)
vd.build_tts_track(segs, total, work_dir/"tts-track.wav")

# 7. Optional Demucs + Mux
bgm = vd.separate_audio_bgm(video, work_dir) if audio_mode=="separated" else None
vd.mix_and_mux(video, work_dir/"tts-track.wav", "out.mp4",
               audio_mode=audio_mode, bgm_wav=bgm)
```

---

## Translator comparison

| Backend | Length-aware | Quality EN→VN | Cost | Setup |
|---|---|---|---|---|
| `argos` | ❌ | Fair | Free, offline | Sẵn |
| `google` | ❌ | Good | Free unofficial | Sẵn |
| `deepl` | ❌ | Excellent for EN | Free 500k chars/mo | API key |
| `ollama` (qwen2.5:7b) | ✅ | Very good, offline | Free, ~5 GB model | Install Ollama |
| **`gemini`** (2.0-flash-lite) | ✅ | Excellent | Free 1500 req/day | API key, no card |
| **`groq`** (llama-3.3-70b) | ✅ | **Excellent** | Free 14400 req/day | API key, no card |

→ **Default recommendation: `groq`** (fast, free, length-aware, best quality on our tests).

---

## Limitations

- No automatic speaker diarization on Windows (pyannote dep conflict).
- VN is ~30% longer than EN at natural pace → dense source subs need either rushed audio OR shortened translation. Workflow: edit in web UI.
- No source separation for languages where vocals interfere with music heavily.
- TTS preset voices only (no cloning).
- Demucs takes ~2× audio duration on CPU.

See `docs/video-dubbing-architecture.md` for full roadmap.

---

## Companion: web editor

`web-editor/` — FastAPI + React SPA. See `web-editor/README.md`.
