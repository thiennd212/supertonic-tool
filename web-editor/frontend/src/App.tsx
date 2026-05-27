import { useEffect, useRef, useState } from "react";
import { Button, Select, Textarea, Badge } from "./components/ui";
import {
  type Job, type Segment,
  createJob, getJob, updateSegment, previewSegment, renderJob, downloadUrl,
  jobVideoUrl, snippetUrl, voiceSampleUrl, vnSrtUrl,
  setGlossary, retranslateJob,
  listJobs, deleteJobReq, type JobSummary,
} from "./api";

type SaveState = "idle" | "dirty" | "saving" | "saved" | "error";

function SaveDot({ state }: { state: SaveState }) {
  const map: Record<SaveState, { color: string; title: string }> = {
    idle:    { color: "bg-slate-600",  title: "no changes" },
    dirty:   { color: "bg-amber-400",  title: "unsaved" },
    saving:  { color: "bg-blue-400 animate-pulse", title: "saving…" },
    saved:   { color: "bg-emerald-500", title: "saved" },
    error:   { color: "bg-rose-500",   title: "save failed" },
  };
  const c = map[state];
  return <span title={c.title} className={`inline-block w-2 h-2 rounded-full ${c.color}`} />;
}

const VOICE_PICKER_SAMPLE = "Giọng F1 nữ trẻ, M1 nam ấm, F2 nữ trưởng thành…";

const VOICES = ["F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5"];
const SRC_LANGS = ["en", "zh", "ja", "ko", "fr", "de", "es"];

type View = "upload" | "edit" | "rendering" | "done";

const LAST_JOB_KEY = "video-dub.lastJobId";

export default function App() {
  const [view, setView] = useState<View>("upload");
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(true);

  // On mount: try to restore last job from localStorage (survives browser refresh).
  useEffect(() => {
    const id = localStorage.getItem(LAST_JOB_KEY);
    if (!id) { setRestoring(false); return; }
    getJob(id)
      .then(j => {
        setJob(j);
        if (j.status === "done") setView("done");
        else if (j.status === "ready_for_edit" || j.status === "rendering" || j.status === "separating") setView("edit");
      })
      .catch(() => { localStorage.removeItem(LAST_JOB_KEY); })
      .finally(() => setRestoring(false));
  }, []);

  // Persist current job id whenever it changes.
  useEffect(() => {
    if (job?.id) localStorage.setItem(LAST_JOB_KEY, job.id);
  }, [job?.id]);

  const startNewJob = () => {
    localStorage.removeItem(LAST_JOB_KEY);
    setJob(null);
    setView("upload");
    setErr(null);
  };

  const [showJobs, setShowJobs] = useState(false);
  const [showSettings, setShowSettings] = useState(false);

  const openJob = async (id: string) => {
    try {
      const j = await getJob(id);
      setJob(j);
      if (j.status === "done") setView("done");
      else if (j.status === "ready_for_edit") setView("edit");
      else if (j.status === "rendering" || j.status === "separating") setView("rendering");
      else setView("edit");
      setShowJobs(false);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  if (restoring) {
    return <div className="p-6 text-slate-400">Restoring last session…</div>;
  }

  return (
    <div className="max-w-7xl mx-auto p-6 space-y-6">
      <header className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold">🎬 Video Dub Editor</h1>
        <div className="flex items-center gap-2 text-xs">
          <Button variant="ghost" onClick={() => setShowJobs(true)}>📋 Jobs</Button>
          <Button variant="ghost" onClick={() => setShowSettings(true)}>⚙ Settings</Button>
          {job && (
            <>
              <span className="text-slate-500">Job #{job.id.slice(0, 6)}</span>
              <Button variant="ghost" onClick={startNewJob}>New job</Button>
            </>
          )}
        </div>
      </header>

      {showJobs && <JobHistoryModal onOpen={openJob} onClose={() => setShowJobs(false)} onError={setErr} />}
      {showSettings && <SettingsModal onClose={() => setShowSettings(false)} />}

      {err && (
        <div className="p-3 rounded bg-rose-900/50 border border-rose-700 text-rose-100 text-sm">
          {err}
        </div>
      )}

      {view === "upload" && <UploadView onCreated={(j) => { setJob(j); setView("edit"); }} onError={setErr} />}
      {(view === "edit" || view === "rendering" || view === "done") && job && (
        <EditView
          job={job}
          onUpdate={setJob}
          onError={setErr}
          onRenderStart={() => setView("rendering")}
          onDone={() => setView("done")}
        />
      )}
    </div>
  );
}

// ---------- Upload ----------

function UploadView({ onCreated, onError }: { onCreated: (j: Job) => void; onError: (e: string) => void }) {
  const [video, setVideo] = useState<File | null>(null);
  const [srt, setSrt] = useState<File | null>(null);
  const [srcLang, setSrcLang] = useState("en");
  const [translator, setTranslator] = useState(localStorage.getItem("pref.translator") || "groq");
  const [extractSub, setExtractSub] = useState(false);
  const [useWhisper, setUseWhisper] = useState(false);
  const [whisperModel, setWhisperModel] = useState("small");
  const [diarize, setDiarize] = useState(false);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    if (!video) return onError("Choose a video first");
    if (!srt && !extractSub && !useWhisper) {
      return onError("Choose an SRT, check 'extract embedded', or enable Whisper");
    }
    setBusy(true); onError("");
    try {
      const job = await createJob({
        video, srt, src_lang: srcLang, translator,
        extract_sub: extractSub, use_whisper: useWhisper, whisper_model: whisperModel,
        diarize,
      });
      onCreated(job);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-4 max-w-2xl">
      <div>
        <label className="block text-sm mb-1 text-slate-300">Video</label>
        <input type="file" accept="video/*"
          onChange={e => setVideo(e.target.files?.[0] ?? null)}
          className="text-sm text-slate-300 file:mr-3 file:py-1.5 file:px-3 file:rounded file:border-0 file:bg-indigo-600 file:text-white" />
        {video && <p className="text-xs text-slate-400 mt-1">{video.name} ({Math.round(video.size / 1024)} KB)</p>}
      </div>
      <div>
        <label className="block text-sm mb-1 text-slate-300">SRT subtitle</label>
        <input type="file" accept=".srt,.vtt"
          disabled={extractSub || useWhisper}
          onChange={e => setSrt(e.target.files?.[0] ?? null)}
          className="text-sm text-slate-300 file:mr-3 file:py-1.5 file:px-3 file:rounded file:border-0 file:bg-indigo-600 file:text-white disabled:opacity-40" />
        <label className="flex items-center gap-2 text-xs text-slate-400 mt-2">
          <input type="checkbox" checked={extractSub} disabled={useWhisper}
            onChange={e => setExtractSub(e.target.checked)} />
          Extract embedded subtitle from video
        </label>
      </div>
      <div className="p-3 rounded border border-indigo-800 bg-indigo-950/30 space-y-2">
        <label className="flex items-center gap-2 text-sm text-indigo-200">
          <input type="checkbox" checked={useWhisper} onChange={e => setUseWhisper(e.target.checked)} />
          <span><strong>Re-transcribe with Whisper</strong> (recommended — overrides SRT, much better quality for YouTube auto-captions)</span>
        </label>
        {useWhisper && (
          <div className="flex items-center gap-2 text-xs text-slate-400 pl-6">
            Model size:
            <Select value={whisperModel} onChange={e => setWhisperModel(e.target.value)} className="text-xs">
              <option value="tiny">tiny (~40 MB)</option>
              <option value="base">base (~75 MB)</option>
              <option value="small">small (~245 MB) — recommended</option>
              <option value="medium">medium (~770 MB)</option>
              <option value="large-v3">large-v3 (~1.5 GB)</option>
            </Select>
            <span>· First run downloads model (cached after)</span>
          </div>
        )}
      </div>
      <div className="p-3 rounded border border-slate-700 bg-slate-900/40 text-xs text-slate-400 space-y-1">
        <p><strong className="text-slate-300">Multi-speaker?</strong> Choose one:</p>
        <p>• Use a subtitle with <code className="text-slate-300">[NAME]:</code> tags — speakers parsed automatically.</p>
        <p>• Or edit Voice per row in the table below after translation.</p>
        <p className="text-slate-500">(Automatic diarization with pyannote is disabled on Windows due to dependency conflicts. See <code>diarize_speakers</code> docstring for sidecar setup.)</p>
      </div>
      <div className="flex gap-3">
        <div>
          <label className="block text-sm mb-1 text-slate-300">Source lang</label>
          <Select value={srcLang} onChange={e => setSrcLang(e.target.value)}>
            {SRC_LANGS.map(l => <option key={l} value={l}>{l}</option>)}
          </Select>
        </div>
        <div>
          <label className="block text-sm mb-1 text-slate-300">Translator</label>
          <Select value={translator} onChange={e => setTranslator(e.target.value)}>
            <optgroup label="Length-aware (LLM, fixes rushed audio)">
              <option value="ollama">Ollama local — qwen2.5:7b (free, offline)</option>
              <option value="gemini">Gemini Flash (free tier, needs GEMINI_API_KEY)</option>
              <option value="groq">Groq llama-3.1 (free tier, needs GROQ_API_KEY)</option>
            </optgroup>
            <optgroup label="Classic MT (no length awareness)">
              <option value="argos">Argos (offline, free)</option>
              <option value="google">Google (free unofficial)</option>
              <option value="deepl">DeepL (needs DEEPL_API_KEY)</option>
            </optgroup>
          </Select>
        </div>
      </div>
      <Button onClick={submit} disabled={busy}>
        {busy ? "Uploading…" : "Upload & translate"}
      </Button>
    </div>
  );
}

// ---------- Edit ----------

function EditView({ job, onUpdate, onError, onRenderStart, onDone }: {
  job: Job;
  onUpdate: (j: Job) => void;
  onError: (e: string) => void;
  onRenderStart: () => void;
  onDone: () => void;
}) {
  const [audioMode, setAudioMode] = useState<"mute" | "duck" | "separated">(
    (localStorage.getItem("pref.audioMode") as "mute" | "duck" | "separated" | null) || "separated",
  );
  const [activeIdx, setActiveIdx] = useState<number | null>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const pollRef = useRef<number | null>(null);

  // While video plays, find which segment overlaps currentTime and highlight it
  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    const handler = () => {
      const t = v.currentTime;
      const cur = job.segments.find(s => s.start <= t && t < s.end);
      setActiveIdx(cur ? cur.idx : null);
    };
    v.addEventListener("timeupdate", handler);
    return () => v.removeEventListener("timeupdate", handler);
  }, [job.segments]);

  const seekTo = (seconds: number) => {
    const v = videoRef.current;
    if (!v) return;
    v.currentTime = seconds;
    v.play().catch(() => {});
  };

  // Poll job status while translating or rendering
  useEffect(() => {
    const polling = ["transcribing", "diarizing", "translating", "rendering", "separating"].includes(job.status);
    if (!polling) { if (pollRef.current) window.clearTimeout(pollRef.current); return; }
    pollRef.current = window.setTimeout(async () => {
      try {
        const fresh = await getJob(job.id);
        onUpdate(fresh);
        if (fresh.status === "done") onDone();
      } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
    }, 1500);
    return () => { if (pollRef.current) window.clearTimeout(pollRef.current); };
  }, [job, onUpdate, onError, onDone]);

  const patchSeg = async (idx: number, patch: Partial<Segment>) => {
    try {
      const updated = await updateSegment(job.id, idx, patch);
      onUpdate({ ...job, segments: job.segments.map(s => s.idx === idx ? { ...s, ...updated } : s) });
    } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
  };

  const startRender = async () => {
    try {
      const fresh = await renderJob(job.id, audioMode);
      onUpdate(fresh);
      onRenderStart();
    } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-slate-300">
        <div className="flex items-center gap-3">
          <Badge color={statusColor(job.status)}>{job.status}</Badge>
          <span>Job #{job.id.slice(0, 6)}</span>
          {job.video && <span>· {job.video}</span>}
          <span>· {job.segments.length} segments</span>
          {(job.status === "translating" || job.status === "rendering") && (
            <span>· {Math.round(job.progress)}%</span>
          )}
        </div>
        {job.status === "ready_for_edit" && (
          <GlossaryEditor job={job} onApplied={onUpdate} onError={onError} />
        )}
      </div>

      {job.status === "transcribing" && (
        <p className="text-amber-300 text-sm">🎙️ Transcribing with Whisper… (longer on first run while model downloads)</p>
      )}
      {job.status === "diarizing" && (
        <p className="text-amber-300 text-sm">👥 Detecting speakers with pyannote… (~2-5s per minute of audio)</p>
      )}
      {job.status === "translating" && (
        <p className="text-amber-300 text-sm">⏳ Translating… please wait.</p>
      )}

      {job.status === "ready_for_edit" && (
        <>
          <div className="sticky top-0 z-10 bg-slate-950 pb-3 border-b border-slate-800">
            <video
              ref={videoRef}
              src={jobVideoUrl(job.id)}
              controls
              className="w-full max-h-[280px] bg-black rounded"
            />
            <p className="text-xs text-slate-500 mt-1">
              Click a row's <code>Time</code> cell to seek the video to that segment.
              The active row highlights as you play.
            </p>
          </div>
          <SegmentTable
            segments={job.segments}
            jobId={job.id}
            activeIdx={activeIdx}
            onPatch={patchSeg}
            onSeek={seekTo}
            onError={onError}
          />
        </>
      )}

      {job.status === "ready_for_edit" && (
        <>
          <PreRenderDiagnostics segments={job.segments} audioMode={audioMode} />
          <div className="flex items-center gap-3 pt-2 border-t border-slate-800">
            <span className="text-sm text-slate-300">Original audio:</span>
            <Select value={audioMode} onChange={e => setAudioMode(e.target.value as "mute" | "duck" | "separated")}>
              <option value="separated">Separated (best — Demucs removes English voice, keeps BGM)</option>
              <option value="mute">Mute (drop original audio entirely)</option>
              <option value="duck">Duck (keep original, lower volume under TTS)</option>
            </Select>
            <Button onClick={startRender}>🚀 Render dubbed video</Button>
          </div>
        </>
      )}

      {job.status === "separating" && (
        <p className="text-amber-300 text-sm">🎵 Separating vocals from BGM with Demucs… (~2× audio duration on CPU)</p>
      )}
      {job.status === "rendering" && (
        <div>
          <p className="text-amber-300 text-sm mb-2">⏳ Rendering at {Math.round(job.progress)}%…</p>
          <div className="w-full h-2 bg-slate-800 rounded">
            <div className="h-2 bg-indigo-500 rounded transition-all" style={{ width: `${job.progress}%` }} />
          </div>
        </div>
      )}

      {job.status === "done" && job.output_ready && (
        <div className="p-4 rounded bg-emerald-900/30 border border-emerald-700 space-y-3">
          <p className="text-emerald-100">✅ Render complete!</p>
          <video src={downloadUrl(job.id)} controls className="w-full max-h-[480px] bg-black rounded" />
          <div className="flex gap-2">
            <a href={downloadUrl(job.id)} download
               className="inline-block px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-sm">
              ⬇ Download MP4
            </a>
            <a href={vnSrtUrl(job.id)} download
               className="inline-block px-3 py-1.5 rounded bg-slate-700 hover:bg-slate-600 text-white text-sm"
               title="Vietnamese subtitle file, time-aligned to the dubbed video">
              ⬇ Download VN .srt
            </a>
          </div>
        </div>
      )}

      {job.status === "error" && (
        <pre className="text-rose-300 text-xs whitespace-pre-wrap">{job.error}</pre>
      )}
    </div>
  );
}

function statusColor(s: string): "slate" | "green" | "amber" | "rose" | "indigo" {
  if (s === "done") return "green";
  if (["transcribing", "diarizing", "translating", "rendering", "separating"].includes(s)) return "amber";
  if (s === "error") return "rose";
  if (s === "ready_for_edit") return "indigo";
  return "slate";
}

// ---------- Segment table ----------

type Filter = "all" | "rushed" | "over" | "empty";

function SegmentTable({ segments, jobId, activeIdx, onPatch, onSeek, onError }: {
  segments: Segment[];
  jobId: string;
  activeIdx: number | null;
  onPatch: (idx: number, patch: Partial<Segment>) => void;
  onSeek: (seconds: number) => void;
  onError: (e: string) => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const [findText, setFindText] = useState("");
  const [replaceText, setReplaceText] = useState("");
  const [matchCase, setMatchCase] = useState(false);

  const counts = {
    all: segments.length,
    rushed: segments.filter(s => s.speed >= 1.4).length,
    over: segments.filter(s => {
      const b = Math.max(20, Math.round(s.slot_duration * VN_CHARS_PER_SEC));
      return (s.text_translated?.length ?? 0) > b;
    }).length,
    empty: segments.filter(s => !s.text_translated?.trim()).length,
  };

  const visible = segments.filter(s => {
    if (filter === "all") return true;
    if (filter === "rushed") return s.speed >= 1.4;
    if (filter === "over") {
      const b = Math.max(20, Math.round(s.slot_duration * VN_CHARS_PER_SEC));
      return (s.text_translated?.length ?? 0) > b;
    }
    return !s.text_translated?.trim();
  });

  const doReplaceAll = async () => {
    if (!findText) return;
    const flags = matchCase ? "g" : "gi";
    // Escape regex chars in find text so user can use literal symbols
    const escaped = findText.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp(escaped, flags);
    let touched = 0;
    for (const s of segments) {
      const cur = s.text_translated ?? "";
      if (re.test(cur)) {
        const next = cur.replace(re, replaceText);
        if (next !== cur) {
          await onPatch(s.idx, { text_translated: next });
          touched++;
        }
      }
    }
    if (touched > 0) {
      // Visual feedback via title field on alert
      console.log(`Replaced in ${touched} segments`);
    }
  };

  return (
    <div className="border border-slate-800 rounded">
      <div className="p-2 bg-slate-900/70 space-y-2 text-xs">
        {/* Row 1: filter chips + sample voices */}
        <div className="flex flex-wrap justify-between items-center gap-2">
          <div className="flex flex-wrap gap-1">
            {(["all", "rushed", "over", "empty"] as Filter[]).map(f => {
              const labels: Record<Filter, string> = {
                all: `All (${counts.all})`,
                rushed: `⏩ Rushed (${counts.rushed})`,
                over: `⚠ Over budget (${counts.over})`,
                empty: `✗ Empty (${counts.empty})`,
              };
              const active = filter === f;
              const disable = f !== "all" && counts[f] === 0;
              return (
                <button
                  key={f}
                  onClick={() => setFilter(f)}
                  disabled={disable}
                  className={`px-2 py-1 rounded ${
                    active ? "bg-indigo-600 text-white" : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                  } disabled:opacity-30 disabled:cursor-not-allowed`}
                >
                  {labels[f]}
                </button>
              );
            })}
          </div>
          <VoiceSamplerButton />
        </div>
        {/* Row 2: find & replace */}
        <div className="flex flex-wrap items-center gap-1">
          <span className="text-slate-400">Find&nbsp;&amp;&nbsp;Replace:</span>
          <input type="text" value={findText} onChange={e => setFindText(e.target.value)}
            placeholder="find..."
            className="px-2 py-1 rounded bg-slate-900 border border-slate-700 text-slate-100 w-40" />
          <span className="text-slate-500">→</span>
          <input type="text" value={replaceText} onChange={e => setReplaceText(e.target.value)}
            placeholder="replace with..."
            className="px-2 py-1 rounded bg-slate-900 border border-slate-700 text-slate-100 w-40" />
          <label className="flex items-center gap-1 text-slate-400 ml-1">
            <input type="checkbox" checked={matchCase} onChange={e => setMatchCase(e.target.checked)} />
            Aa
          </label>
          <Button variant="secondary" onClick={doReplaceAll} disabled={!findText} className="text-xs">
            Replace all
          </Button>
        </div>
      </div>
      <div className="overflow-auto">
      <table className="w-full text-sm">
        <thead className="bg-slate-900 text-slate-300 text-xs">
          <tr>
            <th className="p-2 text-left w-12">#</th>
            <th className="p-2 text-left w-32">Time (click)</th>
            <th className="p-2 text-left w-20">Speaker</th>
            <th className="p-2 text-left w-20">Voice</th>
            <th className="p-2 text-left">Original</th>
            <th className="p-2 text-left">Translated (edit)</th>
            <th className="p-2 text-left w-56">Preview</th>
            <th className="p-2 text-left w-16">Skip</th>
          </tr>
        </thead>
        <tbody>
          {visible.length === 0 && (
            <tr><td colSpan={8} className="p-4 text-center text-slate-500 text-xs">No segments match this filter.</td></tr>
          )}
          {visible.map(s => (
            <SegmentRow
              key={s.idx}
              seg={s}
              jobId={jobId}
              isActive={s.idx === activeIdx}
              onPatch={onPatch}
              onSeek={onSeek}
              onError={onError}
            />
          ))}
        </tbody>
      </table>
      </div>
    </div>
  );
}

// VN speaking rate (chars/sec) at natural pace 1.05×. Matches video_dub.py.
const VN_CHARS_PER_SEC = 14;

function SegmentRow({ seg, jobId, isActive, onPatch, onSeek, onError }: {
  seg: Segment;
  jobId: string;
  isActive: boolean;
  onPatch: (idx: number, patch: Partial<Segment>) => void;
  onSeek: (seconds: number) => void;
  onError: (e: string) => void;
}) {
  const [text, setText] = useState(seg.text_translated ?? "");
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [renderingPreview, setRendering] = useState(false);
  const [saveState, setSaveState] = useState<SaveState>("idle");
  const [looping, setLooping] = useState(false);
  const loopAudioRef = useRef<HTMLAudioElement | null>(null);

  // Clear "saved" indicator after 2s so the row doesn't stay green forever.
  useEffect(() => {
    if (saveState === "saved") {
      const t = window.setTimeout(() => setSaveState("idle"), 2000);
      return () => window.clearTimeout(t);
    }
  }, [saveState]);

  // Cleanup loop on unmount
  useEffect(() => () => { loopAudioRef.current?.pause(); loopAudioRef.current = null; }, []);

  const ratio = seg.audio_duration && seg.slot_duration ? seg.audio_duration / seg.slot_duration : 0;
  const charBudget = Math.max(20, Math.round(seg.slot_duration * VN_CHARS_PER_SEC));
  const charCount = text.length;
  const charPct = charCount / charBudget;
  const charColor = charPct > 1.0 ? "text-rose-400"
                  : charPct > 0.9 ? "text-amber-400"
                  : "text-slate-400";

  const saveIfDirty = async () => {
    if (text === (seg.text_translated ?? "")) return;
    setSaveState("saving");
    try {
      await onPatch(seg.idx, { text_translated: text });
      setSaveState("saved");
    } catch {
      setSaveState("error");
    }
  };

  const doPreview = async () => {
    setRendering(true); setAudioUrl(null);
    try {
      await saveIfDirty();
      const res = await previewSegment(jobId, seg.idx);
      setAudioUrl(`${res.url}?t=${Date.now()}`);
    } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
    finally { setRendering(false); }
  };

  const [abOpen, setAbOpen] = useState(false);

  const toggleLoop = () => {
    if (looping) {
      loopAudioRef.current?.pause();
      loopAudioRef.current = null;
      setLooping(false);
      return;
    }
    const a = new Audio(snippetUrl(jobId, seg.idx));
    a.loop = true;
    a.play().catch(err => { onError(String(err)); setLooping(false); });
    loopAudioRef.current = a;
    setLooping(true);
  };

  const rowClass = [
    "border-t border-slate-800 transition-colors",
    seg.skip ? "opacity-40" : "",
    isActive ? "bg-indigo-950/40 ring-1 ring-indigo-600" : "",
  ].join(" ");

  return (
    <tr className={rowClass}>
      <td className="p-2 text-slate-400">{seg.idx}</td>
      <td
        className="p-2 text-xs text-slate-400 cursor-pointer hover:text-indigo-300"
        title="Click to seek video here"
        onClick={() => onSeek(seg.start)}
      >
        {fmtTime(seg.start)}<br />→ {fmtTime(seg.end)}<br />
        <span className="text-slate-500">({seg.slot_duration.toFixed(1)}s)</span>
      </td>
      <td className="p-2 text-xs text-slate-300">{seg.speaker ?? "-"}</td>
      <td className="p-2">
        <Select value={seg.voice} onChange={e => onPatch(seg.idx, { voice: e.target.value })} className="w-full">
          {VOICES.map(v => <option key={v} value={v}>{v}</option>)}
        </Select>
      </td>
      <td className="p-2 text-slate-400 align-top">{seg.text_original}</td>
      <td className="p-2 align-top">
        <Textarea
          value={text}
          onChange={e => { setText(e.target.value); if (saveState !== "saving") setSaveState("dirty"); }}
          onBlur={saveIfDirty}
          rows={2}
        />
        <div className="flex justify-between items-center mt-1">
          <span className={`text-xs ${charColor}`}>
            {charCount} / {charBudget} chars (~{(charCount / VN_CHARS_PER_SEC).toFixed(1)}s VN)
          </span>
          <SaveDot state={saveState} />
        </div>
      </td>
      <td className="p-2 align-top space-y-1">
        <div className="flex gap-1 flex-wrap">
          <Button variant="secondary" onClick={doPreview} disabled={renderingPreview || !text} className="text-xs">
            {renderingPreview ? "⏳" : "▶ VN"}
          </Button>
          <Button
            variant="ghost"
            className="text-xs"
            title="Play original EN audio snippet"
            onClick={() => {
              const a = new Audio(snippetUrl(jobId, seg.idx));
              a.play().catch(err => onError(String(err)));
            }}
          >
            🔊 EN
          </Button>
          <Button
            variant={looping ? "primary" : "ghost"}
            className="text-xs"
            title={looping ? "Stop loop" : "Loop EN snippet"}
            onClick={toggleLoop}
          >
            {looping ? "⏹ Stop" : "🔁 Loop"}
          </Button>
          <Button
            variant="ghost"
            className="text-xs"
            title="A/B compare EN vs VN"
            onClick={() => setAbOpen(true)}
          >
            ⚖ A/B
          </Button>
        </div>
        {abOpen && <ABCompareModal seg={seg} jobId={jobId} vnPreviewUrl={audioUrl} onClose={() => setAbOpen(false)} />}
        {audioUrl && <audio src={audioUrl} controls className="w-full h-8" />}
        <div className="flex flex-wrap gap-1">
          {seg.speed > 1.1 && (
            <Badge color={seg.speed >= 1.4 ? "rose" : seg.speed >= 1.25 ? "amber" : "indigo"}>
              ⏩ {seg.speed.toFixed(2)}×
            </Badge>
          )}
          {ratio > 0 && (
            <Badge color={ratio > 1.5 ? "rose" : ratio > 1.15 ? "amber" : "green"}>
              {ratio.toFixed(2)}× slot
            </Badge>
          )}
        </div>
        {seg.speed >= 1.4 && (
          <p className="text-xs text-rose-300">Rushed — shorten translation to slow down</p>
        )}
      </td>
      <td className="p-2">
        <input type="checkbox" checked={seg.skip} onChange={e => onPatch(seg.idx, { skip: e.target.checked })} />
      </td>
    </tr>
  );
}

function fmtTime(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(1);
  return `${String(m).padStart(2, "0")}:${s.padStart(4, "0")}`;
}


// ---------- Pre-render diagnostics ----------

function PreRenderDiagnostics({ segments, audioMode }: { segments: Segment[]; audioMode: string }) {
  const active = segments.filter(s => !s.skip);
  const rushed = active.filter(s => s.speed >= 1.4);
  const overBudget = active.filter(s => {
    const budget = Math.max(20, Math.round(s.slot_duration * VN_CHARS_PER_SEC));
    return (s.text_translated?.length ?? 0) > budget;
  });
  const empty = active.filter(s => !s.text_translated?.trim());
  // ETA heuristic: ~5s/segment TTS + Demucs adds ~2× audio duration if separated
  const totalDur = segments.reduce((m, s) => Math.max(m, s.end), 0);
  let etaSec = active.length * 5;
  if (audioMode === "separated") etaSec += Math.round(totalDur * 2);
  const etaMin = (etaSec / 60).toFixed(1);

  const hasIssue = rushed.length > 0 || overBudget.length > 0 || empty.length > 0;
  const banner = hasIssue ? "border-amber-700 bg-amber-950/30" : "border-emerald-700 bg-emerald-950/30";

  return (
    <div className={`p-3 rounded border ${banner} text-sm space-y-1`}>
      <div className="font-medium text-slate-200">Pre-render check</div>
      <ul className="text-xs space-y-0.5">
        <li className="text-emerald-300">✓ {active.length - rushed.length - overBudget.length - empty.length} segments OK</li>
        {empty.length > 0 && <li className="text-rose-300">✗ {empty.length} empty translation{empty.length > 1 ? "s" : ""}</li>}
        {rushed.length > 0 && <li className="text-amber-300">⏩ {rushed.length} rushed at ≥1.4× — consider shortening</li>}
        {overBudget.length > 0 && <li className="text-amber-300">⚠ {overBudget.length} over char-budget — will be sped up</li>}
        <li className="text-slate-400">
          🎵 Original audio: {audioMode === "separated" ? "keeping BGM (Demucs)"
                              : audioMode === "duck" ? "ducked under TTS"
                              : "muted"}
        </li>
        <li className="text-slate-400">⏱ Estimated render: ~{etaMin} min</li>
      </ul>
    </div>
  );
}


// ---------- Glossary editor ----------

function GlossaryEditor({ job, onApplied, onError }: {
  job: Job;
  onApplied: (j: Job) => void;
  onError: (e: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [terms, setTerms] = useState<Array<[string, string]>>(
    Object.entries(job.glossary ?? {}),
  );
  const [busy, setBusy] = useState(false);

  // Re-sync when job glossary changes externally
  useEffect(() => {
    setTerms(Object.entries(job.glossary ?? {}));
  }, [job.id, job.glossary]);

  const addRow = () => setTerms([...terms, ["", ""]]);
  const updateRow = (i: number, k: number, v: string) =>
    setTerms(terms.map((t, ix) => ix === i ? (k === 0 ? [v, t[1]] : [t[0], v]) : t));
  const removeRow = (i: number) => setTerms(terms.filter((_, ix) => ix !== i));

  const save = async () => {
    setBusy(true);
    try {
      const dict: Record<string, string> = {};
      for (const [k, v] of terms) {
        if (k.trim()) dict[k.trim()] = v.trim() || k.trim();
      }
      await setGlossary(job.id, dict);
      onApplied({ ...job, glossary: dict });
    } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };

  const saveAndRetranslate = async () => {
    await save();
    setBusy(true);
    try {
      const fresh = await retranslateJob(job.id);
      onApplied(fresh);
      setOpen(false);
    } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };

  return (
    <div className="relative inline-block">
      <Button variant="secondary" onClick={() => setOpen(o => !o)} className="text-xs">
        📖 Glossary ({(job.glossary && Object.keys(job.glossary).length) || 0})
      </Button>
      {open && (
        <div className="absolute right-0 mt-1 z-20 p-3 rounded border border-slate-700 bg-slate-900 shadow-xl w-[460px]">
          <div className="flex justify-between items-center mb-2">
            <span className="text-xs text-slate-300 font-medium">Glossary — protect or force translate</span>
            <button onClick={() => setOpen(false)} className="text-slate-500 hover:text-slate-200 text-xs">✕</button>
          </div>
          <p className="text-[10px] text-slate-500 mb-2">
            Source → Target. Same value = keep as-is (brand names).
            Different = force the translator to use that target.
          </p>
          <div className="space-y-1 max-h-60 overflow-y-auto pr-1">
            {terms.length === 0 && <p className="text-xs text-slate-500 italic">No terms. Add one below.</p>}
            {terms.map(([k, v], i) => (
              <div key={i} className="flex gap-1 items-center">
                <input
                  className="flex-1 px-2 py-1 rounded bg-slate-950 border border-slate-700 text-slate-100 text-xs"
                  placeholder="source (e.g. iPhone)"
                  value={k}
                  onChange={e => updateRow(i, 0, e.target.value)}
                />
                <span className="text-slate-500 text-xs">→</span>
                <input
                  className="flex-1 px-2 py-1 rounded bg-slate-950 border border-slate-700 text-slate-100 text-xs"
                  placeholder="target (= source to protect)"
                  value={v}
                  onChange={e => updateRow(i, 1, e.target.value)}
                />
                <button onClick={() => removeRow(i)}
                        className="px-2 text-rose-400 hover:text-rose-200 text-xs">🗑</button>
              </div>
            ))}
          </div>
          <div className="flex justify-between mt-3 gap-2">
            <Button variant="ghost" onClick={addRow} className="text-xs">+ Add term</Button>
            <div className="flex gap-1">
              <Button variant="secondary" onClick={save} disabled={busy} className="text-xs">
                Save only
              </Button>
              <Button onClick={saveAndRetranslate} disabled={busy} className="text-xs">
                {busy ? "…" : "Save & Re-translate all"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}


// ---------- A/B compare modal ----------

function ABCompareModal({ seg, jobId, vnPreviewUrl, onClose }: {
  seg: Segment;
  jobId: string;
  vnPreviewUrl: string | null;
  onClose: () => void;
}) {
  const enRef = useRef<HTMLAudioElement>(null);
  const vnRef = useRef<HTMLAudioElement>(null);

  const playSequential = async () => {
    const en = enRef.current; const vn = vnRef.current;
    if (!en) return;
    en.currentTime = 0;
    await en.play().catch(() => {});
    en.onended = () => {
      if (vn) { vn.currentTime = 0; vn.play().catch(() => {}); }
    };
  };

  return (
    <Modal onClose={onClose} title={`⚖ A/B compare — segment #${seg.idx}`}>
      <div className="space-y-3 text-xs">
        <div>
          <p className="text-slate-500 mb-1">Original ({fmtTime(seg.start)} → {fmtTime(seg.end)})</p>
          <p className="text-slate-300 mb-1 italic">{seg.text_original}</p>
          <audio ref={enRef} src={snippetUrl(jobId, seg.idx)} controls className="w-full h-9" />
        </div>
        <div className="pt-2 border-t border-slate-800">
          <p className="text-slate-500 mb-1">Vietnamese dub</p>
          <p className="text-slate-300 mb-1">{seg.text_translated || <span className="italic text-slate-600">no translation</span>}</p>
          {vnPreviewUrl
            ? <audio ref={vnRef} src={vnPreviewUrl} controls className="w-full h-9" />
            : <p className="text-slate-500 italic text-xs">Click ▶ VN in the row first to render a preview.</p>}
        </div>
        <div className="flex justify-end gap-1">
          <Button variant="secondary" onClick={playSequential} disabled={!vnPreviewUrl}>
            ▶ Play EN → VN
          </Button>
          <Button variant="ghost" onClick={onClose}>Close</Button>
        </div>
      </div>
    </Modal>
  );
}


// ---------- Job history modal ----------

function JobHistoryModal({ onOpen, onClose, onError }: {
  onOpen: (id: string) => void;
  onClose: () => void;
  onError: (e: string) => void;
}) {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null);
  const refresh = async () => {
    try { setJobs(await listJobs()); }
    catch (e) { onError(e instanceof Error ? e.message : String(e)); }
  };
  useEffect(() => { refresh(); }, []);

  const handleDelete = async (id: string) => {
    if (!confirm(`Delete job ${id.slice(0, 6)}?`)) return;
    try { await deleteJobReq(id); refresh(); }
    catch (e) { onError(e instanceof Error ? e.message : String(e)); }
  };

  return (
    <Modal onClose={onClose} title="📋 Recent jobs (in-memory)">
      {!jobs ? <p className="text-xs text-slate-500">Loading…</p>
       : jobs.length === 0 ? <p className="text-xs text-slate-500 italic">No jobs yet.</p>
       : (
         <ul className="space-y-1 max-h-96 overflow-auto">
           {jobs.map(j => (
             <li key={j.id} className="flex items-center justify-between p-2 rounded bg-slate-900 hover:bg-slate-800">
               <button
                 onClick={() => onOpen(j.id)}
                 className="flex-1 text-left text-xs"
               >
                 <div className="text-slate-200">{j.video || "<no video>"}</div>
                 <div className="text-slate-500">
                   #{j.id.slice(0, 6)} · {j.segments_count} segs · {j.translator} · {j.src_lang}→vi
                   {" · "}<Badge color={statusColor(j.status)}>{j.status}</Badge>
                 </div>
               </button>
               <button onClick={() => handleDelete(j.id)} className="text-rose-400 hover:text-rose-200 text-xs px-2">🗑</button>
             </li>
           ))}
         </ul>
       )}
      <p className="text-[10px] text-slate-500 mt-3">
        Jobs are kept in backend memory; restarting the FastAPI server clears them.
      </p>
    </Modal>
  );
}


// ---------- Settings modal ----------

function SettingsModal({ onClose }: { onClose: () => void }) {
  const [defaultTranslator, setDefaultTranslator] = useState(
    localStorage.getItem("pref.translator") || "groq",
  );
  const [defaultVoice, setDefaultVoice] = useState(
    localStorage.getItem("pref.voice") || "F1",
  );
  const [defaultAudioMode, setDefaultAudioMode] = useState(
    localStorage.getItem("pref.audioMode") || "separated",
  );

  const save = () => {
    localStorage.setItem("pref.translator", defaultTranslator);
    localStorage.setItem("pref.voice", defaultVoice);
    localStorage.setItem("pref.audioMode", defaultAudioMode);
    onClose();
  };

  return (
    <Modal onClose={onClose} title="⚙ Settings">
      <div className="space-y-3 text-xs">
        <section>
          <h3 className="text-slate-200 mb-1 font-medium">API keys (read from .env on backend)</h3>
          <p className="text-slate-500">
            Edit <code>.env</code> at the repo root, then restart the backend to refresh.
          </p>
          <ul className="mt-1 space-y-0.5 text-slate-400">
            <li><code>GEMINI_API_KEY</code> — Gemini Flash translator</li>
            <li><code>GROQ_API_KEY</code> — Groq llama-3.3 translator</li>
            <li><code>DEEPL_API_KEY</code> — DeepL translator</li>
            <li><code>HF_TOKEN</code> — Speaker diarization (disabled on Windows)</li>
          </ul>
        </section>
        <section className="pt-2 border-t border-slate-800">
          <h3 className="text-slate-200 mb-1 font-medium">Default preferences (saved in browser)</h3>
          <div className="space-y-1">
            <label className="flex items-center gap-2">
              <span className="w-28 text-slate-400">Translator:</span>
              <Select value={defaultTranslator} onChange={e => setDefaultTranslator(e.target.value)}>
                <option value="groq">Groq (length-aware)</option>
                <option value="gemini">Gemini (length-aware)</option>
                <option value="ollama">Ollama local</option>
                <option value="argos">Argos (offline classic)</option>
                <option value="google">Google</option>
                <option value="deepl">DeepL</option>
              </Select>
            </label>
            <label className="flex items-center gap-2">
              <span className="w-28 text-slate-400">Voice:</span>
              <Select value={defaultVoice} onChange={e => setDefaultVoice(e.target.value)}>
                {VOICES.map(v => <option key={v} value={v}>{v}</option>)}
              </Select>
            </label>
            <label className="flex items-center gap-2">
              <span className="w-28 text-slate-400">Audio mode:</span>
              <Select value={defaultAudioMode} onChange={e => setDefaultAudioMode(e.target.value)}>
                <option value="separated">Separated</option>
                <option value="mute">Mute</option>
                <option value="duck">Duck</option>
              </Select>
            </label>
          </div>
        </section>
        <div className="flex justify-end gap-1 pt-2 border-t border-slate-800">
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button onClick={save}>Save preferences</Button>
        </div>
      </div>
    </Modal>
  );
}


// Lightweight modal shell ----------

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-start justify-center pt-16" onClick={onClose}>
      <div className="bg-slate-950 border border-slate-700 rounded shadow-2xl p-4 w-[600px] max-w-[90vw]"
           onClick={e => e.stopPropagation()}>
        <div className="flex justify-between items-center mb-3">
          <h2 className="text-sm font-medium text-slate-200">{title}</h2>
          <button onClick={onClose} className="text-slate-500 hover:text-slate-200 text-sm">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}


// ---------- Voice sampler popover ----------

function VoiceSamplerButton() {
  const [open, setOpen] = useState(false);
  return (
    <div className="relative inline-block">
      <Button variant="secondary" onClick={() => setOpen(o => !o)} className="text-xs">
        🎤 Sample voices
      </Button>
      {open && (
        <div className="absolute right-0 mt-1 z-20 p-3 rounded border border-slate-700 bg-slate-900 shadow-xl w-72">
          <div className="flex justify-between items-center mb-2">
            <span className="text-xs text-slate-400">Click a voice to hear it</span>
            <button onClick={() => setOpen(false)} className="text-slate-500 hover:text-slate-200 text-xs">✕</button>
          </div>
          <div className="grid grid-cols-5 gap-1">
            {VOICES.map(v => (
              <button
                key={v}
                onClick={() => new Audio(voiceSampleUrl(v)).play().catch(() => {})}
                className="px-2 py-1.5 rounded bg-slate-800 hover:bg-indigo-700 text-xs text-slate-200"
              >
                ▶ {v}
              </button>
            ))}
          </div>
          <p className="text-[10px] text-slate-500 mt-2">First click per voice renders the sample (~1s).</p>
        </div>
      )}
    </div>
  );
}
