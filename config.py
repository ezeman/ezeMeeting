"""การตั้งค่าโปรแกรม — เก็บที่ %APPDATA%\\MeetingMinutesAI\\config.json"""
import json
import os

APP_NAME = "MeetingMinutesAI"
APP_VERSION = "1.7.0"


def app_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def models_dir() -> str:
    path = os.path.join(app_dir(), "models")
    os.makedirs(path, exist_ok=True)
    return path


def default_recordings_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Documents", "MeetingMinutes")


DEFAULTS = {
    # ---- ถอดเสียง (faster-whisper) ----
    "asr_model": "th-large-v3",          # id จาก transcriber.ASR_MODELS (th-large-v3 / large-v3-turbo)
    "asr_custom_local": "",              # path โฟลเดอร์ หรือ HF repo ของโมเดล CT2 (เมื่อเลือก "กำหนดเอง")
    "groq_key": "",
    "asr_openai_key": "",                # ว่าง = ใช้ openai_key เดียวกับส่วนสรุป
    "asr_custom_base": "http://localhost:8000/v1",
    "asr_custom_key": "",
    "asr_custom_model": "Systran/faster-whisper-large-v3",
    "whisper_device": "cpu",             # cpu / cuda
    "whisper_compute": "int8",           # int8 (CPU) / float16 (GPU)
    "language": "th",                    # th / en / auto
    "glossary": "",                      # คำศัพท์เฉพาะ ชื่อคน ชื่อหน่วยงาน ช่วยให้ถอดเสียงแม่นขึ้น
    "enhance_audio": True,               # ปรับเสียงห้องประชุม (ตัดเสียงทุ้ม + ยกเสียงคนที่นั่งไกล)

    # ---- สรุปด้วย AI ----
    "provider": "builtin",               # builtin / ollama / anthropic / openai
    "llm_model": "typhoon25-4b",         # id จาก local_llm.LLM_MODELS
    "llm_custom": "",                    # path ไฟล์ .gguf หรือ "repo:คำในชื่อไฟล์"
    "llm_backend": "auto",               # auto / cpu / vulkan / cuda
    "llm_ctx": 16384,
    "ollama_url": "http://localhost:11434",
    "ollama_model": "qwen2.5:7b",
    "ollama_ctx": 16384,
    "anthropic_key": "",
    "anthropic_model": "claude-sonnet-5-5",
    "openai_base": "https://api.openai.com/v1",
    "openai_key": "",
    "openai_model": "gpt-4o-mini",
    "chunk_chars": 12000,                # บทถอดเสียงยาวกว่านี้จะแบ่งสรุปเป็นช่วง ๆ ก่อน
    "template": "ราชการ (ระเบียบวาระ 1-5)",

    # ---- ทั่วไป ----
    "recordings_dir": default_recordings_dir(),
    "input_device": "",
    "appearance": "light",               # light / dark / system
    "recorder_name": "",
}


def config_path() -> str:
    return os.path.join(app_dir(), "config.json")


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(config_path(), "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    # ย้ายค่าจากเวอร์ชัน 1.0 (whisper_model) มาใช้ asr_model
    old = cfg.pop("whisper_model", None)
    if old:
        from transcriber import ASR_BY_ID
        if old in ASR_BY_ID:
            cfg["asr_model"] = old
        else:
            cfg["asr_model"], cfg["asr_custom_local"] = "custom-local", old
    from transcriber import ASR_BY_ID as _ASR, DEFAULT_ASR
    if cfg.get("asr_model") not in _ASR:  # โมเดลที่ถูกตัดออกใน v1.6 → ใช้ค่าเริ่มต้น
        cfg["asr_model"] = DEFAULT_ASR
    # v1.7: เครื่อง RAM 16 GB ขึ้นไปใช้ Typhoon 2.1 12B เป็นค่าเริ่มต้น (สรุปดีกว่า 4B ชัดเจน) — ย้ายครั้งเดียว
    if int(cfg.get("llm_default_v", 0)) < 2:
        if cfg.get("llm_model") == "typhoon25-4b":
            cfg["llm_model"] = default_llm()
        cfg["llm_default_v"] = 2
    return cfg


def default_llm() -> str:
    try:
        from selftest import ram_gb
        return "typhoon21-12b" if ram_gb() >= 15 else "typhoon25-4b"  # "16 GB" ใน Windows รายงาน ~15.3
    except Exception:  # noqa: BLE001
        return "typhoon25-4b"


def save_config(cfg: dict) -> None:
    with open(config_path(), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
