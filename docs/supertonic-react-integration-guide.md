# Supertonic TTS — Hướng dẫn tích hợp React SPA

> Tài liệu cho đội dev tích hợp **Supertonic TTS engine** (local, on-device) vào SPA React hiện có.
> Phiên bản 1.0 — May 2026

---

## 1. Tổng quan

Supertonic là TTS engine on-device chạy bằng ONNX Runtime, hỗ trợ 31 ngôn ngữ (gồm tiếng Việt). Kiến trúc tích hợp dùng:

```
[ React SPA hiện có ]  --WebSocket-->  [ Python WS Server ]
                                              ↓
                                         ONNX Runtime
                                       (CPU / DirectML / CUDA)
```

- React **không cần load model**, chỉ gửi text qua WebSocket.
- Server chạy **local** (mặc định `ws://127.0.0.1:8765`).
- 1 lần kết nối WS → nhiều request (re-use connection).
- Mỗi response = **2 frame**: JSON metadata + binary WAV.

### Đặc tính kỹ thuật

| Mục | Giá trị |
|---|---|
| Voices | F1–F5 (nữ), M1–M5 (nam) |
| Languages | `en`, `vi`, `ko`, `ja`, `fr`, `de`, `es`, `pt`, `it`, … (31) |
| Speed | 0.25 – 4.0 (khuyến nghị 0.9–1.5) |
| Audio output | WAV 16-bit PCM mono **44.1 kHz** |
| Inline markers | `<laugh>`, `<breath>`, `<sigh>` |
| Batch | Server tự gom request trong cửa sổ 100 ms (không cần client làm gì) |
| Auto-reconnect | Cần client tự implement (mẫu code có sẵn bên dưới) |

---

## 2. Prerequisites — Setup server (1 lần)

Bước này dev backend hoặc devops làm, chỉ cần làm 1 lần trên mỗi máy chạy server.

### 2.1 Yêu cầu hệ thống

- **OS**: Windows 10+, Ubuntu 20+, macOS 12+
- **Python** 3.10+
- **uv** (https://docs.astral.sh/uv/) — bắt buộc trên Windows
- **git-lfs** (để tải ONNX models ~770 MB)
- **GPU** (tuỳ chọn):
  - NVIDIA + CUDA → nhanh nhất
  - GPU Windows DX12 → DirectML
  - Không có → CPU (~0.5× realtime)
- **RAM**: ≥ 8 GB, **Disk**: ≥ 5 GB

### 2.2 Cài đặt

```bash
# 1. Clone repo (có sẵn cấu trúc tool/, py/, web/, …)
git clone https://github.com/thiennd212/supertonic-tool.git supertonic
cd supertonic

# 2. Tải ONNX assets (~770 MB)
git lfs install
git clone https://huggingface.co/Supertone/supertonic-3 assets

# 3. Cài Python deps
cd py
uv sync
cd ..
```

### 2.3 Khởi động server

**Windows**:
```bat
cd tool
start_tts_server.bat
```

**Linux/macOS**:
```bash
cd tool
sh start_tts_server.sh
```

Server in ra:
```
WebSocket TTS ready: ws://127.0.0.1:8765
```

### 2.4 CLI flags

| Flag | Mô tả |
|---|---|
| `--port N` | Đổi port (mặc định 8765, env `WS_PORT`) |
| `--provider auto\|cpu\|cuda\|directml\|coreml` | Mặc định `auto` |
| `--cpu` | Shortcut cho `--provider cpu` |

### 2.5 ⚠️ Lưu ý quan trọng — UTF-8

Trên Windows, server **phải** chạy với `PYTHONIOENCODING=utf-8`, nếu không sẽ crash khi log text tiếng Việt → message bị nuốt → client treo vô hạn.

File `start_tts_server.bat` đã có sẵn config này. Nếu chạy `python ws_tts_server.py` trực tiếp, set env trước:

```bat
set PYTHONIOENCODING=utf-8
chcp 65001
```

```bash
# Linux/macOS
export PYTHONIOENCODING=utf-8
```

---

## 3. Protocol WebSocket

### 3.1 Kết nối

**URL**: `ws://127.0.0.1:8765` (mặc định)
**Sub-protocol**: không
**Auth**: không (chạy local, không expose ra ngoài)

### 3.2 Handshake (server → client, ngay khi kết nối)

```json
{
  "status": "connected",
  "voices": ["F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5"],
  "languages": ["en", "vi", "ko", "ja", "fr", "de", "es", "pt", "it", "..."]
}
```

### 3.3 Request (client → server)

```json
{
  "text": "Xin chào, tôi là Supertonic",
  "lang": "vi",
  "voice": "F1",
  "speed": 1.05
}
```

| Field | Type | Required | Default | Notes |
|---|---|---|---|---|
| `text` | string | ✅ | — | Có thể chứa `<laugh>`, `<breath>`, `<sigh>` inline |
| `lang` | string | ❌ | `"en"` | Mã ngôn ngữ ISO ngắn |
| `voice` | string | ❌ | `"M1"` | Case-insensitive, fallback `M1` nếu sai |
| `speed` | number | ❌ | `1.05` | Clamp 0.25–4.0 |

### 3.4 Response (server → client, mỗi request)

**Frame 1** — JSON metadata:
```json
{
  "type": "audio_meta",
  "text": "Xin chào, tôi là Supertonic",
  "duration": 2.15,
  "latency_ms": 850,
  "size": 189632
}
```

**Frame 2** — Binary WAV (Blob/ArrayBuffer):
- Toàn bộ file WAV bao gồm header
- Format: 16-bit PCM mono 44.1 kHz
- Kích thước = `size` trong meta

### 3.5 Ghép cặp frame (quan trọng)

Khi nhiều request đồng thời, server vẫn gửi **đúng thứ tự cặp**: meta₁ → wav₁ → meta₂ → wav₂ … Field `text` trong meta echo lại text gốc → có thể dùng để xác thực ghép cặp.

### 3.6 Error handling

Server **không** gửi error JSON tường minh — thay vào đó:
- Inference fail tạm thời → server tự retry 3 lần.
- Fail vĩnh viễn → server không reply (client phải timeout).
- Client disconnect giữa chừng → server huỷ kết quả, không ảnh hưởng client khác.

**Khuyến nghị client**: set timeout per request (gợi ý 30 giây cho text dài).

---

## 4. Tích hợp React (TypeScript)

### 4.1 Cấu trúc khuyến nghị

```
src/
├── features/
│   └── tts/
│       ├── supertonic-client.ts      # WebSocket wrapper thuần
│       ├── use-supertonic.ts         # React hook
│       ├── tts-context.tsx           # (optional) Context cung cấp toàn app
│       └── types.ts
```

### 4.2 Types

File `src/features/tts/types.ts`:

```ts
export type TtsStatus = 'idle' | 'connecting' | 'connected' | 'disconnected';

export interface TtsHandshake {
  status: 'connected';
  voices: string[];      // ['F1'..'M5']
  languages: string[];   // ['en','vi',...]
}

export interface TtsAudioMeta {
  type: 'audio_meta';
  text: string;
  duration: number;      // seconds
  latency_ms: number;
  size: number;          // wav byte size
}

export interface TtsRenderRequest {
  text: string;
  lang?: string;
  voice?: string;
  speed?: number;
}

export interface TtsRenderResult {
  meta: TtsAudioMeta;
  wav: Blob;             // type 'audio/wav', sẵn sàng gán <audio src={URL.createObjectURL(wav)}>
}
```

### 4.3 Client thuần (framework-agnostic)

File `src/features/tts/supertonic-client.ts`:

```ts
import type {
  TtsHandshake,
  TtsRenderRequest,
  TtsRenderResult,
  TtsAudioMeta,
} from './types';

type PendingRequest = {
  resolve: (r: TtsRenderResult) => void;
  reject: (e: Error) => void;
  meta?: TtsAudioMeta;
  timeoutId: ReturnType<typeof setTimeout>;
};

export interface SupertonicClientOptions {
  url?: string;
  /** Auto reconnect on close (default true). */
  autoReconnect?: boolean;
  /** Reconnect backoff in ms (default 2000). */
  reconnectDelayMs?: number;
  /** Per-request timeout in ms (default 30000). */
  requestTimeoutMs?: number;
  onStatus?: (s: 'connecting' | 'connected' | 'disconnected') => void;
  onHandshake?: (h: TtsHandshake) => void;
}

export class SupertonicClient {
  private ws: WebSocket | null = null;
  private url: string;
  private opts: Required<Omit<SupertonicClientOptions, 'url' | 'onStatus' | 'onHandshake'>>;
  private onStatus?: SupertonicClientOptions['onStatus'];
  private onHandshake?: SupertonicClientOptions['onHandshake'];
  private queue: PendingRequest[] = [];
  private destroyed = false;

  constructor(options: SupertonicClientOptions = {}) {
    this.url = options.url ?? 'ws://127.0.0.1:8765';
    this.opts = {
      autoReconnect: options.autoReconnect ?? true,
      reconnectDelayMs: options.reconnectDelayMs ?? 2000,
      requestTimeoutMs: options.requestTimeoutMs ?? 30_000,
    };
    this.onStatus = options.onStatus;
    this.onHandshake = options.onHandshake;
    this.connect();
  }

  private connect() {
    if (this.destroyed) return;
    this.onStatus?.('connecting');
    const ws = new WebSocket(this.url);
    ws.binaryType = 'blob';
    this.ws = ws;

    ws.onopen = () => this.onStatus?.('connected');
    ws.onclose = () => {
      this.onStatus?.('disconnected');
      // Reject pending requests
      while (this.queue.length) {
        const p = this.queue.shift()!;
        clearTimeout(p.timeoutId);
        p.reject(new Error('WebSocket closed'));
      }
      if (this.opts.autoReconnect && !this.destroyed) {
        setTimeout(() => this.connect(), this.opts.reconnectDelayMs);
      }
    };
    ws.onerror = () => {/* close handler tiếp theo sẽ chạy */};

    ws.onmessage = (ev: MessageEvent) => {
      if (typeof ev.data === 'string') {
        const msg = JSON.parse(ev.data);
        if (msg.status === 'connected') {
          this.onHandshake?.(msg as TtsHandshake);
        } else if (msg.type === 'audio_meta') {
          const head = this.queue[0];
          if (head) head.meta = msg as TtsAudioMeta;
        }
      } else {
        // Binary WAV → pair với meta hàng đầu
        const head = this.queue.shift();
        if (head && head.meta) {
          clearTimeout(head.timeoutId);
          head.resolve({ meta: head.meta, wav: ev.data as Blob });
        }
      }
    };
  }

  render(req: TtsRenderRequest): Promise<TtsRenderResult> {
    return new Promise((resolve, reject) => {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
        reject(new Error('Not connected'));
        return;
      }
      const timeoutId = setTimeout(() => {
        const i = this.queue.findIndex(p => p.timeoutId === timeoutId);
        if (i !== -1) this.queue.splice(i, 1);
        reject(new Error(`TTS render timeout (${this.opts.requestTimeoutMs} ms)`));
      }, this.opts.requestTimeoutMs);

      this.queue.push({ resolve, reject, timeoutId });
      this.ws.send(JSON.stringify(req));
    });
  }

  close() {
    this.destroyed = true;
    this.ws?.close();
  }
}
```

### 4.4 React hook

File `src/features/tts/use-supertonic.ts`:

```ts
import { useEffect, useMemo, useState } from 'react';
import { SupertonicClient, type SupertonicClientOptions } from './supertonic-client';
import type { TtsRenderRequest, TtsRenderResult, TtsStatus } from './types';

export function useSupertonic(options: SupertonicClientOptions = {}) {
  const [status, setStatus] = useState<TtsStatus>('idle');
  const [voices, setVoices] = useState<string[]>([]);
  const [languages, setLanguages] = useState<string[]>([]);

  const client = useMemo(
    () => new SupertonicClient({
      ...options,
      onStatus: setStatus,
      onHandshake: (h) => { setVoices(h.voices); setLanguages(h.languages); },
    }),
    // Tạo 1 lần — dependencies chỉ là url để cho phép đổi server
    [options.url] // eslint-disable-line react-hooks/exhaustive-deps
  );

  useEffect(() => () => client.close(), [client]);

  return {
    status,
    voices,
    languages,
    render: (req: TtsRenderRequest): Promise<TtsRenderResult> => client.render(req),
  };
}
```

### 4.5 Sử dụng trong component

```tsx
import { useState } from 'react';
import { useSupertonic } from '@/features/tts/use-supertonic';

export function TtsPanel() {
  const { status, voices, languages, render } = useSupertonic();
  const [text, setText] = useState('Xin chào, tôi là Supertonic.');
  const [voice, setVoice] = useState('F1');
  const [lang, setLang] = useState('vi');
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const onGenerate = async () => {
    setBusy(true);
    setError(null);
    try {
      const { wav, meta } = await render({ text, lang, voice, speed: 1.05 });
      // Cleanup URL cũ tránh leak
      if (audioUrl) URL.revokeObjectURL(audioUrl);
      setAudioUrl(URL.createObjectURL(wav));
      console.log('TTS meta', meta);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <div>Status: {status}</div>
      <select value={voice} onChange={e => setVoice(e.target.value)}>
        {voices.map(v => <option key={v} value={v}>{v}</option>)}
      </select>
      <select value={lang} onChange={e => setLang(e.target.value)}>
        {languages.map(l => <option key={l} value={l}>{l}</option>)}
      </select>
      <textarea value={text} onChange={e => setText(e.target.value)} />
      <button onClick={onGenerate} disabled={status !== 'connected' || busy || !text.trim()}>
        {busy ? 'Đang render…' : 'Generate'}
      </button>
      {error && <div style={{ color: 'red' }}>Lỗi: {error}</div>}
      {audioUrl && <audio controls src={audioUrl} />}
    </div>
  );
}
```

### 4.6 Memory management

- `URL.createObjectURL(blob)` tạo URL **tham chiếu sống** đến Blob — phải `URL.revokeObjectURL` khi không dùng nữa để GC, nhất là khi render hàng loạt.
- Khi component unmount, revoke tất cả URL đã tạo.

---

## 5. Use case nâng cao

### 5.1 Render hàng loạt song song (batch)

```ts
const lines = [
  { text: 'Câu 1', voice: 'F1', lang: 'vi' },
  { text: 'Câu 2', voice: 'M1', lang: 'vi' },
  { text: 'Câu 3', voice: 'F2', lang: 'vi' },
];

// Gửi đồng thời — server tự batch trong 100ms → tận dụng GPU
const results = await Promise.all(lines.map(l => render(l)));
```

Lý do gửi song song: server có batch worker, **6 dòng song song nhanh ~= 1 dòng** trên GPU.

### 5.2 Render tuần tự để play liên tục

```ts
for (const line of lines) {
  const { wav } = await render(line);
  const audio = new Audio(URL.createObjectURL(wav));
  await new Promise<void>(res => { audio.onended = () => res(); audio.play(); });
}
```

### 5.3 Export ZIP nhiều file WAV

```bash
npm install jszip
```

```ts
import JSZip from 'jszip';

const zip = new JSZip();
const results = await Promise.all(lines.map(l => render(l)));
results.forEach((r, i) => {
  const filename = `${String(i + 1).padStart(2, '0')}_${r.meta.text.slice(0, 20)}.wav`;
  zip.file(filename, r.wav);
});
const zipBlob = await zip.generateAsync({ type: 'blob' });
// Trigger download
const a = document.createElement('a');
a.href = URL.createObjectURL(zipBlob);
a.download = `tts_batch_${new Date().toISOString().slice(0, 10)}.zip`;
a.click();
```

### 5.4 Merge nhiều WAV thành 1 file (nối + silence gap)

Dùng Web Audio API, không cần server hỗ trợ:

```ts
async function mergeWavs(blobs: Blob[], gapMs = 300): Promise<Blob> {
  const ctx = new AudioContext();
  const buffers = await Promise.all(
    blobs.map(b => b.arrayBuffer().then(ab => ctx.decodeAudioData(ab)))
  );
  const sr = buffers[0].sampleRate;
  const gapFrames = Math.round(sr * gapMs / 1000);
  const totalFrames = buffers.reduce((n, b) => n + b.length, 0) + gapFrames * (buffers.length - 1);

  const out = ctx.createBuffer(1, totalFrames, sr);
  const outData = out.getChannelData(0);
  let offset = 0;
  buffers.forEach((b, i) => {
    outData.set(b.getChannelData(0), offset);
    offset += b.length + (i < buffers.length - 1 ? gapFrames : 0);
  });

  return audioBufferToWavBlob(out); // Hàm encode WAV — search "audiobuffer-to-wav" npm
}
```

### 5.5 Export SRT/VTT phụ đề (cumulative timestamps)

```ts
function buildSrt(items: Array<{ text: string; duration: number }>, gapMs = 300): string {
  let t = 0;
  return items.map((item, i) => {
    const start = t;
    const end = t + item.duration;
    t = end + gapMs / 1000;
    return `${i + 1}\n${fmt(start)} --> ${fmt(end)}\n${item.text}\n`;
  }).join('\n');
}
function fmt(sec: number) {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  const ms = Math.round((sec - Math.floor(sec)) * 1000);
  return `${pad(h)}:${pad(m)}:${pad(s)},${String(ms).padStart(3, '0')}`;
}
const pad = (n: number) => String(n).padStart(2, '0');
```

---

## 6. Cấu hình môi trường

### 6.1 Biến môi trường Vite

```env
# .env.local
VITE_TTS_WS_URL=ws://127.0.0.1:8765
```

```ts
const url = import.meta.env.VITE_TTS_WS_URL ?? 'ws://127.0.0.1:8765';
const { ... } = useSupertonic({ url });
```

### 6.2 Mixed-content (HTTPS frontend → WS local)

Nếu SPA chạy HTTPS production (`https://app.example.com`) mà muốn gọi `ws://localhost:8765`, **browser block** vì mixed-content. Giải pháp:

1. **Chạy SPA cùng server local (HTTP)** — phù hợp tool desktop.
2. **Reverse proxy WS qua nginx + WSS** + tự ký cert local — phức tạp.
3. **Tauri / Electron** đóng gói app → loại bỏ vấn đề.

→ Khuyến nghị **Option 1** cho desktop tool, **Option 3** nếu cần distribute.

### 6.3 CORS

WebSocket **không có CORS preflight**, không cần config gì. Origin được kiểm tra ở handshake nhưng server hiện tại chấp nhận mọi origin.

---

## 7. Test & QA

### 7.1 Smoke test (Node script độc lập)

```ts
// scripts/smoke-test.ts
import WebSocket from 'ws';

const ws = new WebSocket('ws://127.0.0.1:8765');
ws.on('open', () => {
  ws.send(JSON.stringify({ text: 'Xin chào', lang: 'vi', voice: 'F1' }));
});
let meta: any;
ws.on('message', (data, isBinary) => {
  if (!isBinary) {
    const msg = JSON.parse(data.toString());
    if (msg.type === 'audio_meta') meta = msg;
  } else {
    console.log('OK', meta, 'wav bytes:', (data as Buffer).length);
    process.exit(0);
  }
});
ws.on('error', e => { console.error(e); process.exit(1); });
setTimeout(() => { console.error('timeout'); process.exit(1); }, 30_000);
```

### 7.2 Unit test hook (Vitest + msw không phù hợp với WS — dùng mock thủ công)

```ts
// __mocks__/supertonic-client.ts
export class SupertonicClient {
  constructor(opts: any) { setTimeout(() => opts.onStatus?.('connected'), 0); }
  render = async (req: any) => ({
    meta: { type: 'audio_meta', text: req.text, duration: 1, latency_ms: 10, size: 100 },
    wav: new Blob([new Uint8Array(100)], { type: 'audio/wav' }),
  });
  close() {}
}
```

### 7.3 Failure scenarios cần test

| Scenario | Expected behavior |
|---|---|
| Server chưa start | Status = `disconnected`, auto-reconnect mỗi 2s |
| Server crash giữa chừng render | Pending request reject, reconnect, dùng lại OK |
| Text rất dài (>1000 chars) | Render trong timeout (default 30s) hoặc reject |
| Voice không hợp lệ | Server fallback `M1`, vẫn trả audio |
| Lang không hỗ trợ | Server vẫn render (chất lượng kém), không lỗi |
| Concurrent 10 requests | Tất cả resolve đúng thứ tự, pair đúng meta+wav |
| Component unmount giữa render | `close()` được gọi, không leak listener |

---

## 8. Performance & best practice

### 8.1 Latency mong đợi

| Provider | RTF (realtime factor) | Câu 30 chars |
|---|---|---|
| CUDA (RTX 3060+) | ~0.05× | ~150 ms |
| DirectML (GPU mid-tier) | ~0.15× | ~400 ms |
| CPU desktop (i7/Ryzen 7) | ~0.3× | ~1 s |
| CPU laptop ULV | ~0.5× | ~1.5–2 s |

RTF = thời gian render / độ dài audio. <1 = nhanh hơn realtime.

### 8.2 Tips

1. **Warm-up khi mount**: gửi 1 request `text="."` ngay khi connect để server load model trước khi user nhập.
2. **Chunk text dài**: chia theo dấu câu, render song song → server batch.
3. **Cache audio**: hash (text+voice+lang+speed) → tránh render lại câu identical.
4. **Pre-revoke**: revoke URL audio cũ trước khi tạo mới.
5. **Visual feedback**: hiển thị spinner ngay khi gửi request, vì server không stream tiến độ.

### 8.3 Anti-pattern

- ❌ Tạo `new WebSocket` mỗi request → quá tải, server log spam disconnect.
- ❌ `JSON.parse(blob)` — binary frame không phải JSON, phải check `typeof ev.data === 'string'`.
- ❌ Không revoke URL → memory leak audio Blob.
- ❌ `await render(...)` trong vòng `for` khi muốn batch — dùng `Promise.all`.

---

## 9. Roadmap đề xuất (feature creator)

Nếu đội dev cần roadmap tiếp theo (sau tích hợp cơ bản), thứ tự đề xuất:

1. **Multi-line dialogue queue** — store mỗi dòng có voice/lang riêng (xem `tool/tts_web.html` upstream).
2. **Import script** — xlsx (SheetJS) / csv / markdown table / txt với inline `F1: text`.
3. **Save/load project** — JSON localStorage + file download/upload.
4. **Re-render single line** — sửa 1 câu không phải render lại toàn bộ.
5. **Export merge WAV + SRT** — 1 file kéo vào video editor + sub đồng bộ.
6. **Pronunciation dictionary** — user override phát âm tên brand/người.
7. **Text normalization tiếng Việt** — số, ngày tháng, URL.

---

## 10. Troubleshooting

| Triệu chứng | Nguyên nhân | Cách fix |
|---|---|---|
| Status mãi `connecting` | Server chưa start | Start `start_tts_server.bat` |
| Gửi VN xong treo không hồi đáp | Server không có `PYTHONIOENCODING=utf-8` | Restart server với env var (mục 2.5) |
| `Mixed Content` warning trong console | SPA HTTPS gọi `ws://` | Xem mục 6.2 |
| Audio chát chát/giật | Sample rate mismatch | Kiểm tra audio context dùng đúng 44100 Hz |
| Render rất chậm (>10s/câu ngắn) | Provider = CPU fallback | Cài CUDA/DirectML drivers, hoặc chấp nhận chậm |
| Promise không bao giờ resolve | Mất pair frame do disconnect giữa chừng | Đã có timeout 30s + auto-reconnect xử lý |

---

## 11. Liên hệ & tham khảo

- Upstream: https://github.com/supertone-inc/supertonic
- Models: https://huggingface.co/Supertone/supertonic-3
- WebSocket API spec (chi tiết hơn): `tool/WEBSOCKET_API.md` trong repo
- Sample dialogue: `tool/samples/`

---

## Phụ lục A — Quick checklist cho dev

- [ ] Server local đã start, log `WebSocket TTS ready`
- [ ] Curl test bằng `wscat`: `wscat -c ws://127.0.0.1:8765`
- [ ] Copy `supertonic-client.ts` + `use-supertonic.ts` + `types.ts` vào `src/features/tts/`
- [ ] Thêm `.env.local`: `VITE_TTS_WS_URL=ws://127.0.0.1:8765`
- [ ] Component đầu tiên: render 1 câu, play audio
- [ ] Test VN text "Xin chào, tôi tên là …"
- [ ] Memory: revoke URL khi unmount/regen
- [ ] Timeout per request 30s
- [ ] Auto-reconnect khi server restart

## Phụ lục B — Câu hỏi mở cho đội dev

1. SPA hiện tại dùng state manager nào (Redux/Zustand/Jotai/Context)? Hook trên framework-agnostic, nhưng wrap thành slice/store tuỳ team.
2. Có cần i18n cho UI control (voice/lang label) không?
3. Audio output cần MP3 thay vì WAV? → encode client-side bằng `lamejs`.
4. Có multi-user concurrent dùng cùng 1 server không? Server hiện tại không có queue ưu tiên — có thể trễ khi đông client.
