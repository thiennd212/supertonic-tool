# Web Editor — Video Dub UI

Single-page React editor wrapping `plans/video-dubbing-poc/video_dub.py`.

```
Upload → Whisper transcribe → LLM translate → Edit table + Preview + Glossary
       → Render (TTS + align + Demucs + mux) → Download MP4 + VN .srt
```

## Stack

- **Backend**: FastAPI + uvicorn (`backend/main.py`, ~340 LOC)
- **Frontend**: Vite + React 19 + TypeScript + Tailwind v3
- **Engine**: imports `video_dub` from PoC (no duplication)

## Prereqs

- Supertonic WS server running on `ws://127.0.0.1:8765`
- PoC venv already set up (`plans/video-dubbing-poc/.venv`)
- FFmpeg on PATH
- (Recommended) `GROQ_API_KEY` in repo root `.env`

## Run

```bash
# Terminal 1 — backend
cd web-editor/backend
..\..\plans\video-dubbing-poc\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000

# Terminal 2 — frontend
cd web-editor/frontend
npm install   # first time only
npm run dev
```

Open **http://localhost:5273**.

---

## Feature reference (12 UX upgrades)

### Editing
| Feature | How |
|---|---|
| **Sticky video player** | At top of edit view; scrub independently. |
| **Click row Time → seek + play** | Hover Time cell, click → video jumps. |
| **Auto-highlight active row** | While video plays, current segment row glows. |
| **Char count vs budget** | Under textarea, color-coded green/amber/red. |
| **Save dot indicator** | Per-row dot: dirty/saving/saved/error. |
| **🔊 EN snippet** | Play original audio for that segment. |
| **🔁 Loop** | Loop EN snippet while typing VN. |
| **▶ VN preview** | Render single-segment TTS; ▶ inline player. |
| **⚖ A/B compare** | Modal: EN + VN audio side-by-side, "Play in sequence". |

### Bulk operations
| Feature | How |
|---|---|
| **Find & Replace** | Toolbar at top of table. Regex-escaped, case-sensitive option. |
| **Filter chips** | `All / ⏩ Rushed / ⚠ Over budget / ✗ Empty` — show only problem rows. |
| **📖 Glossary editor** | Header button — manage protect/force terms; "Save & Re-translate all". |
| **🎤 Voice sampler** | Header button — preview all 10 voices F1-M5 with cached samples. |

### Render & export
| Feature | How |
|---|---|
| **Pre-render diagnostics** | Banner above Render button — counts rushed/over/empty + ETA. |
| **3 audio modes** | `Separated` (Demucs, recommended) / `Mute` / `Duck`. |
| **⬇ MP4** | Final dubbed video. |
| **⬇ VN .srt** | Vietnamese subtitle file for video editors. |

### Persistence
| Feature | How |
|---|---|
| **localStorage restore** | Refresh browser → last job auto-loaded. |
| **📋 Job history** | Header button — list all in-memory jobs, click to resume. |
| **⚙ Settings** | Header button — API key status + default translator/voice/audio mode. |

---

## API endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Health check |
| `POST` | `/jobs` | Upload video + create job |
| `GET` | `/jobs` | List all jobs |
| `GET` | `/jobs/{id}` | Job detail (status + segments) |
| `DELETE` | `/jobs/{id}` | Delete job + files |
| `PATCH` | `/jobs/{id}/segments/{idx}` | Update one segment |
| `PUT` | `/jobs/{id}/glossary` | Set glossary dict |
| `POST` | `/jobs/{id}/retranslate` | Re-translate all (uses glossary) |
| `POST` | `/jobs/{id}/preview/{idx}` | Render single TTS preview |
| `GET` | `/jobs/{id}/preview-audio/{idx}` | Stream cached preview WAV |
| `POST` | `/jobs/{id}/render` | Trigger full render (bg task) |
| `GET` | `/jobs/{id}/video` | Stream original video |
| `GET` | `/jobs/{id}/audio-snippet/{idx}` | Stream EN audio slice |
| `GET` | `/jobs/{id}/download` | Stream final MP4 |
| `GET` | `/jobs/{id}/srt-vn` | Download VN subtitles |
| `GET` | `/voice-sample/{voice}` | Cached voice sample |

---

## Job lifecycle states

```
created → transcribing → translating → ready_for_edit
                                            ↓ (user clicks Render)
                                          rendering
                                            ↓ (audio_mode=separated only)
                                          separating
                                            ↓
                                            done
```

Polling intervals: 1.5s while in active state.

---

## Limitations

- Jobs lost on backend restart (in-memory dict)
- Single-user local only (no auth, CORS locked to 127.0.0.1:5273)
- Diarization disabled on Windows (pyannote dep conflict)
- No tests yet

See `docs/video-dubbing-architecture.md` §11 for roadmap.
