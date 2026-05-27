"""
Web-editor backend — wraps video-dub PoC pipeline.

Job lifecycle:
  POST   /jobs                          upload video+srt (or video+--extract-sub) -> {job_id}
  GET    /jobs/{id}                     status + segments (translation table)
  PATCH  /jobs/{id}/segments/{idx}      update text_translated, voice, skip
  POST   /jobs/{id}/preview/{idx}       render single segment WAV (TTS only)
  POST   /jobs/{id}/render              trigger full render -> background task
  GET    /jobs/{id}/download            stream final mp4
  GET    /jobs/{id}/preview-audio/{idx} static-serve cached preview wav

Single-user local tool — no auth, no persistence beyond in-memory dict + filesystem.
"""
from __future__ import annotations
import asyncio, json, shutil, sys, time, uuid
from pathlib import Path
from typing import Optional

# Load API keys from repo-root .env BEFORE any os.environ access
try:
    from dotenv import load_dotenv, find_dotenv
    load_dotenv(find_dotenv(usecwd=True))
except ImportError:
    pass

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Import PoC core (snake_case path)
POC_DIR = Path(__file__).resolve().parents[2] / "plans" / "video-dubbing-poc"
sys.path.insert(0, str(POC_DIR))
import video_dub as vd  # noqa: E402


# ----------------------------- Storage ------------------------------

WORK_ROOT = Path(__file__).resolve().parent / "jobs"
WORK_ROOT.mkdir(exist_ok=True)


class Job:
    """In-memory job state. Files live under WORK_ROOT/<id>/."""

    def __init__(self, job_id: str, src_lang: str, translator: str):
        self.id = job_id
        self.src_lang = src_lang
        self.translator = translator
        self.dir = WORK_ROOT / job_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.video_path: Optional[Path] = None
        self.srt_path: Optional[Path] = None
        self.segments: list[vd.Segment] = []
        # transcribing (whisper) | translating | ready_for_edit | rendering | done | error
        self.status = "created"
        self.error: Optional[str] = None
        self.progress: float = 0.0
        self.output_path: Optional[Path] = None
        self.use_whisper: bool = False
        self.whisper_model: str = "small"
        self.diarize: bool = False
        self.glossary: dict[str, str] = {}
        self.created_at: float = time.time()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "src_lang": self.src_lang,
            "translator": self.translator,
            "status": self.status,
            "error": self.error,
            "progress": self.progress,
            "video": self.video_path.name if self.video_path else None,
            "output_ready": self.output_path is not None and self.output_path.exists(),
            "segments": [self._seg_dict(s) for s in self.segments],
            "glossary": dict(self.glossary),
            "created_at": self.created_at,
        }

    def summary(self) -> dict:
        """Lightweight dict for listing (no segments)."""
        return {
            "id": self.id, "src_lang": self.src_lang, "translator": self.translator,
            "status": self.status, "video": self.video_path.name if self.video_path else None,
            "segments_count": len(self.segments),
            "output_ready": self.output_path is not None and self.output_path.exists(),
            "created_at": self.created_at,
        }

    @staticmethod
    def _seg_dict(s: vd.Segment) -> dict:
        return {
            "idx": s.idx,
            "start": s.start,
            "end": s.end,
            "speaker": s.speaker,
            "text_original": s.text_original,
            "text_translated": s.text_translated,
            "voice": s.voice,
            "speed": s.speed,
            "skip": s.skip,
            "audio_duration": s.audio_duration,
            "align_action": s.align_action,
            "slot_duration": s.slot_duration,
        }


JOBS: dict[str, Job] = {}


# ----------------------------- App setup ------------------------------

app = FastAPI(title="Video Dub Editor")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5273", "http://127.0.0.1:5273"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)


# ----------------------------- Endpoints ------------------------------

@app.get("/health")
def health():
    return {"ok": True}


@app.post("/jobs")
async def create_job(
    background: BackgroundTasks,
    video: UploadFile = File(...),
    srt: Optional[UploadFile] = File(None),
    src_lang: str = Form("en"),
    translator: str = Form("argos"),
    extract_sub: bool = Form(False),
    use_whisper: bool = Form(False),
    whisper_model: str = Form("small"),
    diarize: bool = Form(False),
):
    job_id = uuid.uuid4().hex[:12]
    job = Job(job_id, src_lang=src_lang, translator=translator)
    job.use_whisper = use_whisper
    job.whisper_model = whisper_model
    job.diarize = diarize
    JOBS[job_id] = job

    # Save uploads
    job.video_path = job.dir / video.filename
    job.video_path.write_bytes(await video.read())

    # Sub source priority: whisper > external srt > embedded extract
    if use_whisper:
        job.srt_path = job.dir / "whisper.srt"  # generated in bg task
    elif srt:
        job.srt_path = job.dir / srt.filename
        job.srt_path.write_bytes(await srt.read())
    elif extract_sub:
        job.srt_path = job.dir / "extracted.srt"
        if not vd.extract_embedded_sub(job.video_path, job.srt_path):
            job.status = "error"
            job.error = "Failed to extract embedded subtitle"
            return job.to_dict()
    else:
        raise HTTPException(400, "Provide srt file OR set extract_sub OR use_whisper")

    job.status = "transcribing" if use_whisper else "translating"
    background.add_task(_translate_job_bg, job_id)
    return job.to_dict()


def _translate_job_bg(job_id: str) -> None:
    """(Optional Whisper transcribe) + parse SRT + translate + estimate speed."""
    job = JOBS[job_id]
    try:
        # Step 0: Whisper if enabled
        if job.use_whisper:
            job.status = "transcribing"
            vd.transcribe_with_whisper(
                job.video_path, job.srt_path,
                model_size=job.whisper_model,
                language=job.src_lang if job.src_lang != "auto" else None,
            )
        # Optional speaker diarization (auto-detect who speaks when)
        if job.diarize:
            job.status = "diarizing"
            diar = vd.diarize_speakers(job.video_path, job.dir)
            # Need segments first; load now
            job.segments = vd.load_srt(job.srt_path)
            vd.assign_speakers_to_segments(job.segments, diar)
            auto_map = vd.auto_voice_mapping(job.segments)
            print(f"[backend] diarize auto-map: {auto_map}")
            vd.apply_speaker_map(job.segments, auto_map, default_voice="F1")
        else:
            job.segments = vd.load_srt(job.srt_path)

        job.status = "translating"
        vd.populate_effective_slot(job.segments)
        tr = vd.make_translator(job.translator)
        for s in job.segments:
            if s.skip:
                continue
            protected, targets = vd.apply_glossary_pre(s.text_original, job.glossary)
            tr_out = tr.translate(protected, job.src_lang, "vi", max_seconds=s.slot_duration)
            s.text_translated = vd.apply_glossary_post(tr_out, targets)
            job.progress = (s.idx / max(1, len(job.segments))) * 100
        # Pre-set speed per segment
        for s in job.segments:
            if s.text_translated and not s.skip:
                s.speed = vd.estimate_speed_for_slot(
                    s.text_translated,
                    s.effective_slot or s.slot_duration,
                )
        job.status = "ready_for_edit"
        job.progress = 100
    except Exception as e:
        job.status = "error"
        job.error = str(e)


@app.get("/jobs")
def list_jobs():
    """Summary of all in-memory jobs, newest first."""
    return sorted([j.summary() for j in JOBS.values()],
                  key=lambda d: d["created_at"], reverse=True)


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return job.to_dict()


class SegmentUpdate(BaseModel):
    text_translated: Optional[str] = None
    voice: Optional[str] = None
    speed: Optional[float] = None
    skip: Optional[bool] = None
    speaker: Optional[str] = None


@app.patch("/jobs/{job_id}/segments/{idx}")
def update_segment(job_id: str, idx: int, body: SegmentUpdate):
    job = _get_job_or_404(job_id)
    seg = next((s for s in job.segments if s.idx == idx), None)
    if not seg:
        raise HTTPException(404, f"Segment {idx} not found")
    for k, v in body.dict(exclude_none=True).items():
        setattr(seg, k, v)
    return Job._seg_dict(seg)


@app.post("/jobs/{job_id}/preview/{idx}")
async def preview_segment(job_id: str, idx: int):
    """Render a single segment via Supertonic WS. Saves WAV to job dir, returns URL."""
    job = _get_job_or_404(job_id)
    seg = next((s for s in job.segments if s.idx == idx), None)
    if not seg or not seg.text_translated:
        raise HTTPException(400, "Segment missing translation")
    wav = await _tts_single(seg.text_translated, seg.voice, seg.speed)
    out = job.dir / f"preview_{idx:04d}.wav"
    out.write_bytes(wav)
    # Compute duration
    import wave as wv
    with wv.open(str(out)) as w:
        seg.audio_duration = w.getnframes() / w.getframerate()
    return {
        "url": f"/jobs/{job_id}/preview-audio/{idx}",
        "audio_duration": seg.audio_duration,
        "slot_duration": seg.slot_duration,
    }


async def _tts_single(text: str, voice: str, speed: float) -> bytes:
    import json as _json
    import websockets as _ws
    async with _ws.connect("ws://127.0.0.1:8765", max_size=20 * 1024 * 1024) as ws:
        await ws.recv()  # handshake
        await ws.send(_json.dumps({"text": text, "voice": voice, "lang": "vi", "speed": speed}))
        meta = await ws.recv()  # JSON meta
        wav = await ws.recv()   # binary WAV
        return bytes(wav)


@app.get("/jobs/{job_id}/preview-audio/{idx}")
def get_preview_audio(job_id: str, idx: int):
    job = _get_job_or_404(job_id)
    f = job.dir / f"preview_{idx:04d}.wav"
    if not f.exists():
        raise HTTPException(404, "Preview not rendered yet")
    return FileResponse(f, media_type="audio/wav")


@app.get("/jobs/{job_id}/video")
def get_job_video(job_id: str):
    """Stream the original uploaded video so the frontend can show it while editing."""
    job = _get_job_or_404(job_id)
    if not job.video_path or not job.video_path.exists():
        raise HTTPException(404, "Video missing")
    return FileResponse(job.video_path, media_type="video/mp4")


@app.get("/jobs/{job_id}/srt-vn")
def get_vn_srt(job_id: str):
    """Build a VN .srt from current translation table — useful for video editors."""
    import srt as _srt
    import datetime as _dt
    job = _get_job_or_404(job_id)
    cues = []
    for s in job.segments:
        if not s.text_translated or s.skip:
            continue
        cues.append(_srt.Subtitle(
            index=len(cues) + 1,
            start=_dt.timedelta(seconds=s.start),
            end=_dt.timedelta(seconds=s.end),
            content=s.text_translated,
        ))
    out_path = job.dir / "vn-subtitles.srt"
    out_path.write_text(_srt.compose(cues), encoding="utf-8")
    return FileResponse(out_path, media_type="application/x-subrip",
                        filename=f"{job.id}-vn.srt")


VOICE_SAMPLE_DIR = WORK_ROOT.parent / ".voice-samples"
VOICE_SAMPLE_DIR.mkdir(exist_ok=True)
VOICE_SAMPLE_TEXT = "Xin chào, đây là giọng đọc mẫu tiếng Việt."


@app.get("/voice-sample/{voice}")
async def get_voice_sample(voice: str):
    """Cached short VN sample per voice — used by the voice picker modal."""
    voice = voice.upper()
    cache = VOICE_SAMPLE_DIR / f"{voice}.wav"
    if not cache.exists():
        wav = await _tts_single(VOICE_SAMPLE_TEXT, voice, 1.05)
        cache.write_bytes(wav)
    return FileResponse(cache, media_type="audio/wav")


@app.get("/jobs/{job_id}/audio-snippet/{idx}")
def get_audio_snippet(job_id: str, idx: int, pad: float = 0.3):
    """Cut a small slice of the ORIGINAL audio for one segment so user can compare
    EN source vs VN dub. Cached on disk as snippet_{idx}.wav."""
    job = _get_job_or_404(job_id)
    seg = next((s for s in job.segments if s.idx == idx), None)
    if not seg:
        raise HTTPException(404, "Segment not found")
    out = job.dir / f"snippet_{idx:04d}.wav"
    if not out.exists():
        start = max(0.0, seg.start - pad)
        dur = (seg.end - seg.start) + pad * 2
        import subprocess as _sp
        _sp.run([
            "ffmpeg", "-y", "-ss", str(start), "-t", str(dur),
            "-i", str(job.video_path),
            "-vn", "-ac", "1", "-ar", "44100", "-acodec", "pcm_s16le",
            str(out),
        ], check=True, capture_output=True)
    return FileResponse(out, media_type="audio/wav")


class RenderOpts(BaseModel):
    audio_mode: str = "mute"   # mute | duck
    output_name: Optional[str] = None


@app.post("/jobs/{job_id}/render")
async def render_job(job_id: str, body: RenderOpts, background: BackgroundTasks):
    job = _get_job_or_404(job_id)
    if job.status == "rendering":
        return job.to_dict()
    job.status = "rendering"
    job.progress = 0.0
    out_name = body.output_name or f"{job.video_path.stem}-vi.mp4"
    job.output_path = job.dir / out_name
    background.add_task(_render_bg, job_id, body.audio_mode)
    return job.to_dict()


def _render_bg(job_id: str, audio_mode: str) -> None:
    """Full render: TTS all -> align -> build track -> (Demucs if separated) -> mix+mux."""
    job = JOBS[job_id]
    try:
        asyncio.run(vd.tts_render(job.segments, "F1", "vi", job.dir / "wavs"))
        job.progress = 50
        for s in job.segments:
            vd.align_segment(s)
        job.progress = 65
        total = vd.ffprobe_duration(job.video_path)
        tts_track = job.dir / "tts-track.wav"
        vd.build_tts_track(job.segments, total, tts_track)
        job.progress = 75
        bgm_wav = None
        if audio_mode == "separated":
            job.status = "separating"
            bgm_wav = vd.separate_audio_bgm(job.video_path, job.dir)
            job.status = "rendering"
            job.progress = 90
        vd.mix_and_mux(job.video_path, tts_track, job.output_path,
                       audio_mode=audio_mode, bgm_wav=bgm_wav)
        job.progress = 100
        job.status = "done"
    except Exception as e:
        job.status = "error"
        job.error = str(e)


@app.get("/jobs/{job_id}/download")
def download_output(job_id: str):
    job = _get_job_or_404(job_id)
    if not job.output_path or not job.output_path.exists():
        raise HTTPException(404, "Output not ready")
    return FileResponse(job.output_path, media_type="video/mp4", filename=job.output_path.name)


class GlossaryBody(BaseModel):
    glossary: dict[str, str]


@app.put("/jobs/{job_id}/glossary")
def set_glossary(job_id: str, body: GlossaryBody):
    job = _get_job_or_404(job_id)
    job.glossary = {k.strip(): v.strip() for k, v in body.glossary.items() if k.strip()}
    return {"glossary": job.glossary}


@app.post("/jobs/{job_id}/retranslate")
def retranslate(job_id: str, background: BackgroundTasks):
    """Re-translate every non-skip segment using current glossary + translator."""
    job = _get_job_or_404(job_id)
    if job.status in ("translating", "transcribing", "rendering", "separating"):
        raise HTTPException(409, f"Cannot retranslate while {job.status}")
    job.status = "translating"
    job.progress = 0.0
    background.add_task(_retranslate_bg, job_id)
    return job.to_dict()


def _retranslate_bg(job_id: str) -> None:
    job = JOBS[job_id]
    try:
        tr = vd.make_translator(job.translator)
        vd.populate_effective_slot(job.segments)
        for s in job.segments:
            if s.skip:
                continue
            protected, targets = vd.apply_glossary_pre(s.text_original, job.glossary)
            tr_out = tr.translate(protected, job.src_lang, "vi", max_seconds=s.slot_duration)
            s.text_translated = vd.apply_glossary_post(tr_out, targets)
            s.speed = vd.estimate_speed_for_slot(
                s.text_translated or "", s.effective_slot or s.slot_duration,
            )
            job.progress = (s.idx / max(1, len(job.segments))) * 100
        job.status = "ready_for_edit"
        job.progress = 100
    except Exception as e:
        job.status = "error"
        job.error = str(e)


@app.delete("/jobs/{job_id}")
def delete_job(job_id: str):
    job = JOBS.pop(job_id, None)
    if job:
        shutil.rmtree(job.dir, ignore_errors=True)
    return {"deleted": bool(job)}


def _get_job_or_404(job_id: str) -> Job:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return job


# Serve built frontend (production); dev uses Vite
DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if DIST.exists():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="frontend")
