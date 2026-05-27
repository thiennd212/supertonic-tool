# Dev Handoff — Supertonic Video Dub Toolkit

> Single doc for onboarding a new engineer to this codebase.
> Read time: ~15 minutes. Hands-on setup: ~30 minutes.
> Version 2.0 — May 2026

---

## TL;DR

This repo builds **local-first video dubbing** on top of [Supertonic TTS](https://github.com/supertone-inc/supertonic). Input: video + (optional sub). Output: same video with **Vietnamese voice-over** + BGM preserved + side `.srt`.

3 surfaces:
1. **`video-dub` CLI** (`plans/video-dubbing-poc/`) — installable Python package.
2. **Web editor** (`web-editor/`) — FastAPI backend + React SPA for interactive editing.
3. **Supertonic WS server** (`tool/`) — fork of upstream with server-side speed control patch.

---

## Quick start (30 minutes for new dev)

### 1. Prerequisites
```
Windows 10+ / Ubuntu 20+ / macOS 12+
Python 3.10+
Node 18+
ffmpeg on PATH
uv (https://docs.astral.sh/uv/)
git-lfs (for ONNX models)
```

### 2. Clone + assets
```bash
git clone <this repo>
cd TextToSpeed
git lfs install
git clone https://huggingface.co/Supertone/supertonic-3 assets   # ~770 MB
```

### 3. Set up Python environment
```bash
cd py && uv sync && cd ..              # Upstream Supertonic Python runtime
cd plans/video-dubbing-poc
install.bat                            # Windows (or install.sh for Linux/macOS)
cd ../..
```

### 4. Set up web editor
```bash
cd web-editor/backend
..\..\plans\video-dubbing-poc\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd ../frontend
npm install
cd ../..
```

### 5. Configure API keys
```bash
cp .env.example .env
# Edit .env, paste GROQ_API_KEY (free, no card — console.groq.com)
```

### 6. Start 3 services (3 terminals)
```bash
# Terminal 1: Supertonic WS (TTS engine)
cd tool && start_tts_server.bat --cpu

# Terminal 2: FastAPI backend
cd web-editor/backend
..\..\plans\video-dubbing-poc\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000

# Terminal 3: Vite dev server
cd web-editor/frontend && npm run dev
```

### 7. Smoke test
Open http://localhost:5273 → upload `plans/video-dubbing-poc/samples/sample-nasa.mp4` → tick Whisper → select Groq → upload → edit a row → render. Should produce dubbed MP4 in ~3-5 minutes.

---

## Architecture map

```
┌────────────────────────────────────────────────────────────────────┐
│ React SPA (port 5273)                                              │
│  Upload → Edit (12 UX features) → Render → Done (download)         │
└──────────────────────────┬─────────────────────────────────────────┘
                           │ REST + WS via fetch
┌──────────────────────────▼─────────────────────────────────────────┐
│ FastAPI backend (port 8000)                                        │
│  ~20 endpoints — jobs lifecycle, segment CRUD, glossary, render    │
│  Imports `video_dub` module                                        │
└──────────────────────────┬─────────────────────────────────────────┘
                           │ Python import
┌──────────────────────────▼─────────────────────────────────────────┐
│ video_dub library (plans/video-dubbing-poc/video_dub.py)          │
│  Stages: Whisper → Translate (6 backends) → TTS → Align → Demucs  │
│           → FFmpeg mix + mux                                       │
│  Also exposed as `video-dub` CLI via pyproject entry point         │
└──────────────────────────┬─────────────────────────────────────────┘
                           │ WebSocket
┌──────────────────────────▼─────────────────────────────────────────┐
│ Supertonic WS server (port 8765, tool/ws_tts_server.py)           │
│  Server-side speed control (forked patch on top of upstream)       │
└────────────────────────────────────────────────────────────────────┘
```

See `docs/video-dubbing-architecture.md` for the deep dive.

---

## Repo structure

```
TextToSpeed/
├── .env / .env.example           ← API keys (root, .gitignored)
│
├── docs/
│   ├── dev-handoff.md            ← (this doc)
│   ├── video-dubbing-architecture.md   ← Full architecture
│   └── supertonic-react-integration-guide.md   ← For separate React projects
│
├── tool/                         ← Our add-ons to upstream Supertonic
│   ├── ws_tts_server.py          ← WS server (server-side speed patch)
│   ├── start_tts_server.bat/.sh
│   ├── tts_web.html              ← Original demo UI (obsolete)
│   └── WEBSOCKET_API.md
│
├── plans/video-dubbing-poc/      ← Main CLI + library
│   ├── video_dub.py              ← All pipeline logic (~1000 LOC)
│   ├── pyproject.toml            ← `video-dub` console script
│   ├── install.bat / install.sh
│   ├── requirements.txt
│   ├── README.md                 ← CLI reference
│   └── samples/                  ← Test inputs (NASA, EN, ZH)
│
├── web-editor/                   ← Web GUI
│   ├── README.md
│   ├── backend/
│   │   ├── main.py               ← FastAPI (~340 LOC)
│   │   └── requirements.txt
│   └── frontend/
│       ├── src/App.tsx           ← Single SPA file (~950 LOC)
│       ├── src/api.ts
│       ├── src/components/ui.tsx ← Handwritten primitives
│       └── vite.config.ts        ← Port 5273
│
├── py/                           ← Upstream Supertonic runtime
├── assets/                       ← ONNX models from HuggingFace (gitignored)
└── README.md                     ← Repo overview
```

---

## Key technical decisions

### Why fork `tool/ws_tts_server.py`?
Upstream hardcoded `speed=1.05`, ignoring client parameter. Patched to `speed=speed_bucket` so the pipeline can pre-set per-segment speed → drastically reduces audio trim.

### Why Whisper sentence-split?
YouTube auto-captions split sentences mid-phrase, breaking translation context. `_split_segment_at_sentences()` uses Whisper word-timestamps to break at `.!?` boundaries → MT context preserved.

### Why length-aware LLM translation?
Vietnamese is ~30% longer than English at natural pace. Classic MT produces audio that overruns the slot → either rushed or trimmed. LLM with hard char budget compresses naturally without losing core meaning.

### Why Demucs Python API, not CLI?
Demucs CLI uses `torchaudio.save_with_torchcodec`, which depends on torchcodec binary that doesn't load on Windows (needs FFmpeg shared DLLs that gyan.dev static build doesn't have). Bypass by using `apply_model()` + `soundfile.write` directly.

### Why pyannote diarization is disabled on Windows?
`pyannote.audio` 3.x has a dependency chain conflict on Windows:
- 3.4+ needs torchcodec (Windows lib loading fails)
- 3.3.x needs `torchaudio.AudioMetaData` (removed in torchaudio 2.4)
- Downgrading torchaudio breaks Demucs

Solution: leave diarization function with a clear error message; manual workflow via subtitle `[NAME]:` tags or per-row voice dropdown.

### Why Groq over Gemini as default LLM?
- Groq free tier: 14400 req/day (vs Gemini 1500/day)
- Groq llama-3.3-70b follows length constraint better than gemini-2.0-flash-lite
- Both free, both work — UI lets user pick

### Why Vite + handwritten UI primitives instead of shadcn CLI?
shadcn CLI is interactive (can't auto-script). Tailwind v3 + handwritten Button/Input/Textarea/Select/Badge (~75 LOC) gives same UX without the dep overhead.

---

## Common dev tasks

### Add a new translator backend
1. Add class extending `LLMTranslatorBase` (or `Translator` for non-LLM) in `video_dub.py`.
2. Register in `make_translator()` factory.
3. Add to CLI `--translator` choices.
4. Add option to frontend `App.tsx` translator dropdown (and `SettingsModal`).

### Add a new audio mode
1. Implement branch in `mix_and_mux()`.
2. Add to CLI `--audio-mode` choices.
3. Add option to frontend audio mode `Select`.

### Add a new pipeline stage
1. Implement function in `video_dub.py`.
2. Wire into `run()` (CLI) and `_translate_job_bg`/`_render_bg` (backend).
3. Add status string to job state machine.
4. Update UI status messages in `App.tsx`.

### Re-render NASA sample after a code change
```bash
cd plans/video-dubbing-poc
rm -rf samples/.sample-nasa-dub
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -u video_dub.py \
   samples/sample-nasa.mp4 --use-whisper --translator groq \
   --audio-mode separated --out samples/sample-nasa-vi.mp4
```

---

## Configuration reference

### `.env` at repo root (auto-loaded by CLI + backend)
```env
GEMINI_API_KEY=AIza...      # Free: aistudio.google.com (1500 req/day)
GROQ_API_KEY=gsk_...        # Free: console.groq.com (14400 req/day, default)
DEEPL_API_KEY=              # Optional: deepl.com/pro-api (500k chars/mo)
HF_TOKEN=                   # Diarization — disabled on Windows
```

### Tuning constants (`video_dub.py`)
```python
VN_CHARS_PER_SEC_AT_DEFAULT = 14.0
DEFAULT_SPEED = 1.05
SPEED_CAP = 1.50
MAX_COMPRESS_RATIO = 1.60
```

### Frontend localStorage keys
- `video-dub.lastJobId` — restore last open job
- `pref.translator` — default translator
- `pref.voice` — default voice
- `pref.audioMode` — default audio mode

### Ports
- 8765 — Supertonic WS (`tool/`)
- 8000 — FastAPI (`web-editor/backend/`)
- 5273 — Vite dev (`web-editor/frontend/`)

---

## Sample files (under `plans/video-dubbing-poc/samples/`)

| File | Length | Source | Note |
|---|---|---|---|
| `sample-nasa.mp4 + .srt` | 60s | NASA Public Domain | Real English narration. **Main test sample.** |
| `sample-en.mp4 + .srt` | 11s | Synthetic | Color card + tone. Quick CLI smoke. |
| `sample-zh.mp4 + .srt` | 12s | Synthetic | `[LISA]:`/`[BOB]:` tags. Multi-speaker tag test. |
| `glossary.json` | — | — | Brand-name protect example. |

---

## Known limitations & roadmap

See `docs/video-dubbing-architecture.md` §11.

**Short-term TODO** (if continuing):
1. Persist jobs to SQLite (currently in-memory; backend restart loses state).
2. WebSocket progress instead of polling (cleaner UX).
3. Pyannote sidecar venv for diarization (one-time setup, isolates dep conflicts).
4. PyInstaller binary for non-dev users.

**Mid-term**:
- Voice cloning (XTTS v2)
- Cloud deployment (Docker + S3)
- CI test suite
- Multi-language target (currently VN-only)

---

## Contact & ownership

- Repo: `thiennd212/supertonic-tool`
- Author: thiennd
- Upstream: `supertone-inc/supertonic` (sync via `tool/sync_upstream.bat`)

For questions: open issues on the repo or ping author.

---

## Appendix — Workflow checklist for content creator users

```
☐ Install: run install.bat
☐ Configure: paste GROQ_API_KEY into .env
☐ Start 3 services (or use start_all.bat / sh — TODO)
☐ Open http://localhost:5273
☐ Upload video → tick Whisper → pick Groq → upload
☐ Wait transcribe → translate (~30-60s)
☐ Open 📖 Glossary, add proper nouns (iPhone, brand names) → Save & Re-translate
☐ Filter "⏩ Rushed" → review each → shorten where needed
☐ Pre-render check: green = good. Click 🚀 Render
☐ Download MP4 + VN .srt
☐ Import into CapCut/Premiere with VN.srt as subtitle track
```
