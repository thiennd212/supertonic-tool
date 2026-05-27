# Video Dubbing Architecture

> Local-first pipeline: **subtitled video → translated + dubbed video**.
> Use cases: YouTube review / TikTok / Shorts. Source: EN, ZH (and any Whisper language). Target: VN.
> Version 2.0 — May 2026 (post UX upgrades)

---

## 1. Goals & non-goals

### What this does
- Re-transcribe audio with **Whisper** (sentence-level, punctuated).
- Translate with **length-aware LLM** so VN audio fits the visual time window.
- Render VN voice with **Supertonic TTS** (server-side speed control).
- Optionally remove original vocals with **Demucs** to keep BGM/SFX intact.
- Mix + mux back into MP4. Side-output a VN `.srt`.

### What this does NOT do
- Voice cloning (Supertonic only has 10 preset voices).
- Lip-sync editing (Wav2Lip out of scope).
- Real-time streaming (offline batch only).
- Multi-speaker auto-detect on Windows (pyannote conflicts — see §10).

---

## 2. Pipeline at a glance

```
┌─────────────┐   ┌──────────────┐   ┌────────────────────┐   ┌────────────────┐
│ Sub source  │ → │  Translate   │ → │ TTS (Supertonic)   │ → │ Align + trim   │
│ Whisper/SRT │   │ length-aware │   │ per-seg speed 1.05 │   │ rubberband+pad │
└─────────────┘   └──────────────┘   └────────────────────┘   └────────────────┘
                                                                       │
                                                                       ▼
                                                              ┌────────────────┐
                                                              │ Build TTS WAV  │
                                                              │ track (silence │
                                                              │ + overlays)    │
                                                              └────────────────┘
                                                                       │
            ┌──────────────────────────────────────────────────────────┘
            ▼
┌─────────────────────┐   ┌────────────────────┐   ┌───────────────┐
│ Demucs separation   │ → │ FFmpeg mix:        │ → │ Output MP4    │
│ (vocals removed)    │   │ BGM + TTS overlay  │   │ + VN .srt     │
└─────────────────────┘   └────────────────────┘   └───────────────┘
```

7 stages, all in `plans/video-dubbing-poc/video_dub.py`. Each is also an importable function for the web backend.

---

## 3. Stage details

### 3.1 Sub source

| Source | Code path | When to use |
|---|---|---|
| Whisper ASR (faster-whisper) | `transcribe_with_whisper()` | Default. Auto-captions from YouTube are bad → Whisper gives sentence-level cues with punctuation. |
| External SRT | `load_srt()` | When user has clean human-made subs already. |
| Embedded SRT (ffmpeg stream copy) | `extract_embedded_sub()` | When video has an embedded sub track. |

**Whisper sentence-split**: `_split_segment_at_sentences()` uses word-level timestamps to break each Whisper segment at `.`, `!`, `?`. Tight slots match VN length better → less compression downstream.

**Speaker tags**: regex `[NAME]:`, `NAME:` (all-caps), `<v Name>` parsed into `Segment.speaker` automatically.

### 3.2 Translator (length-aware)

Common interface `Translator.translate(text, src, tgt, max_seconds)`.

| Backend | Class | Length-aware | Cost |
|---|---|---|---|
| Argos | `ArgosTranslator` | ❌ (ignores `max_seconds`) | Free, offline |
| Google (unofficial) | `DeepTranslator("google")` | ❌ | Free, online |
| DeepL | `DeepTranslator("deepl")` | ❌ | Free tier 500k chars/mo |
| **Ollama local** | `OllamaTranslator` | ✅ (system prompt) | Free, offline, 4-5 GB model |
| **Gemini Flash** | `GeminiTranslator` | ✅ | Free tier 1500 req/day |
| **Groq llama-3.3-70b** | `GroqTranslator` | ✅ | Free tier 14400 req/day |

LLM backends share a **two-message prompt** (`_LLM_SYSTEM_PROMPT` + `_LLM_USER_PROMPT`):
- Hard MAX char budget = `slot_duration × 14 chars/sec` (empirical VN rate).
- Soft target = 80% of max (avoid over-compression).
- Auto-retry with stronger nudge if output > 115% of max.
- Proper-noun protection guidance ("Pluto", "iPhone", "Dawn Mission").

**Glossary** (`apply_glossary_pre/post`): pre-replace source terms with NATO phonetic placeholders (`Zalpha`, `Zbravo`, …), translate, post-restore. Survives most MT systems.

### 3.3 TTS (Supertonic)

WebSocket protocol (see `tool/WEBSOCKET_API.md`):
- Server hardcoded `speed=1.05` was patched to **respect client speed** so we can pre-set per-segment speed.
- Smart speed estimation: `estimate_speed_for_slot(text, slot)` clamps to [1.05, 1.50].
- Concurrent send via `asyncio` → server batch-worker groups by `(voice, speed)` for efficient batch inference.

### 3.4 Align

`align_segment()` logic on each rendered WAV:
```
ratio = audio_duration / effective_slot_duration

ratio ≤ 1.05  → "pad"        (silence at end)
1.05 < ratio  → "compressed" (rubberband/librosa, cap MAX_COMPRESS_RATIO=1.6)
ratio > 1.6   → "compressed_capped" (will be hard-trimmed)
```

`effective_slot` = time until NEXT speaking segment starts. Exploits natural silence between Whisper cues for more natural pace.

### 3.5 Build TTS track

`build_tts_track()` overlays each segment WAV onto a silence base at `seg.start * sample_rate`. Hard-truncates at `next_start - 50ms` with **40ms fade-out** to avoid clicks.

### 3.6 Demucs source separation (optional)

`separate_audio_bgm()` uses Demucs Python API directly (NOT CLI — torchcodec doesn't load on Windows). Returns `no_vocals.wav` (drums+bass+other stems combined).

Used when `audio_mode == "separated"` — mixes BGM stem with TTS overlay. Studio-grade dub for content with music.

### 3.7 Mix + mux (FFmpeg)

`mix_and_mux()` three modes:
- `mute` — drop original audio, only TTS
- `duck` — sidechain-compress original under TTS
- `separated` — BGM stem (Demucs) + TTS overlay

---

## 4. Web editor architecture

```
┌────────────────────────────────────────────────────────────────┐
│ React SPA (Vite + Tailwind v3 + handwritten primitives)        │
│                                                                │
│  ┌─────────────┐  ┌──────────────┐  ┌─────────────┐            │
│  │ Upload view │  │ Edit view    │  │ Done view   │            │
│  │ + form      │  │ + table      │  │ + downloads │            │
│  │ + Whisper   │  │ + video      │  │             │            │
│  │ + diarize   │  │ + sticky     │  │             │            │
│  │   hint      │  │   sticky bar │  │             │            │
│  └─────────────┘  └──────────────┘  └─────────────┘            │
│                                                                │
│  Modals: Jobs / Settings / Glossary / Voice sampler / A/B      │
└────────┬───────────────────────────────────────────────────────┘
         │ HTTP + WS via fetch
┌────────▼───────────────────────────────────────────────────────┐
│ FastAPI backend (web-editor/backend/main.py)                   │
│  Endpoints:                                                    │
│   POST   /jobs                       upload + create           │
│   GET    /jobs                       list all                  │
│   GET    /jobs/{id}                  detail                    │
│   DELETE /jobs/{id}                  delete                    │
│   PATCH  /jobs/{id}/segments/{idx}   edit one segment          │
│   POST   /jobs/{id}/preview/{idx}    render single TTS         │
│   POST   /jobs/{id}/render           full render (bg task)     │
│   POST   /jobs/{id}/retranslate      apply glossary + redo     │
│   PUT    /jobs/{id}/glossary         set glossary dict         │
│   GET    /jobs/{id}/video            stream original           │
│   GET    /jobs/{id}/audio-snippet/{idx}  EN snippet            │
│   GET    /jobs/{id}/preview-audio/{idx}  cached VN preview     │
│   GET    /jobs/{id}/download         final MP4                 │
│   GET    /jobs/{id}/srt-vn           VN subtitles export       │
│   GET    /voice-sample/{voice}       cached voice sample       │
│                                                                │
│  Jobs in-memory (lost on restart). Files under jobs/<id>/      │
└────────┬───────────────────────────────────────────────────────┘
         │ imports
┌────────▼───────────────────────────────────────────────────────┐
│ video_dub library  (plans/video-dubbing-poc/video_dub.py)     │
│  + Same CLI entry: `video-dub --help`                          │
└────────┬───────────────────────────────────────────────────────┘
         │ WebSocket
┌────────▼───────────────────────────────────────────────────────┐
│ Supertonic WS server (tool/ws_tts_server.py)                   │
│  ws://127.0.0.1:8765, server-side speed control                │
└────────────────────────────────────────────────────────────────┘
```

---

## 5. Web editor features (12 UX upgrades)

| # | Feature | Where |
|---|---|---|
| UX1 | Backend video + audio-snippet endpoints | `backend/main.py` |
| UX2 | Sticky video player, click-row-to-seek, auto-highlight active row | `App.tsx EditView` |
| UX3 | Real-time char count vs budget per textarea | `SegmentRow` |
| UX4 | Per-row 🔊 EN button (original snippet) | `SegmentRow` |
| UX5.1 | 🔁 Loop EN snippet for editing | `SegmentRow` |
| UX5.2 | Pre-render diagnostics banner (rushed/over/empty/ETA) | `PreRenderDiagnostics` |
| UX5.3 | Auto-save dot indicator per row | `SaveDot` |
| UX5.4 | 🎤 Voice sampler popover (all 10 voices) | `VoiceSamplerButton` |
| UX5.5 | ⬇ VN .srt download alongside MP4 | Done view |
| UX6.1 | Find & Replace toolbar | `SegmentTable` |
| UX6.2 | Filter chips (all/rushed/over/empty) | `SegmentTable` |
| UX6.3 | localStorage restore last job | `App` mount |
| UX6.4 | 📖 Glossary editor + "Save & Re-translate all" | `GlossaryEditor` |
| UX7.1 | 📋 Job history modal | `JobHistoryModal` |
| UX7.2 | ⚖ A/B compare modal per row | `ABCompareModal` |
| UX7.3 | ⚙ Settings modal (API keys + defaults) | `SettingsModal` |

---

## 6. Tuning constants (in `video_dub.py`)

| Constant | Value | Why |
|---|---|---|
| `VN_CHARS_PER_SEC_AT_DEFAULT` | 14.0 | Empirical Vietnamese rate at speed 1.05× |
| `DEFAULT_SPEED` | 1.05 | Supertonic's natural-pace default |
| `SPEED_CAP` | 1.50 | TTS speed ceiling (avoid rushed) |
| `MAX_COMPRESS_RATIO` | 1.60 | Post-render rubberband cap |
| Combined max compression | ~2.4× | Speed × compress |
| Whisper default model | `small` (~245 MB) | Balance speed/quality on CPU |
| Demucs model | `htdemucs` (~80 MB) | Best free vocal separation |

---

## 7. Performance (NASA 60s sample, i5-10210U laptop)

| Stage | First run | Cached |
|---|---|---|
| Whisper transcribe | ~80s (download model) | ~25s |
| Translate (Groq 16 cues) | ~10s | n/a |
| TTS (parallel) | ~80s | n/a |
| Align | <2s | <2s |
| Demucs separate | ~120s | cached (instant) |
| FFmpeg mix+mux | ~3s | ~3s |
| **Total (separated mode)** | ~5 min | ~2 min |
| **Total (mute mode)** | ~3 min | ~90s |

With NVIDIA GPU: ~5-10× faster across Whisper + TTS + Demucs.

---

## 8. Settings & secrets

`.env` at repo root, auto-loaded by `video_dub` + backend via `python-dotenv`.

```env
GEMINI_API_KEY=AIza...      # Free: aistudio.google.com
GROQ_API_KEY=gsk_...        # Free: console.groq.com (recommended)
DEEPL_API_KEY=              # Optional
HF_TOKEN=hf_...             # For diarization (disabled on Windows)
```

`.env` is `.gitignored`. Template in `.env.example`.

---

## 9. Risks & known issues

| Risk | Mitigation |
|---|---|
| LLM doesn't strictly follow char budget | Auto-retry with stronger nudge |
| VN ~30% longer than EN at natural pace | LLM length-aware constraint; user can edit |
| Argos translates "Dawn" → "Bình minh" (literal) | Glossary protect proper nouns |
| Demucs CLI requires torchcodec (broken on Windows) | Use Demucs Python API directly + soundfile |
| pyannote diarization conflicts torch/torchaudio | Disabled; manual `[NAME]:` tags or per-row voice |
| Backend jobs lost on restart | localStorage restores `lastJobId`; future: SQLite |
| `font-build` ffmpeg statically linked (no DLLs) | All audio I/O via soundfile / ffmpeg subprocess |

---

## 10. Multi-speaker workflow (without pyannote)

Currently no automatic diarization on Windows. Manual paths:

1. **Subtitle tags** — write `[LISA]: 大家好` in SRT; parser auto-assigns speakers.
2. **CLI speaker-map** — `--speaker-map "LISA=F2,BOB=M1"`.
3. **Web UI** — change Voice dropdown per row in the table.
4. **Future** — sidecar pyannote venv that writes diarization JSON, main pipeline reads it.

---

## 11. Future work

### Short term
- [ ] Persist jobs to SQLite (currently in-memory)
- [ ] Pyannote sidecar venv for diarization
- [ ] WebSocket progress instead of polling
- [ ] PyInstaller binary for easy distribution

### Mid term
- [ ] Voice cloning (Coqui XTTS v2 — 6s sample → clone)
- [ ] Multi-language target (currently VN-only)
- [ ] Cloud deployment (Docker + S3/MinIO storage)
- [ ] CI test suite (currently manual smoke tests)

### Long term
- [ ] Wav2Lip lip-sync
- [ ] Real-time mode (streaming TTS during edit)
- [ ] Mobile companion app
- [ ] SaaS multi-tenant

---

## 12. Appendix — Code map

```
.
├── docs/
│   ├── video-dubbing-architecture.md       ← this doc
│   ├── supertonic-react-integration-guide.md
│   └── dev-handoff.md                       ← onboarding for new devs
│
├── tool/
│   ├── ws_tts_server.py                     ← Supertonic WS (server-side speed fix)
│   ├── tts_web.html                         ← original standalone UI (obsolete)
│   └── start_tts_server.bat                 ← UTF-8 safe launcher
│
├── plans/video-dubbing-poc/
│   ├── video_dub.py                         ← core library + CLI entry
│   ├── pyproject.toml                       ← packages as `video-dub` CLI
│   ├── install.bat / install.sh             ← one-command installers
│   ├── requirements.txt
│   ├── README.md
│   └── samples/
│       ├── sample-nasa.mp4 + .srt           ← 60s NASA short
│       ├── sample-en.mp4 + .srt             ← 11s synthetic EN
│       ├── sample-zh.mp4 + .srt             ← 12s ZH multi-speaker
│       └── glossary.json
│
└── web-editor/
    ├── backend/
    │   ├── main.py                          ← FastAPI (~340 LOC)
    │   ├── requirements.txt
    │   └── jobs/<id>/                       ← per-job workspace
    └── frontend/
        ├── src/
        │   ├── App.tsx                      ← single SPA (~900 LOC)
        │   ├── api.ts
        │   ├── components/ui.tsx
        │   └── index.css
        ├── tailwind.config.js
        └── vite.config.ts                   ← port 5273
```
