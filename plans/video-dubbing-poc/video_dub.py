"""
PoC: Video + SRT (EN/CN) -> Vietnamese dubbed video.

Pipeline:
  1. Parse SRT (or extract embedded if --extract-sub)
  2. Translate (Argos offline default, or Google/DeepL via deep-translator)
  3. TTS per segment via Supertonic WS (must be running on ws://127.0.0.1:8765)
  4. Time-align: speed-fit within [0.9, 1.5], else rubberband
  5. Build TTS audio track with silence + offsets
  6. Mix (mute orig OR duck) + mux back into video via ffmpeg

Usage:
  python video-dub.py input.mp4 input.srt --src-lang en --voice F1 --out out.mp4
  python video-dub.py input.mp4 input.srt --translator google
  python video-dub.py input.mp4 --extract-sub --src-lang en
"""
from __future__ import annotations
import argparse, asyncio, hashlib, io, json, os, re, subprocess, sys, time, wave
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

sys.stdout.reconfigure(encoding="utf-8")

# Auto-load .env from cwd or any parent directory (so CLI works from anywhere).
# Keeps API keys (GEMINI_API_KEY, GROQ_API_KEY, DEEPL_API_KEY) in one place.
try:
    from dotenv import load_dotenv, find_dotenv
    load_dotenv(find_dotenv(usecwd=True))
except ImportError:
    pass  # dotenv optional — env vars can still be set manually

import srt as srt_lib
import websockets


# ----------------------------- Data model ------------------------------

@dataclass
class Segment:
    idx: int
    start: float                  # seconds
    end: float
    text_original: str
    text_translated: Optional[str] = None
    voice: str = "F1"
    speed: float = 1.05
    wav_path: Optional[Path] = None
    audio_duration: float = 0.0
    align_action: str = ""         # "pad" | "speed" | "rubberband" | "overflow" | "warn"
    skip: bool = False
    speaker: Optional[str] = None  # parsed from "[NAME]:" prefix or <v Name>
    # Set by populate_effective_slot(): time available until NEXT speaking segment starts.
    # Exploits silence between Whisper cues for more natural VN pace.
    effective_slot: float = 0.0

    @property
    def slot_duration(self) -> float:
        return self.end - self.start


# ----------------------------- Sub extraction ------------------------------

NON_SPEECH_PATTERNS = ["♪", "[music]", "[applause]", "[laughter]", "[cheering]"]

# Speaker prefix patterns: "[NAME]: text", "NAME: text" (all caps name), "<v Name>text"
_SPEAKER_BRACKET = re.compile(r"^\[([A-Za-z][\w\s\-']{0,30})\]\s*:?\s*(.+)$", re.DOTALL)
_SPEAKER_CAPS    = re.compile(r"^([A-Z][A-Z\s]{1,30}[A-Z])\s*:\s*(.+)$", re.DOTALL)
_SPEAKER_WEBVTT  = re.compile(r"^<v\s+([^>]+)>(.+?)(?:</v>)?$", re.DOTALL)


def parse_speaker(text: str) -> tuple[Optional[str], str]:
    """Extract speaker tag from common subtitle conventions. Return (speaker, clean_text)."""
    for pat in (_SPEAKER_WEBVTT, _SPEAKER_BRACKET, _SPEAKER_CAPS):
        m = pat.match(text)
        if m:
            return m.group(1).strip(), m.group(2).strip()
    return None, text


def load_srt(path: Path) -> list[Segment]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    segs: list[Segment] = []
    for i, item in enumerate(srt_lib.parse(raw), start=1):
        text = item.content.replace("\n", " ").strip()
        if not text:
            continue
        skip = any(p.lower() in text.lower() for p in NON_SPEECH_PATTERNS)
        speaker, clean = parse_speaker(text)
        segs.append(Segment(
            idx=i,
            start=item.start.total_seconds(),
            end=item.end.total_seconds(),
            text_original=clean,
            skip=skip,
            speaker=speaker,
        ))
    return segs


def apply_speaker_map(segments: list[Segment], mapping: dict[str, str], default_voice: str) -> None:
    """Assign voice per segment based on speaker -> voice mapping (case-insensitive)."""
    cmap = {k.upper(): v for k, v in mapping.items()}
    for s in segments:
        if s.speaker and s.speaker.upper() in cmap:
            s.voice = cmap[s.speaker.upper()]
        else:
            s.voice = default_voice


def parse_speaker_map(spec: Optional[str]) -> dict[str, str]:
    """Parse 'JOHN=M1,MARY=F2' or JSON file path."""
    if not spec:
        return {}
    if spec.endswith(".json") and Path(spec).exists():
        return {k: v for k, v in json.loads(Path(spec).read_text(encoding="utf-8")).items()}
    result = {}
    for pair in spec.split(","):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        result[k.strip()] = v.strip()
    return result


# ----------------------------- Cue merging ------------------------------

def merge_adjacent_cues(segments: list[Segment], max_gap_ms: int = 500,
                        max_total_s: float = 10.0) -> list[Segment]:
    """Merge consecutive segments where gap < max_gap_ms AND same speaker.

    YouTube auto-captions often split sentences across 2-3 cues with ~10ms gap.
    Merging gives translator more context AND wider slots for VN (which is ~30%
    longer than EN at the same speaking rate).

    Combined duration capped at max_total_s to preserve natural breath breaks.
    """
    if not segments:
        return segments
    out: list[Segment] = []
    cur = _clone_seg(segments[0])
    for nxt in segments[1:]:
        gap = (nxt.start - cur.end) * 1000
        combined = nxt.end - cur.start
        same_speaker = cur.speaker == nxt.speaker
        if (gap < max_gap_ms and combined <= max_total_s and same_speaker
                and not cur.skip and not nxt.skip):
            # Merge: extend end, concat text with space
            cur.end = nxt.end
            cur.text_original = (cur.text_original + " " + nxt.text_original).strip()
        else:
            out.append(cur)
            cur = _clone_seg(nxt)
    out.append(cur)
    # Re-index
    for i, s in enumerate(out, start=1):
        s.idx = i
    return out


def _clone_seg(s: Segment) -> Segment:
    return Segment(
        idx=s.idx, start=s.start, end=s.end,
        text_original=s.text_original, speaker=s.speaker, skip=s.skip,
    )


# ----------------------------- Smart speed estimation ------------------------------

# VN speaking rate at speed=1.05 (Supertonic default): ~14 chars/sec (empirical)
VN_CHARS_PER_SEC_AT_DEFAULT = 14.0
DEFAULT_SPEED = 1.05
SPEED_CAP = 1.50   # balanced: natural-ish, allows most VN translations to fit without trim


def populate_effective_slot(segments: list[Segment]) -> None:
    """Set seg.effective_slot = time available until next speaking segment starts.

    Whisper produces sentence-level cues with natural silence between them. Using
    this wider slot for speed estimation prevents over-compressing VN audio that
    sounds rushed. The build_tts_track stage still enforces no-overlap with safety
    gap, so this only RELAXES the speed estimate.
    """
    active = [s for s in segments if not s.skip]
    for i, s in enumerate(active):
        next_start = active[i + 1].start if i + 1 < len(active) else max(s.end + 5.0, s.end)
        s.effective_slot = max(s.end - s.start, next_start - s.start - 0.05)  # tiny safety


def estimate_speed_for_slot(translated_text: str, slot_seconds: float,
                             default_speed: float = DEFAULT_SPEED,
                             cap: float = SPEED_CAP) -> float:
    """Pre-compute TTS speed needed so audio fits the slot without post-stretching.

    Better quality than post-process time-stretch: prosody adapts naturally.
    """
    if not translated_text or slot_seconds <= 0:
        return default_speed
    chars = len(translated_text)
    expected_seconds_at_default = chars / VN_CHARS_PER_SEC_AT_DEFAULT
    if expected_seconds_at_default <= slot_seconds:
        return default_speed
    needed = default_speed * (expected_seconds_at_default / slot_seconds)
    return min(needed, cap)


# ----------------------------- Glossary ------------------------------

def load_glossary(path: Optional[str]) -> dict[str, str]:
    """Glossary JSON: {source_term: target_term}. Same key=value means 'protect as-is'."""
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        print(f"[warn] glossary not found: {p}")
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


# NATO phonetic words used as placeholders — survive MT untranslated (no digits,
# no punctuation, look like proper nouns). Supports up to 26 unique terms / segment.
_PHONETIC = [
    "Zalpha", "Zbravo", "Zcharlie", "Zdelta", "Zecho", "Zfoxtrot",
    "Zgolf", "Zhotel", "Zindia", "Zjuliet", "Zkilo", "Zlima",
    "Zmike", "Znovember", "Zoscar", "Zpapa", "Zquebec", "Zromeo",
    "Zsierra", "Ztango", "Zuniform", "Zvictor", "Zwhiskey", "Zxray",
    "Zyankee", "Zzulu",
]


def apply_glossary_pre(text: str, glossary: dict[str, str]) -> tuple[str, list[str]]:
    """Replace each source term with a phonetic placeholder unlikely to be translated.
    Returns (protected_text, [target_values_in_order])."""
    if not glossary:
        return text, []
    targets = []
    out = text
    for src in sorted(glossary, key=len, reverse=True):
        pattern = re.compile(r"\b" + re.escape(src) + r"\b", re.IGNORECASE)
        while pattern.search(out):
            if len(targets) >= len(_PHONETIC):
                break
            placeholder = _PHONETIC[len(targets)]
            targets.append(glossary[src])
            out = pattern.sub(placeholder, out, count=1)
    return out, targets


def apply_glossary_post(translated: str, targets: list[str]) -> str:
    """Restore phonetic placeholders with target glossary values."""
    out = translated
    for i, tgt in enumerate(targets):
        # MT may slightly alter case or add space; allow inner whitespace
        ph = _PHONETIC[i]
        # Match letters with optional whitespace between them, case-insensitive
        flexible = r"\s*".join(re.escape(c) for c in ph)
        out = re.sub(flexible, tgt, out, flags=re.IGNORECASE)
    return out


def extract_embedded_sub(video: Path, out_srt: Path) -> bool:
    """Extract first subtitle stream to SRT. Returns True if succeeded."""
    cmd = ["ffmpeg", "-y", "-i", str(video), "-map", "0:s:0", str(out_srt)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    return res.returncode == 0 and out_srt.exists()


# ----------------------------- Whisper ASR ------------------------------

def transcribe_with_whisper(video: Path, out_srt: Path,
                            model_size: str = "small",
                            language: Optional[str] = None) -> None:
    """Re-transcribe video audio with faster-whisper, write SRT with sentence-level cues.

    Why: YouTube auto-captions split sentences mid-phrase; Whisper produces clean
    sentence boundaries with punctuation, dramatically improving downstream MT quality.

    `language`: ISO code (en/zh/ja/ko/...). None = auto-detect.
    `model_size`: tiny/base/small/medium/large-v3 (default small, ~244MB).
    """
    from faster_whisper import WhisperModel
    import datetime as _dt

    # Extract mono 16k WAV (Whisper-friendly format) — keeps memory low for long videos.
    audio_wav = video.with_suffix(".whisper.wav")
    subprocess.run([
        "ffmpeg", "-y", "-i", str(video),
        "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le",
        str(audio_wav),
    ], check=True, capture_output=True)

    print(f"[whisper] loading model={model_size} (CPU int8)…")
    # int8 quantized = ~4x smaller memory, similar quality. CPU works fine for small/base.
    model = WhisperModel(model_size, device="cpu", compute_type="int8")

    print(f"[whisper] transcribing… (language={'auto' if not language else language})")
    segments_iter, info = model.transcribe(
        str(audio_wav),
        language=language,
        beam_size=5,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        word_timestamps=True,      # needed for sentence-boundary split below
    )
    print(f"[whisper] detected language: {info.language} (prob {info.language_probability:.2f})")

    # Convert to SRT; split each cue at sentence boundary (. ! ?) using word timing.
    # Why: long Whisper cues (2+ sentences) leave VN no room to breathe; finer cues
    # give VN translation tighter slots that better match length-wise.
    cues = []
    raw_count = 0
    for seg in segments_iter:
        raw_count += 1
        cues.extend(_split_segment_at_sentences(seg))

    # Re-index and merge any sub-cues that came out too short (< 1.0s)
    cues = _merge_too_short_cues(cues, min_dur=1.0)
    for i, c in enumerate(cues, start=1):
        c.index = i

    out_srt.write_text(srt_lib.compose(cues), encoding="utf-8")
    audio_wav.unlink(missing_ok=True)
    print(f"[whisper] {raw_count} raw segments -> {len(cues)} sentence-level cues -> {out_srt}")


_SENT_END = re.compile(r"[.!?]['\")\]]?\s*$")


def _split_segment_at_sentences(seg) -> list:
    """Use word timestamps to break a Whisper segment at sentence boundaries."""
    import datetime as _dt
    words = list(getattr(seg, "words", None) or [])
    if not words:
        return [srt_lib.Subtitle(index=0,
                                  start=_dt.timedelta(seconds=seg.start),
                                  end=_dt.timedelta(seconds=seg.end),
                                  content=seg.text.strip())]
    sentences: list[tuple[float, float, str]] = []
    cur_words: list = []
    for w in words:
        cur_words.append(w)
        if _SENT_END.search(w.word):
            text = "".join(x.word for x in cur_words).strip()
            sentences.append((cur_words[0].start, cur_words[-1].end, text))
            cur_words = []
    if cur_words:
        text = "".join(x.word for x in cur_words).strip()
        sentences.append((cur_words[0].start, cur_words[-1].end, text))

    return [srt_lib.Subtitle(index=0,
                              start=_dt.timedelta(seconds=s),
                              end=_dt.timedelta(seconds=e),
                              content=t)
            for s, e, t in sentences if t]


def _merge_too_short_cues(cues: list, min_dur: float = 1.0) -> list:
    """If a cue lasts < min_dur, merge it with the NEXT cue (preserves natural flow)."""
    if len(cues) <= 1:
        return cues
    import datetime as _dt
    out = []
    i = 0
    while i < len(cues):
        cur = cues[i]
        cur_dur = (cur.end - cur.start).total_seconds()
        if cur_dur < min_dur and i + 1 < len(cues):
            nxt = cues[i + 1]
            cues[i + 1] = srt_lib.Subtitle(
                index=0, start=cur.start, end=nxt.end,
                content=(cur.content + " " + nxt.content).strip(),
            )
            i += 1
            continue
        out.append(cur)
        i += 1
    return out


# ----------------------------- Translation ------------------------------

class Translator:
    """Translator interface. `max_seconds` is an OPTIONAL hint for length-aware
    backends (LLM); plain MT backends (Argos, Google, DeepL) ignore it."""
    def translate(self, text: str, src: str, tgt: str, max_seconds: Optional[float] = None) -> str: ...


# -------- LLM-backed translators (Ollama / Gemini / Groq) --------

_LLM_SYSTEM_PROMPT = """You are an expert subtitle/voiceover translator.

Your job: render the source sentence into the target language for a video dub.
You will be given a character budget. You MUST aim for the upper half of the budget
({target_chars}-{max_chars} chars). Translations that are 50-70% of the budget LOSE
information the viewer needs and cause awkward silence in the video.

Hard constraints:
- HARD MAX: {max_chars} chars (anything longer is cut mid-word at render time).
- HARD MIN to aim for: {target_chars} chars — only go below if the entire source
  sentence is shorter (e.g. "Yes." -> "Vâng.").
- Keep proper nouns unchanged (Pluto, iPhone, Dawn Mission, NASA, Ceres, etc.).
- Preserve numbers, units, dates.
- Match source register (casual vs formal).
- Output ONE line — no quotes, no preamble, no Markdown."""


_LLM_USER_PROMPT = """Source sentence ({src_name}, {src_chars} chars):
{text}

Translate to {tgt_name}. Target length: {target_chars}-{max_chars} chars.
Use as much of the budget as needed to preserve the source meaning."""


def _budget_chars(max_seconds: float) -> int:
    """Convert speakable-seconds to character budget for VN (14 chars/sec)."""
    return max(20, int(max_seconds * 14.0))

_LANG_NAMES = {
    "en": "English", "vi": "Vietnamese", "zh": "Chinese", "ja": "Japanese",
    "ko": "Korean", "fr": "French", "de": "German", "es": "Spanish",
    "pt": "Portuguese", "it": "Italian",
}


def _lang_name(code: str) -> str:
    return _LANG_NAMES.get(code.lower(), code)


class LLMTranslatorBase(Translator):
    """Base for length-aware LLM translators. Subclasses implement _call_llm(prompt)."""

    DEFAULT_MAX_SECONDS = 6.0   # fallback if caller doesn't pass max_seconds

    def _build_messages(self, text: str, src: str, tgt: str, max_seconds: Optional[float]) -> tuple[str, str]:
        """Return (system_prompt, user_prompt) — translators that don't support
        system messages can just concatenate them."""
        secs = max_seconds or self.DEFAULT_MAX_SECONDS
        max_chars = _budget_chars(secs)
        target_chars = max(15, int(max_chars * 0.80))
        sys_msg = _LLM_SYSTEM_PROMPT.format(target_chars=target_chars, max_chars=max_chars)
        user_msg = _LLM_USER_PROMPT.format(
            src_name=_lang_name(src),
            tgt_name=_lang_name(tgt),
            src_chars=len(text),
            target_chars=target_chars,
            max_chars=max_chars,
            text=text,
        )
        return sys_msg, user_msg

    def translate(self, text: str, src: str, tgt: str, max_seconds: Optional[float] = None) -> str:
        sys_msg, user_msg = self._build_messages(text, src, tgt, max_seconds)
        secs = max_seconds or self.DEFAULT_MAX_SECONDS
        max_chars = _budget_chars(secs)
        # Some LLMs ignore exact char limits; one retry with stronger nudge if too long.
        raw = self._call_llm(sys_msg, user_msg)
        out = _clean_llm_output(raw)
        if len(out) > int(max_chars * 1.15):  # allow tiny slack
            retry_user = (
                user_msg + f"\n\nYour previous output was {len(out)} chars (way over the {max_chars} max). "
                f"Now compress it to UNDER {max_chars} characters while still preserving the key meaning. "
                "Drop the least essential adjectives and clauses first."
            )
            raw = self._call_llm(sys_msg, retry_user)
            out = _clean_llm_output(raw)
        return out

    def _call_llm(self, system: str, user: str) -> str:
        raise NotImplementedError


def _clean_llm_output(text: str) -> str:
    """Strip common LLM artifacts: quotes, markdown, leading 'Translation:' labels."""
    text = text.strip()
    # Remove fenced code if any
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(l for l in lines if not l.startswith("```")).strip()
    # Strip surrounding quotes
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        text = text[1:-1].strip()
    # Strip leading label
    for prefix in ("Translation:", "Vietnamese translation:", "Output:", "VN:"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    return text


class OllamaTranslator(LLMTranslatorBase):
    """Local LLM via Ollama (https://ollama.com). 100% offline, free."""

    def __init__(self, model: str = "qwen2.5:7b", host: str = "http://localhost:11434"):
        import ollama  # lazy import
        self.client = ollama.Client(host=host)
        self.model = model
        # Validate model is pulled — fail fast with actionable message
        try:
            self.client.list()
        except Exception as e:
            raise RuntimeError(f"Cannot reach Ollama at {host}. Is `ollama serve` running? {e}")

    def _call_llm(self, system: str, user: str) -> str:
        resp = self.client.chat(
            model=self.model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            options={"temperature": 0.3, "top_p": 0.9},
        )
        return resp["message"]["content"]


class GeminiTranslator(LLMTranslatorBase):
    """Google Gemini Flash. Free tier (1500 req/day). Needs GEMINI_API_KEY env var.
    Uses the modern `google-genai` SDK (replacing deprecated google.generativeai)."""

    def __init__(self, model: str = "gemini-2.0-flash-lite"):
        from google import genai  # lazy import
        from google.genai import types
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY env var required. Get free key at https://aistudio.google.com")
        self.client = genai.Client(api_key=key)
        self.model = model
        self._gen_config = types.GenerateContentConfig(temperature=0.3, top_p=0.9)

    def _call_llm(self, system: str, user: str) -> str:
        # Gemini: system_instruction + contents
        from google.genai import types
        config = types.GenerateContentConfig(
            temperature=0.3, top_p=0.9, system_instruction=system,
        )
        resp = self.client.models.generate_content(
            model=self.model, contents=user, config=config,
        )
        return resp.text or ""


class GroqTranslator(LLMTranslatorBase):
    """Groq cloud inference for open models. Free tier ~14k req/day. Needs GROQ_API_KEY."""

    def __init__(self, model: str = "llama-3.3-70b-versatile"):
        from groq import Groq  # lazy
        key = os.environ.get("GROQ_API_KEY")
        if not key:
            raise RuntimeError("GROQ_API_KEY env var required. Free key at https://console.groq.com")
        self.client = Groq(api_key=key)
        self.model = model

    def _call_llm(self, system: str, user: str) -> str:
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            temperature=0.3, top_p=0.9,
        )
        return resp.choices[0].message.content or ""


# -------- Classic MT (no length awareness) --------

class ArgosTranslator(Translator):
    """Offline. Requires `argostranslate package install` to download model."""

    def __init__(self):
        import argostranslate.package, argostranslate.translate
        self.argo_pkg = argostranslate.package
        self.argo_tr = argostranslate.translate

    def ensure_pair(self, src: str, tgt: str) -> None:
        self.argo_pkg.update_package_index()
        available = self.argo_pkg.get_available_packages()
        installed = {(p.from_code, p.to_code) for p in self.argo_pkg.get_installed_packages()}
        # Argos may need pivot via English for some pairs (e.g. zh->vi)
        direct = next((p for p in available if p.from_code == src and p.to_code == tgt), None)
        chain = []
        if direct:
            chain = [direct]
        elif src != "en" and tgt != "en":
            p1 = next((p for p in available if p.from_code == src and p.to_code == "en"), None)
            p2 = next((p for p in available if p.from_code == "en" and p.to_code == tgt), None)
            if p1 and p2:
                chain = [p1, p2]
        if not chain:
            raise RuntimeError(f"Argos has no package for {src}->{tgt}")
        for p in chain:
            if (p.from_code, p.to_code) not in installed:
                print(f"[argos] downloading model {p.from_code}->{p.to_code} ...")
                self.argo_pkg.install_from_path(p.download())

    def translate(self, text: str, src: str, tgt: str) -> str:
        self.ensure_pair(src, tgt)
        return self.argo_tr.translate(text, src, tgt)


class DeepTranslator(Translator):
    """Wrapper over deep-translator: google (free unofficial) or deepl (needs api key)."""

    def __init__(self, provider: str):
        from deep_translator import GoogleTranslator, DeeplTranslator
        self.provider = provider
        self._google = GoogleTranslator
        self._deepl = DeeplTranslator

    def translate(self, text: str, src: str, tgt: str) -> str:
        if self.provider == "google":
            return self._google(source=src, target=tgt).translate(text)
        elif self.provider == "deepl":
            key = os.environ.get("DEEPL_API_KEY")
            if not key:
                raise RuntimeError("DEEPL_API_KEY env var required")
            return self._deepl(api_key=key, source=src, target=tgt).translate(text)
        raise ValueError(f"Unknown provider: {self.provider}")


def make_translator(name: str, **kwargs) -> Translator:
    """Factory. Extra kwargs forwarded to LLM translator constructors."""
    name = name.lower()
    if name == "argos":
        return ArgosTranslator()
    if name in ("google", "deepl"):
        return DeepTranslator(name)
    if name == "ollama":
        return OllamaTranslator(
            model=kwargs.get("ollama_model", "qwen2.5:7b"),
            host=kwargs.get("ollama_host", "http://localhost:11434"),
        )
    if name == "gemini":
        return GeminiTranslator(model=kwargs.get("gemini_model", "gemini-2.0-flash-lite"))
    if name == "groq":
        return GroqTranslator(model=kwargs.get("groq_model", "llama-3.3-70b-versatile"))
    raise ValueError(f"Unknown translator: {name}")


# ----------------------------- TTS via Supertonic WS ------------------------------

TTS_URL = os.environ.get("SUPERTONIC_WS_URL", "ws://127.0.0.1:8765")


async def tts_render(segments: list[Segment], voice: str, target_lang: str, out_dir: Path) -> None:
    """Render WAVs in parallel via Supertonic WS server.

    Server batches requests in a 100ms window so concurrent send -> efficient.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    async with websockets.connect(TTS_URL, max_size=20 * 1024 * 1024) as ws:
        # Drain handshake
        await ws.recv()

        pending: dict[int, Segment] = {}
        async def receiver():
            received = 0
            head_meta = None
            while received < len(pending):
                msg = await ws.recv()
                if isinstance(msg, (bytes, bytearray, memoryview)):
                    if head_meta is None:
                        continue
                    seg = pending[head_meta["_idx"]]
                    seg.wav_path = out_dir / f"seg_{seg.idx:04d}.wav"
                    seg.wav_path.write_bytes(bytes(msg))
                    with wave.open(str(seg.wav_path)) as w:
                        seg.audio_duration = w.getnframes() / w.getframerate()
                    print(f"[tts] {seg.idx:3d} dur={seg.audio_duration:.2f}s slot={seg.slot_duration:.2f}s")
                    head_meta = None
                    received += 1
                else:
                    meta = json.loads(msg)
                    if meta.get("type") == "audio_meta":
                        # Match by text echo (server sends text back)
                        for s in pending.values():
                            if s.text_translated == meta.get("text") and (s.wav_path is None):
                                meta["_idx"] = s.idx
                                head_meta = meta
                                break

        # Send all requests up front
        active = [s for s in segments if s.text_translated and not s.skip]
        for s in active:
            pending[s.idx] = s
            await ws.send(json.dumps({
                "text": s.text_translated,
                "lang": target_lang,
                "voice": s.voice or voice,
                "speed": s.speed,
            }))
        # Wait results
        await asyncio.wait_for(receiver(), timeout=60 * max(10, len(active)))


# ----------------------------- Time alignment ------------------------------

MAX_COMPRESS_RATIO = 1.6   # combined with speed cap 1.50 -> max 2.40x natural rate


def align_segment(seg: Segment) -> None:
    """Stretch/compress TTS audio to fit effective_slot (slot extended by silence to next cue)."""
    if not seg.wav_path:
        seg.align_action = "skip"
        return
    if seg.audio_duration <= 0.05:
        seg.align_action = "skip"
        return
    target_slot = seg.effective_slot if seg.effective_slot > 0 else seg.slot_duration
    ratio = seg.audio_duration / target_slot
    if ratio <= 1.05:
        seg.align_action = "pad" if ratio <= 1.0 else "speed"
        return

    target_ratio = min(ratio, MAX_COMPRESS_RATIO)
    stretch = 1.0 / target_ratio
    _rubberband_stretch(seg.wav_path, stretch)
    with wave.open(str(seg.wav_path)) as w:
        seg.audio_duration = w.getnframes() / w.getframerate()
    if target_ratio >= ratio - 0.01:
        seg.align_action = "compressed"
    else:
        seg.align_action = "compressed_capped"
        print(f"[warn] seg #{seg.idx} compressed to {MAX_COMPRESS_RATIO}x but still "
              f"{seg.audio_duration:.2f}s > eff_slot {target_slot:.2f}s; will hard-trim")


def _rubberband_stretch(wav_path: Path, stretch: float) -> None:
    """Time-stretch while preserving pitch. Prefer rubberband (better quality);
    fall back to librosa phase vocoder (pure Python, no system dep)."""
    import soundfile as sf
    data, sr = sf.read(str(wav_path))
    # stretch < 1 means SHORTER output (compress in time)
    try:
        import pyrubberband as pyrb
        out = pyrb.time_stretch(data, sr, 1.0 / stretch)
    except (RuntimeError, FileNotFoundError):
        import librosa
        # librosa.effects.time_stretch: rate > 1 -> faster/shorter
        out = librosa.effects.time_stretch(data.astype("float32"), rate=1.0 / stretch)
    sf.write(str(wav_path), out, sr)


# ----------------------------- Audio assembly ------------------------------

def build_tts_track(segments: list[Segment], total_duration: float, out_wav: Path,
                    sr: int = 44100, gap_ms: int = 50, fade_ms: int = 40) -> None:
    """Compose a single WAV: silence base + each TTS segment placed at its start.

    Hard-prevents overlap by trimming each segment to end at most `gap_ms` before
    the NEXT placed segment starts. A short fade-out (`fade_ms`) is applied to
    trimmed segments to avoid pop/click.
    """
    import soundfile as sf
    import numpy as np

    n = int(total_duration * sr) + 1
    track = np.zeros(n, dtype=np.float32)

    # Pre-compute placement boundary per segment (start of NEXT active segment)
    placeable = [s for s in segments if s.wav_path and not s.skip]
    fade_n = int(fade_ms / 1000 * sr)
    gap_n = int(gap_ms / 1000 * sr)

    for i, s in enumerate(placeable):
        data, src_sr = sf.read(str(s.wav_path), always_2d=False)
        if data.ndim > 1:
            data = data.mean(axis=1)
        if src_sr != sr:
            print(f"[warn] seg {s.idx} sr {src_sr} != {sr}, skipping (no resample)")
            continue
        data = data.astype(np.float32)

        start_n = int(s.start * sr)
        # Max end: next placeable seg start (cascading the safety gap), OR end of track.
        # For last segment, allow extension to the very end of video — no point trimming
        # if there is unused silence after.
        next_start_n = int(placeable[i + 1].start * sr) if i + 1 < len(placeable) else n
        max_end_n = max(start_n + 1, next_start_n - gap_n)
        end_n = min(start_n + len(data), max_end_n, n)

        slice_len = end_n - start_n
        if slice_len <= 0:
            print(f"[warn] seg {s.idx} no room to place (start {s.start:.2f}s)")
            continue
        chunk = data[:slice_len].copy()

        # Apply fade-out if we trimmed (chunk shorter than original audio)
        if slice_len < len(data) and fade_n > 0:
            fn = min(fade_n, slice_len)
            chunk[-fn:] *= np.linspace(1.0, 0.0, fn, dtype=np.float32)
            trimmed_ms = (len(data) - slice_len) / sr * 1000
            print(f"[trim] seg {s.idx} trimmed {trimmed_ms:.0f}ms to avoid overlap")

        track[start_n:end_n] += chunk

    # Normalize to avoid clipping
    peak = float(np.max(np.abs(track))) if len(track) else 0
    if peak > 1.0:
        track /= peak
    sf.write(str(out_wav), track, sr, subtype="PCM_16")


# ----------------------------- Speaker diarization (pyannote) ------------------------------

def diarize_speakers(video: Path, work_dir: Path,
                     hf_token: Optional[str] = None,
                     cache_ok: bool = True) -> list[tuple[float, float, str]]:
    """Detect 'who spoke when' using pyannote/speaker-diarization-3.1.

    NOTE (2026-05): pyannote.audio on Windows currently conflicts with the
    torch/torchaudio/numpy versions required by Demucs+Whisper+Supertonic.
    Diarization is **disabled** in this build. Use one of these alternatives:

      1. Subtitle speaker tags: include "[NAME]: text" or "<v Name>text" in your SRT;
         the parser auto-assigns speakers per cue.
      2. Manual mapping: pass `--speaker-map "SPEAKER_00=F2,SPEAKER_01=M1"`.
      3. Web UI: change the Voice dropdown per row in the editor table.

    To enable diarization, install pyannote.audio in a SEPARATE venv:
      uv venv --python 3.11 .venv-diarize
      uv pip install --python .venv-diarize/Scripts/python.exe pyannote.audio==3.3.2
      # then run a sidecar script that outputs diarization JSON, and feed it back.
    """
    # Try to import. If pyannote+deps not compatible -> bail with a clear message.
    try:
        from pyannote.audio import Pipeline  # noqa: F401
    except (ImportError, AttributeError) as e:
        raise RuntimeError(
            "Speaker diarization (pyannote.audio) is not available in this venv "
            f"due to Windows dep conflict: {e}. "
            "See diarize_speakers docstring for alternatives."
        )
    cache_file = work_dir / "diarization.json"
    if cache_ok and cache_file.exists():
        print(f"[diarize] using cached {cache_file}")
        return [(d["start"], d["end"], d["speaker"]) for d in json.loads(cache_file.read_text())]

    token = hf_token or os.environ.get("HF_TOKEN")
    if not token:
        raise RuntimeError(
            "HF_TOKEN env var required for speaker diarization. "
            "See .env.example for setup steps."
        )

    # Extract mono 16kHz audio (pyannote prefers this)
    audio_path = work_dir / "diarize_audio.wav"
    subprocess.run([
        "ffmpeg", "-y", "-i", str(video),
        "-vn", "-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le",
        str(audio_path),
    ], check=True, capture_output=True)

    print("[diarize] loading pyannote model (first run: ~100 MB download)...")
    from pyannote.audio import Pipeline
    # Newer pyannote uses `token=`, older uses `use_auth_token=`. Try both.
    try:
        pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", token=token)
    except TypeError:
        pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", use_auth_token=token)

    print("[diarize] processing... (~2-5s per minute on CPU)")
    t0 = time.time()
    diarization = pipeline(str(audio_path))
    intervals: list[tuple[float, float, str]] = []
    for turn, _, speaker in diarization.itertracks(yield_label=True):
        intervals.append((turn.start, turn.end, speaker))
    intervals.sort(key=lambda x: x[0])
    print(f"[diarize] done in {time.time()-t0:.1f}s, found {len(set(i[2] for i in intervals))} speakers")

    cache_file.write_text(json.dumps(
        [{"start": s, "end": e, "speaker": sp} for s, e, sp in intervals],
        indent=2,
    ))
    audio_path.unlink(missing_ok=True)
    return intervals


def assign_speakers_to_segments(segments: list[Segment],
                                 diar_intervals: list[tuple[float, float, str]]) -> None:
    """For each Whisper segment, assign the speaker who spoke the MOST during it."""
    for s in segments:
        if s.skip:
            continue
        # Sum overlap per speaker
        overlap_by_spk: dict[str, float] = {}
        for d_start, d_end, spk in diar_intervals:
            overlap = max(0.0, min(s.end, d_end) - max(s.start, d_start))
            if overlap > 0:
                overlap_by_spk[spk] = overlap_by_spk.get(spk, 0) + overlap
        if overlap_by_spk:
            s.speaker = max(overlap_by_spk.items(), key=lambda kv: kv[1])[0]


# Default voice pool ordered for diverse multi-speaker dubs.
DEFAULT_VOICE_POOL = ["F1", "M1", "F2", "M2", "F3", "M3", "F4", "M4", "F5", "M5"]


def auto_voice_mapping(segments: list[Segment],
                        voice_pool: Optional[list[str]] = None) -> dict[str, str]:
    """Map detected SPEAKER_XX -> Supertonic voice. Most-talked speaker -> first voice."""
    pool = voice_pool or DEFAULT_VOICE_POOL
    # Total speech time per speaker
    totals: dict[str, float] = {}
    for s in segments:
        if s.speaker and not s.skip:
            totals[s.speaker] = totals.get(s.speaker, 0) + s.slot_duration
    # Sort speakers by descending talk time
    ranked = sorted(totals.items(), key=lambda kv: -kv[1])
    mapping: dict[str, str] = {}
    for i, (spk, _) in enumerate(ranked):
        mapping[spk] = pool[i % len(pool)]
    return mapping


# ----------------------------- Source separation (Demucs) ------------------------------

def separate_audio_bgm(video: Path, work_dir: Path,
                       model: str = "htdemucs",
                       cache_ok: bool = True) -> Path:
    """Extract audio from video, separate vocals/BGM via Demucs Python API.

    Uses Demucs's apply_model directly (bypassing the CLI which needs torchaudio.save
    which needs torchcodec which doesn't ship a working Windows binary in 2026).

    Returns path to BGM (no_vocals) WAV ready to mix with TTS overlay.
    """
    bgm_path = work_dir / "bgm.wav"
    if cache_ok and bgm_path.exists():
        print(f"[demucs] using cached {bgm_path}")
        return bgm_path

    # Step 1: extract audio from video (stereo, 44.1kHz, PCM)
    audio_full = work_dir / "audio_full.wav"
    print("[demucs] extracting audio from video...")
    subprocess.run([
        "ffmpeg", "-y", "-i", str(video),
        "-vn", "-ac", "2", "-ar", "44100", "-acodec", "pcm_s16le",
        str(audio_full),
    ], check=True, capture_output=True)

    # Step 2: load + separate via Demucs Python API (no CLI / no torchaudio.save)
    print(f"[demucs] separating with model={model}... (~2x audio duration on CPU)")
    t0 = time.time()
    import torch
    import soundfile as sf
    import numpy as np
    from demucs.pretrained import get_model
    from demucs.apply import apply_model

    # Load audio as float32 [-1, 1], shape (samples, channels)
    audio_np, sr = sf.read(str(audio_full), dtype="float32", always_2d=True)
    if audio_np.shape[1] == 1:  # mono -> stereo
        audio_np = np.repeat(audio_np, 2, axis=1)
    # demucs wants (batch, channels, samples)
    wav = torch.from_numpy(audio_np.T).unsqueeze(0)

    dem = get_model(model)
    dem.eval()
    # Resample if needed (demucs htdemucs trained on 44.1kHz — should match)
    if sr != dem.samplerate:
        import torchaudio.functional as taf
        wav = taf.resample(wav, sr, dem.samplerate)
        sr = dem.samplerate

    with torch.no_grad():
        # apply_model returns (batch, sources, channels, samples)
        sources = apply_model(dem, wav, device="cpu", progress=True, num_workers=0)[0]
    print(f"[demucs] done in {time.time()-t0:.1f}s")

    # source order: drums, bass, other, vocals (htdemucs)
    src_names = dem.sources
    vocal_idx = src_names.index("vocals")
    non_vocal = sum(sources[i] for i in range(len(src_names)) if i != vocal_idx)
    # Save as 16-bit PCM (channels, samples) -> sf wants (samples, channels)
    sf.write(str(bgm_path), non_vocal.T.cpu().numpy(), sr, subtype="PCM_16")

    audio_full.unlink(missing_ok=True)
    return bgm_path


def shutil_rmtree_safe(p: Path) -> None:
    import shutil
    if p.exists():
        shutil.rmtree(p, ignore_errors=True)


def ffprobe_duration(video: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True,
    )
    return float(res.stdout.strip())


def mix_and_mux(video: Path, tts_wav: Path, out_video: Path,
                audio_mode: str = "mute", duck_db: float = -12.0,
                bgm_wav: Optional[Path] = None) -> None:
    """Modes:
      - 'mute'      : drop original audio, only TTS
      - 'duck'      : keep original, sidechain-compress under TTS
      - 'separated' : use BGM-only stem (vocals removed via Demucs) mixed with TTS
                       → studio-grade: keeps music & SFX, no English voice bleed
    """
    if audio_mode == "mute":
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video),
            "-i", str(tts_wav),
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k",
            "-map", "0:v:0", "-map", "1:a:0",
            "-shortest", str(out_video),
        ]
    elif audio_mode == "separated":
        if not bgm_wav or not bgm_wav.exists():
            raise ValueError("separated mode requires a bgm_wav (from separate_audio_bgm)")
        # Mix BGM stem + TTS overlay; BGM at -6dB so VN voice sits on top clearly
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video),
            "-i", str(bgm_wav),
            "-i", str(tts_wav),
            "-filter_complex",
            "[1:a]volume=0.5[bgm];"
            "[bgm][2:a]amix=inputs=2:duration=longest:normalize=0[out]",
            "-map", "0:v:0", "-map", "[out]",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", str(out_video),
        ]
    else:  # duck
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video),
            "-i", str(tts_wav),
            "-filter_complex",
            "[0:a][1:a]sidechaincompress=threshold=0.05:ratio=8:attack=5:release=200[duck];"
            "[duck][1:a]amix=inputs=2:duration=longest:normalize=0[out]",
            "-map", "0:v:0", "-map", "[out]",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", str(out_video),
        ]
    print("[ffmpeg]", " ".join(cmd))
    subprocess.run(cmd, check=True)


# ----------------------------- Pipeline ------------------------------

async def run(args: argparse.Namespace) -> None:
    video = Path(args.video)
    work_dir = video.parent / f".{video.stem}-dub"
    work_dir.mkdir(exist_ok=True)

    # 1. Sub source: Whisper > embedded > external SRT
    if args.use_whisper:
        srt_path = work_dir / "whisper.srt"
        if not srt_path.exists() or args.refresh_whisper:
            transcribe_with_whisper(video, srt_path,
                                    model_size=args.whisper_model,
                                    language=args.src_lang if args.src_lang != "auto" else None)
        else:
            print(f"[whisper] using cached {srt_path}")
    elif args.extract_sub:
        srt_path = work_dir / "extracted.srt"
        if not extract_embedded_sub(video, srt_path):
            sys.exit("Failed to extract embedded subtitle.")
    else:
        srt_path = Path(args.srt)
    print(f"[sub] {srt_path}")

    segments = load_srt(srt_path)
    if args.merge:
        n0 = len(segments)
        segments = merge_adjacent_cues(segments, max_gap_ms=args.merge_gap_ms)
        print(f"[merge] {n0} -> {len(segments)} cues (gap<{args.merge_gap_ms}ms merged)")
    print(f"[sub] {len(segments)} segments")
    for s in segments[:3]:
        print(f"  #{s.idx} [{s.start:.2f}->{s.end:.2f}] {s.text_original[:60]}")

    # 2a. Populate effective_slot FIRST so length-aware translators can use it
    populate_effective_slot(segments)

    # 2b. Translate (length-aware for LLM backends, plain for argos/google/deepl)
    glossary = load_glossary(args.glossary)
    if glossary:
        print(f"[glossary] {len(glossary)} terms loaded")
    print(f"[translate] backend={args.translator} {args.src_lang}->vi")
    tr = make_translator(
        args.translator,
        ollama_model=args.ollama_model, ollama_host=args.ollama_host,
        gemini_model=args.gemini_model, groq_model=args.groq_model,
    )
    t0 = time.time()
    for s in segments:
        if s.skip:
            continue
        protected, targets = apply_glossary_pre(s.text_original, glossary)
        # Use STRICT slot_duration as budget — VN audio must fit the visual time window.
        # effective_slot (silence to next cue) is used later for SPEED tuning + align safety.
        translated = tr.translate(protected, args.src_lang, "vi", max_seconds=s.slot_duration)
        s.text_translated = apply_glossary_post(translated, targets)
    print(f"[translate] done in {time.time()-t0:.1f}s")

    # 2b. Speaker diarization (optional) + voice mapping
    if args.diarize:
        diar = diarize_speakers(video, work_dir)
        assign_speakers_to_segments(segments, diar)
        speakers_seen = {s.speaker for s in segments if s.speaker}
        if speakers_seen:
            auto_map = auto_voice_mapping(segments)
            # User --speaker-map overrides auto if any keys provided
            user_map = parse_speaker_map(args.speaker_map)
            final_map = {**auto_map, **user_map}
            print(f"[speaker] auto-mapped: {final_map}")
            apply_speaker_map(segments, final_map, default_voice=args.voice)
    else:
        speaker_map = parse_speaker_map(args.speaker_map)
        if speaker_map:
            print(f"[speaker] mapping: {speaker_map}")
        apply_speaker_map(segments, speaker_map, default_voice=args.voice)
        speakers_seen = {s.speaker for s in segments if s.speaker}
        if speakers_seen:
            print(f"[speaker] detected (from sub tags): {sorted(speakers_seen)}")

    # Save translation table for review
    table_path = work_dir / "translation.json"
    table_path.write_text(json.dumps(
        [{"idx": s.idx, "start": s.start, "end": s.end,
          "speaker": s.speaker,
          "original": s.text_original, "translated": s.text_translated,
          "voice": s.voice, "skip": s.skip}
         for s in segments],
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[translate] table saved -> {table_path}")
    if args.review_only:
        print("[review-only] stop. Edit translation.json, then re-run with --use-table")
        return

    if args.use_table and table_path.exists():
        data = json.loads(table_path.read_text(encoding="utf-8"))
        by_idx = {d["idx"]: d for d in data}
        for s in segments:
            d = by_idx.get(s.idx)
            if d:
                s.text_translated = d["translated"]
                s.voice = d.get("voice", s.voice)
                s.skip = d.get("skip", False)
                s.speaker = d.get("speaker", s.speaker)

    # 2c. Estimate per-segment TTS speed (effective_slot already populated in 2a)
    speed_stats = {"default": 0, "raised": 0, "capped": 0}
    for s in segments:
        if s.skip or not s.text_translated:
            continue
        s.speed = estimate_speed_for_slot(s.text_translated, s.effective_slot or s.slot_duration)
        if s.speed <= DEFAULT_SPEED + 0.001:
            speed_stats["default"] += 1
        elif s.speed >= SPEED_CAP - 0.001:
            speed_stats["capped"] += 1
        else:
            speed_stats["raised"] += 1
    print(f"[speed] default={speed_stats['default']} raised={speed_stats['raised']} "
          f"capped(@{SPEED_CAP}x)={speed_stats['capped']}")

    # 3. TTS
    print("[tts] rendering...")
    t0 = time.time()
    await tts_render(segments, args.voice, "vi", work_dir / "wavs")
    print(f"[tts] done in {time.time()-t0:.1f}s")

    # 4. Align
    for s in segments:
        align_segment(s)
    actions = {}
    for s in segments:
        actions[s.align_action] = actions.get(s.align_action, 0) + 1
    print(f"[align] {actions}")

    # 5. Build TTS track
    total = ffprobe_duration(video)
    tts_track = work_dir / "tts-track.wav"
    print(f"[mix] building track len={total:.1f}s")
    build_tts_track(segments, total, tts_track)

    # 6. Mix + mux (with optional Demucs source separation for 'separated' mode)
    out_path = Path(args.out)
    bgm_wav = None
    if args.audio_mode == "separated":
        bgm_wav = separate_audio_bgm(video, work_dir)
    mix_and_mux(video, tts_track, out_path, audio_mode=args.audio_mode, bgm_wav=bgm_wav)
    print(f"\n[done] -> {out_path}")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Video + SRT -> Vietnamese dubbed video")
    p.add_argument("video", help="Input video path")
    p.add_argument("srt", nargs="?", help="External SRT path (omit with --extract-sub)")
    p.add_argument("--extract-sub", action="store_true", help="Extract embedded sub from video")
    p.add_argument("--use-whisper", action="store_true",
                   help="Re-transcribe audio with faster-whisper (overrides external SRT — best for noisy auto-captions)")
    p.add_argument("--whisper-model", default="small",
                   choices=["tiny", "base", "small", "medium", "large-v3"],
                   help="Whisper model size (default 'small' ~244MB)")
    p.add_argument("--refresh-whisper", action="store_true",
                   help="Force re-run Whisper even if cached transcript exists")
    p.add_argument("--src-lang", default="en", choices=["en", "zh", "ja", "ko", "fr", "de", "es"], help="Source language")
    p.add_argument("--translator", default="argos",
                   choices=["argos", "google", "deepl", "ollama", "gemini", "groq"],
                   help="Translation backend. LLM backends (ollama/gemini/groq) use length-aware prompts to fit slot.")
    p.add_argument("--ollama-model", default="qwen2.5:7b", help="Ollama model name (default qwen2.5:7b)")
    p.add_argument("--ollama-host", default="http://localhost:11434", help="Ollama server URL")
    p.add_argument("--gemini-model", default="gemini-2.0-flash-lite", help="Gemini model (needs GEMINI_API_KEY)")
    p.add_argument("--groq-model", default="llama-3.3-70b-versatile", help="Groq model (needs GROQ_API_KEY)")
    p.add_argument("--voice", default="F1", help="Default Supertonic voice (F1-F5, M1-M5)")
    p.add_argument("--diarize", action="store_true",
                   help="Auto-detect speakers via pyannote.audio (needs HF_TOKEN env). "
                        "Maps each detected speaker to a different voice from pool.")
    p.add_argument("--speaker-map", default=None,
                   help="Speaker->voice map: 'JOHN=M1,MARY=F2' or path to JSON file. "
                        "Overrides auto mapping from --diarize for matching speakers.")
    p.add_argument("--glossary", default=None,
                   help="Glossary JSON path: {source_term: target_term}. Same key=value to protect.")
    p.add_argument("--merge", action="store_true",
                   help="Merge consecutive sub cues with small gap (default OFF — helps clean subs, hurts YouTube dense auto-caption)")
    p.add_argument("--merge-gap-ms", type=int, default=500,
                   help="When --merge is on, merge cues whose gap is below this (ms). Default 500.")
    p.add_argument("--audio-mode", default="mute",
                   choices=["mute", "duck", "separated"],
                   help="Original audio handling. 'separated' (best): Demucs removes original "
                        "vocals, keeps BGM/SFX, overlays VN TTS. Studio-grade.")
    p.add_argument("--out", default=None, help="Output MP4 path")
    p.add_argument("--review-only", action="store_true", help="Stop after translation; edit translation.json then rerun --use-table")
    p.add_argument("--use-table", action="store_true", help="Use existing translation.json instead of re-translating")
    args = p.parse_args()
    if not args.out:
        v = Path(args.video)
        args.out = str(v.with_name(f"{v.stem}-vi{v.suffix}"))
    if not args.extract_sub and not args.use_whisper and not args.srt:
        p.error("Provide srt path OR --extract-sub OR --use-whisper")
    return args


def main() -> None:
    """Console-script entry point. Wraps the async pipeline in asyncio.run."""
    asyncio.run(run(parse_args()))


if __name__ == "__main__":
    main()
