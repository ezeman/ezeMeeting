"""ถอดเสียงเป็นข้อความ — เลือกได้หลายโมเดล

  💻 ในเครื่อง (faster-whisper / CTranslate2): Whisper ทุกขนาด, Whisper ภาษาไทย (Thonburian), โมเดลที่กำหนดเอง
  ☁  ผ่าน API: Groq, OpenAI หรือเซิร์ฟเวอร์ที่ใช้ API แบบ OpenAI (/audio/transcriptions)
"""
import io
import os
import re
from dataclasses import dataclass, field

import numpy as np
import requests


# ==================================================================== catalog
@dataclass
class AsrModel:
    id: str            # คีย์ที่เก็บใน config
    label: str         # ชื่อที่แสดงในโปรแกรม
    engine: str        # local / api
    model: str = ""    # ชื่อโมเดลของ faster-whisper หรือ Hugging Face repo หรือชื่อโมเดลของ API
    size: str = ""
    note: str = ""
    api: str = ""      # groq / openai / custom
    langs: list = field(default_factory=list)  # [] = หลายภาษา


ASR_MODELS = [
    # ---- Whisper มาตรฐาน (OpenAI) รันในเครื่อง ----
    AsrModel("tiny", "💻 Whisper tiny", "local", "tiny", "75 MB", "เร็วมาก ความแม่นต่ำ ใช้ทดสอบ"),
    AsrModel("base", "💻 Whisper base", "local", "base", "145 MB", "เร็ว ความแม่นต่ำ"),
    AsrModel("small", "💻 Whisper small", "local", "small", "480 MB", "เร็ว ภาษาไทยพอใช้"),
    AsrModel("medium", "💻 Whisper medium", "local", "medium", "1.5 GB", "สมดุล"),
    AsrModel("large-v2", "💻 Whisper large-v2", "local", "large-v2", "3 GB", "แม่นยำสูง"),
    AsrModel("large-v3", "💻 Whisper large-v3", "local", "large-v3", "3 GB", "แม่นยำสูงสุดของ Whisper ช้า"),
    AsrModel("large-v3-turbo", "💻 Whisper large-v3-turbo (แนะนำ)", "local", "large-v3-turbo", "1.6 GB",
             "เร็วกว่า large-v3 ราว 5–8 เท่า แม่นใกล้เคียง"),
    AsrModel("distil-large-v3", "💻 Distil-Whisper large-v3 (อังกฤษ)", "local", "distil-large-v3", "1.5 GB",
             "เร็วมาก แต่รองรับภาษาอังกฤษเท่านั้น", langs=["en"]),
    # ---- Whisper fine-tune ภาษาไทย (Thonburian Whisper, biodatlab) แปลงเป็น CT2 แล้ว ----
    AsrModel("th-small", "💻 Thonburian Whisper small (ไทย)", "local", "Thaweewat/whisper-th-small-ct2", "480 MB",
             "fine-tune ภาษาไทย เร็ว เหมาะกับเครื่องสเปกต่ำ", langs=["th"]),
    AsrModel("th-medium", "💻 Thonburian Whisper medium (ไทย)", "local", "Thaweewat/whisper-th-medium-ct2", "1.5 GB",
             "fine-tune ภาษาไทย สมดุลความเร็ว/ความแม่น", langs=["th"]),
    AsrModel("th-large", "💻 Thonburian Whisper large-v2 (ไทย)", "local", "Thaweewat/whisper-th-large-ct2", "3 GB",
             "fine-tune ภาษาไทย แม่นยำสูง", langs=["th"]),
    AsrModel("th-large-v3", "💻 Thonburian Whisper large-v3 (ไทย)", "local", "Avocaduu14/whisper-th-large-v3-ct2",
             "1.6 GB", "fine-tune ภาษาไทยรุ่นใหม่ (int8) แม่นยำสูงสุดสำหรับภาษาไทย", langs=["th"]),
    # ---- กำหนดเอง ----
    AsrModel("custom-local", "💻 กำหนดเอง (โฟลเดอร์ / Hugging Face repo)", "local", "", "",
             "โมเดลรูปแบบ CTranslate2 — ใส่ path โฟลเดอร์ หรือชื่อ repo เช่น user/model-ct2"),
    # ---- API ----
    AsrModel("groq-large-v3", "☁ Groq — whisper-large-v3", "api", "whisper-large-v3", "", "เร็วมาก แม่นยำสูง คิดเงินตามชั่วโมงเสียง", api="groq"),
    AsrModel("groq-turbo", "☁ Groq — whisper-large-v3-turbo", "api", "whisper-large-v3-turbo", "", "เร็วมาก ราคาถูกที่สุด", api="groq"),
    AsrModel("openai-whisper-1", "☁ OpenAI — whisper-1", "api", "whisper-1", "", "มีเวลาแต่ละประโยค", api="openai"),
    AsrModel("openai-4o", "☁ OpenAI — gpt-4o-transcribe", "api", "gpt-4o-transcribe", "", "แม่นยำสูง (ไม่มีเวลาแต่ละประโยค)", api="openai"),
    AsrModel("openai-4o-mini", "☁ OpenAI — gpt-4o-mini-transcribe", "api", "gpt-4o-mini-transcribe", "", "ราคาถูก (ไม่มีเวลาแต่ละประโยค)", api="openai"),
    AsrModel("custom-api", "☁ กำหนดเอง (API แบบ OpenAI)", "api", "", "",
             "เช่น Speaches / faster-whisper-server / LocalAI ที่ตั้งในองค์กร", api="custom"),
]
ASR_BY_ID = {m.id: m for m in ASR_MODELS}
ASR_BY_LABEL = {m.label: m for m in ASR_MODELS}
API_BASES = {"groq": "https://api.groq.com/openai/v1", "openai": "https://api.openai.com/v1"}


def resolve_model(cfg: dict) -> AsrModel:
    m = ASR_BY_ID.get(cfg.get("asr_model", ""), ASR_BY_ID["large-v3-turbo"])
    if m.id == "custom-local":
        m = AsrModel(m.id, m.label, "local", cfg.get("asr_custom_local", "").strip())
        if not m.model:
            raise RuntimeError("ยังไม่ได้ระบุโมเดลแบบกำหนดเอง (ตั้งค่า → โมเดลกำหนดเอง)")
    elif m.id == "custom-api":
        m = AsrModel(m.id, m.label, "api", cfg.get("asr_custom_model", "").strip(), api="custom")
    return m


def _hf_repo_for(name: str) -> str:
    """แปลงชื่อสั้น (เช่น large-v3) เป็นชื่อ repo บน Hugging Face ที่ faster-whisper ใช้"""
    if "/" in name or os.path.isdir(name):
        return name
    try:
        from faster_whisper.utils import _MODELS
        return _MODELS.get(name, name)
    except Exception:  # noqa: BLE001
        return name


def is_downloaded(m: AsrModel, models_dir: str) -> bool:
    if m.engine != "local" or not m.model:
        return False
    if os.path.isdir(m.model):
        return True
    repo = _hf_repo_for(m.model)
    snap = os.path.join(models_dir, "models--" + repo.replace("/", "--"), "snapshots")
    return os.path.isdir(snap) and any(os.scandir(snap))


# ==================================================================== helpers
@dataclass
class Segment:
    start: float
    end: float
    text: str


def fmt_ts(seconds: float, srt: bool = False) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    if srt:
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    return f"{h:02d}:{m:02d}:{s:02d}"


def segments_to_text(segments, timestamps: bool = True) -> str:
    if timestamps:
        return "\n".join(f"[{fmt_ts(s.start)}] {s.text}" for s in segments)
    return "\n".join(s.text for s in segments)


def enhance_audio(path: str, sr: int = 16000) -> np.ndarray:
    """ปรับเสียงสำหรับห้องประชุมที่วางโน้ตบุ๊กกลางโต๊ะ (ไมค์ไกลผู้พูด)
    - highpass 150 Hz: ตัดเสียงทุ้มจากโต๊ะสั่น พัดลมเครื่อง แอร์ (ไฟล์ห้องประชุมจริง: พลังงาน <300 Hz 51% → 39%,
      ย่านเสียงพูด 300-3400 Hz 46% → 57%; ที่ 100 Hz ลดได้แค่ 51% → 47%)
    - dynaudnorm: ยกระดับเสียงคนที่นั่งไกลให้ใกล้เคียงคนที่นั่งใกล้ (สูงสุด 20 เท่า)
    ใช้ตัวกรองของ FFmpeg ที่มากับ PyAV อยู่แล้ว ไม่ต้องติดตั้งเพิ่ม"""
    import av
    out = []
    with av.open(path) as c:
        st = c.streams.audio[0]
        g = av.filter.Graph()
        src = g.add_abuffer(template=st)
        chain = [g.add("highpass", "f=150:poles=2"),
                 g.add("dynaudnorm", "f=250:g=15:p=0.9:m=20"),
                 g.add("aformat", f"sample_fmts=flt:sample_rates={sr}:channel_layouts=mono"),
                 g.add("abuffersink")]
        prev = src
        for node in chain:
            prev.link_to(node)
            prev = node
        g.configure()
        sink = chain[-1]

        def drain():
            while True:
                try:
                    f = sink.pull()
                except (av.error.BlockingIOError, av.error.EOFError, BlockingIOError, EOFError):
                    return
                out.append(f.to_ndarray().reshape(-1))
        for frame in c.decode(st):
            src.push(frame)
            drain()
        src.push(None)
        drain()
    if not out:
        raise RuntimeError("ปรับเสียงไม่สำเร็จ: ไม่มีข้อมูลเสียง")
    return np.concatenate(out).astype(np.float32)


def load_audio(path: str, enhance: bool, sr: int = 16000) -> np.ndarray:
    from faster_whisper.audio import decode_audio
    if enhance:
        try:
            return enhance_audio(path, sr)
        except Exception:  # noqa: BLE001 — ตัวกรองใช้ไม่ได้กับไฟล์นี้ → ถอดแบบเดิม
            pass
    return decode_audio(path, sampling_rate=sr)


_REPEAT = re.compile(r"(.{1,24}?)(?:\s*\1){3,}")


def clean_text(text: str) -> str:
    """ตัดคำ/วลีที่โมเดลวนซ้ำ (อาการ hallucination ของ Whisper เช่น "สัตว์สัตว์สัตว์…" หลายสิบครั้ง)
    — เหลือไว้ 1 ครั้ง; ใช้กับซ้ำติดกันตั้งแต่ 4 ครั้งขึ้นไป จึงไม่กระทบคำซ้ำปกติอย่าง "ค่อย ๆ" หรือ "ดีดี" """
    def keep_one(m):
        unit = m.group(1)
        if re.fullmatch(r"[\d\s.,:/-]+", unit):  # ตัวเลข เช่น 10000, 1,000,000 ต้องคงไว้ตามเดิม
            return m.group(0)
        return unit
    return _REPEAT.sub(keep_one, text).strip()


_FOREIGN = re.compile(r"[\u0400-\u04FF\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF]")  # ซีริลลิก จีน ญี่ปุ่น เกาหลี


def quality_warning(segments, duration_s: float, language: str = "th"):
    """ตรวจคร่าว ๆ ว่าผลถอดเสียงน่าจะใช้ไม่ได้หรือไม่ (เสียงอู้อี้ ไกลไมค์ เสียงรบกวน) — คืนข้อความเตือน หรือ None"""
    text = "".join(s.text for s in segments)
    minutes = max(duration_s / 60.0, 0.1)
    per_min = len(text.replace(" ", "")) / minutes
    reasons = []
    if duration_s >= 120 and per_min < 120:  # การพูดปกติ ~400-800 ตัวอักษรไทย/นาที
        reasons.append(f"ได้ข้อความน้อยมาก ({per_min:.0f} ตัวอักษร/นาที)")
    if language == "th" and len(text) > 20 and len(_FOREIGN.findall(text)) / len(text) > 0.01:
        reasons.append("มีอักษรต่างประเทศปน (เช่น รัสเซีย/จีน) ซึ่งมักเกิดเมื่อโมเดลฟังไม่ออก")
    if not reasons:
        return None
    return ("ผลถอดเสียงอาจใช้ไม่ได้: " + " และ ".join(reasons) +
            "\nสาเหตุที่พบบ่อย: ไมค์อยู่ไกลผู้พูด เสียงอู้อี้ หรือเสียงรบกวนมาก — ลองใช้โมเดลใหญ่ขึ้น (Thonburian large-v3) "
            "หรือวางไมค์ใกล้ผู้พูดในการบันทึกครั้งต่อไป")


def segments_to_srt(segments) -> str:
    lines = []
    for i, s in enumerate(segments, 1):
        lines += [str(i), f"{fmt_ts(s.start, True)} --> {fmt_ts(s.end, True)}", s.text, ""]
    return "\n".join(lines)


# ==================================================================== main class
class Transcriber:
    def __init__(self, models_dir: str):
        self.models_dir = models_dir
        self._model = None
        self._key = None

    def unload(self):
        self._model = None
        self._key = None

    # ------------------------------------------------------------ public
    def transcribe(self, audio_path: str, cfg: dict, on_status=None, on_segment=None,
                   on_progress=None, cancel_event=None):
        m = resolve_model(cfg)
        language = cfg.get("language", "th")
        if m.langs and language not in m.langs:
            if on_status:
                on_status(f"โมเดลนี้รองรับเฉพาะภาษา {', '.join(m.langs)} — ใช้ภาษา {m.langs[0]}")
            language = m.langs[0]
        if m.engine == "local":
            self._load_local(m.model, cfg.get("whisper_device", "cpu"), cfg.get("whisper_compute", "int8"), on_status)
            enhance = bool(cfg.get("enhance_audio", True))
            if enhance and on_status:
                on_status("กำลังปรับเสียง (ตัดเสียงทุ้ม + ปรับระดับเสียงคนที่นั่งไกล)…")
            audio = load_audio(audio_path, enhance)
            return self._run_local(audio, language, cfg.get("glossary", ""), on_segment, on_progress, cancel_event,
                                   vad_threshold=0.35 if enhance else 0.5)
        return self._run_api(m, audio_path, language, cfg, on_status, on_segment, on_progress, cancel_event)

    # ------------------------------------------------------------ local (faster-whisper)
    def _load_local(self, model_name, device, compute_type, on_status=None):
        key = (model_name, device, compute_type)
        if self._model is not None and self._key == key:
            return
        from faster_whisper import WhisperModel  # import ช้า จึงโหลดเมื่อจำเป็น

        self._model = None
        if on_status:
            first = not is_downloaded(AsrModel("x", "x", "local", model_name), self.models_dir)
            on_status(f"กำลังดาวน์โหลดและโหลดโมเดล {model_name} (ครั้งแรกเท่านั้น อาจใช้เวลาหลายนาที)…" if first
                      else f"กำลังโหลดโมเดล {model_name}…")
        self._model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            download_root=self.models_dir,
            cpu_threads=max(1, (os.cpu_count() or 4) - 1),
        )
        self._key = key

    def _run_local(self, audio, language, glossary, on_segment, on_progress, cancel_event, vad_threshold=0.5):
        lang = None if language in ("", "auto") else language
        segments, info = self._model.transcribe(
            audio,
            language=lang,
            beam_size=5,
            vad_filter=True,  # ตัดช่วงเงียบ ลดการถอดผิด/วนซ้ำ
            # threshold ต่ำลงเมื่อปรับเสียง: เสียงคนที่นั่งไกลไม่ถูกตัดทิ้งว่าเป็นความเงียบ
            vad_parameters={"min_silence_duration_ms": 500, "threshold": vad_threshold},
            initial_prompt=glossary.strip() or None,
            condition_on_previous_text=False,  # ลดอาการข้อความวนซ้ำในไฟล์ยาว
            # เสียงคุณภาพต่ำ (อู้อี้/ไกลไมค์) ทำให้โมเดลวนถอดซ้ำ 6 อุณหภูมิ × beam 5 ต่อช่วง 30 วิ
            # → ช้ากว่าเวลาจริงหลายเท่า (พบกับไฟล์ทดสอบ 30 นาทีบน Ryzen 7 8840U) — จำกัดการลองซ้ำไว้ 3 ระดับ
            temperature=[0.0, 0.2, 0.4],
        )
        duration = info.duration or 1.0
        out = []
        for s in segments:
            if cancel_event is not None and cancel_event.is_set():
                break
            text = clean_text(s.text)
            if not text:
                continue
            seg = Segment(s.start, s.end, text)
            out.append(seg)
            if on_segment:
                on_segment(seg)
            if on_progress:
                on_progress(min(s.end / duration, 1.0))
        return out

    # ------------------------------------------------------------ API (OpenAI-compatible)
    CHUNK_SEC = 600  # API ส่วนใหญ่จำกัดไฟล์ 25 MB → แบ่งเป็นช่วงละ ~10 นาที (FLAC 16 kHz ≈ 10 MB)
    SR = 16000

    @staticmethod
    def _api_conn(m: AsrModel, cfg: dict):
        if m.api == "groq":
            base, key = API_BASES["groq"], cfg.get("groq_key", "")
        elif m.api == "openai":
            base, key = API_BASES["openai"], cfg.get("asr_openai_key") or cfg.get("openai_key", "")
        else:
            base, key = cfg.get("asr_custom_base", ""), cfg.get("asr_custom_key", "")
        if not base:
            raise RuntimeError("ยังไม่ได้ระบุ Base URL ของ API ถอดเสียง")
        if m.api in ("groq", "openai") and not key:
            raise RuntimeError(f"ยังไม่ได้ใส่ API Key ของ {m.api.capitalize()} (ตั้งค่า → โมเดลถอดเสียง)")
        if not m.model:
            raise RuntimeError("ยังไม่ได้ระบุชื่อโมเดลของ API ถอดเสียง")
        return base.rstrip("/"), key

    @classmethod
    def _split_points(cls, audio: np.ndarray):
        """แบ่งไฟล์ทุก ~10 นาที โดยเลือกจุดตัดที่เงียบที่สุดใน 20 วินาทีสุดท้าย เพื่อไม่ตัดกลางคำ"""
        sr, n = cls.SR, len(audio)
        points, start = [0], 0
        while n - start > cls.CHUNK_SEC * sr:
            target = start + cls.CHUNK_SEC * sr
            win = audio[target - 20 * sr: target]
            frame = sr // 2
            energies = [np.mean(np.square(win[i:i + frame])) for i in range(0, len(win) - frame, frame // 2)]
            cut = target - 20 * sr + int(np.argmin(energies)) * (frame // 2) + frame // 2
            points.append(cut)
            start = cut
        points.append(n)
        return list(zip(points[:-1], points[1:]))

    def _run_api(self, m, audio_path, language, cfg, on_status, on_segment, on_progress, cancel_event):
        import soundfile as sf

        base, key = self._api_conn(m, cfg)
        if on_status:
            on_status("กำลังเตรียมไฟล์เสียง…")
        audio = load_audio(audio_path, bool(cfg.get("enhance_audio", True)), self.SR)
        ranges = self._split_points(audio)
        verbose = "whisper" in m.model.lower()  # gpt-4o-*-transcribe ไม่รองรับ verbose_json
        glossary = cfg.get("glossary", "").strip()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        out = []
        for i, (a, b) in enumerate(ranges, 1):
            if cancel_event is not None and cancel_event.is_set():
                break
            if on_status:
                on_status(f"กำลังส่งช่วงที่ {i}/{len(ranges)} ไปถอดเสียงที่ {m.label.lstrip('☁ ')} …")
            buf = io.BytesIO()
            sf.write(buf, audio[a:b], self.SR, format="FLAC", subtype="PCM_16")
            data = {"model": m.model, "response_format": "verbose_json" if verbose else "json", "temperature": "0"}
            if language not in ("", "auto"):
                data["language"] = language
            if glossary:
                data["prompt"] = glossary[:800]
            r = requests.post(f"{base}/audio/transcriptions", headers=headers, data=data,
                              files={"file": (f"chunk{i}.flac", buf.getvalue(), "audio/flac")}, timeout=900)
            if r.status_code >= 400:
                raise RuntimeError(f"API ถอดเสียงตอบกลับ HTTP {r.status_code}: {r.text[:400]}")
            js = r.json()
            offset = a / self.SR
            segs = js.get("segments") or []
            if segs:
                new = [Segment(offset + s["start"], offset + s["end"], clean_text(s["text"])) for s in segs
                       if clean_text(s.get("text", ""))]
            else:
                text = clean_text(js.get("text") or "")
                new = [Segment(offset, b / self.SR, text)] if text else []
            for seg in new:
                out.append(seg)
                if on_segment:
                    on_segment(seg)
            if on_progress:
                on_progress(i / len(ranges))
        return out
