// Backend client
const BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? "http://127.0.0.1:8000";

export interface Segment {
  idx: number;
  start: number;
  end: number;
  speaker: string | null;
  text_original: string;
  text_translated: string | null;
  voice: string;
  speed: number;
  skip: boolean;
  audio_duration: number;
  align_action: string;
  slot_duration: number;
}

export interface Job {
  id: string;
  src_lang: string;
  translator: string;
  status: string;
  error: string | null;
  progress: number;
  video: string | null;
  output_ready: boolean;
  segments: Segment[];
  glossary?: Record<string, string>;
}

export async function setGlossary(jobId: string, glossary: Record<string, string>): Promise<{ glossary: Record<string, string> }> {
  const res = await fetch(`${BASE}/jobs/${jobId}/glossary`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ glossary }),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function retranslateJob(jobId: string): Promise<Job> {
  const res = await fetch(`${BASE}/jobs/${jobId}/retranslate`, { method: "POST" });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function createJob(opts: {
  video: File; srt?: File | null;
  src_lang: string; translator: string;
  extract_sub: boolean; use_whisper: boolean; whisper_model: string;
  diarize: boolean;
}): Promise<Job> {
  const form = new FormData();
  form.append("video", opts.video);
  if (opts.srt) form.append("srt", opts.srt);
  form.append("src_lang", opts.src_lang);
  form.append("translator", opts.translator);
  form.append("extract_sub", String(opts.extract_sub));
  form.append("use_whisper", String(opts.use_whisper));
  form.append("whisper_model", opts.whisper_model);
  form.append("diarize", String(opts.diarize));
  const res = await fetch(`${BASE}/jobs`, { method: "POST", body: form });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function getJob(id: string): Promise<Job> {
  const res = await fetch(`${BASE}/jobs/${id}`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export interface JobSummary {
  id: string; src_lang: string; translator: string;
  status: string; video: string | null;
  segments_count: number; output_ready: boolean; created_at: number;
}

export async function listJobs(): Promise<JobSummary[]> {
  const res = await fetch(`${BASE}/jobs`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function deleteJobReq(id: string): Promise<void> {
  await fetch(`${BASE}/jobs/${id}`, { method: "DELETE" });
}

export async function updateSegment(
  jobId: string, idx: number,
  patch: Partial<Pick<Segment, "text_translated" | "voice" | "speed" | "skip" | "speaker">>,
): Promise<Segment> {
  const res = await fetch(`${BASE}/jobs/${jobId}/segments/${idx}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export async function previewSegment(jobId: string, idx: number): Promise<{ url: string; audio_duration: number; slot_duration: number }> {
  const res = await fetch(`${BASE}/jobs/${jobId}/preview/${idx}`, { method: "POST" });
  if (!res.ok) throw new Error(await res.text());
  const data = await res.json();
  return { ...data, url: `${BASE}${data.url}` };
}

export async function renderJob(jobId: string, audioMode: "mute" | "duck"): Promise<Job> {
  const res = await fetch(`${BASE}/jobs/${jobId}/render`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ audio_mode: audioMode }),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export function downloadUrl(jobId: string): string {
  return `${BASE}/jobs/${jobId}/download`;
}

export function jobVideoUrl(jobId: string): string {
  return `${BASE}/jobs/${jobId}/video`;
}

export function snippetUrl(jobId: string, idx: number): string {
  return `${BASE}/jobs/${jobId}/audio-snippet/${idx}`;
}

export function voiceSampleUrl(voice: string): string {
  return `${BASE}/voice-sample/${voice}`;
}

export function vnSrtUrl(jobId: string): string {
  return `${BASE}/jobs/${jobId}/srt-vn`;
}
