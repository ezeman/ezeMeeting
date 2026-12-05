"""สรุปบทถอดเสียงเป็นรายงานการประชุมด้วย LLM

รองรับ 4 แบบ:
  - builtin    : AI ในตัวโปรแกรม (llama.cpp + โมเดล .gguf) ไม่ต้องติดตั้งอะไรเพิ่ม ข้อมูลไม่ออกนอกเครื่อง
  - ollama     : รันโมเดลในเครื่อง (ข้อมูลไม่ออกนอกองค์กร — เหมาะกับงานที่ต้องคำนึงถึง PDPA)
  - anthropic  : Claude API
  - openai     : API ที่เข้ากันได้กับ OpenAI (OpenAI, Typhoon, Gemini, LM Studio, vLLM ฯลฯ)

บทถอดเสียงที่ยาวจะถูกแบ่งเป็นช่วง สกัดบันทึกย่อทีละช่วง (map) แล้วค่อยเรียบเรียงเป็นรายงานฉบับเดียว (reduce)
"""
import requests

SYSTEM_PROMPT = (
    "คุณคือเลขานุการการประชุมมืออาชีพ มีหน้าที่จัดทำรายงานการประชุมภาษาไทยที่ถูกต้อง กระชับ และเป็นทางการ\n"
    "กติกา:\n"
    "1. ใช้เฉพาะข้อมูลที่ปรากฏในบทถอดเสียงหรือบันทึกย่อเท่านั้น ห้ามแต่งเติมข้อมูล ชื่อคน ตัวเลข หรือมติที่ไม่มีจริง\n"
    "2. บทถอดเสียงมาจากระบบถอดเสียงอัตโนมัติ อาจมีคำผิดหรือคำพ้องเสียง ให้แก้ให้ถูกตามบริบท\n"
    "3. ข้อมูลใดไม่ปรากฏ ให้เขียนว่า \"-ไม่มี-\" หรือ \"ไม่ระบุ\"\n"
    "4. ใช้ภาษาเขียนแบบรายงานราชการ (เช่น 'ที่ประชุมรับทราบ', 'ที่ประชุมมีมติเห็นชอบ') ไม่ใช้ภาษาพูด\n"
    "5. ตอบเป็น Markdown: ใช้ ## สำหรับหัวข้อหลัก ### สำหรับหัวข้อย่อย - สำหรับรายการ และ **ตัวหนา** ได้\n"
    "6. ห้ามมีคำเกริ่นนำหรือคำลงท้าย ให้ตอบเฉพาะเนื้อหารายงาน"
)

TEMPLATES = {
    "ราชการ (ระเบียบวาระ 1-5)": (
        "จัดทำรายงานการประชุมรูปแบบราชการ โดยมีโครงสร้างดังนี้ (ใช้หัวข้อตามนี้ทุกข้อ แม้ไม่มีเนื้อหาให้ใส่ -ไม่มี-):\n"
        "## ระเบียบวาระที่ 1 เรื่องที่ประธานแจ้งให้ที่ประชุมทราบ\n"
        "## ระเบียบวาระที่ 2 เรื่องรับรองรายงานการประชุมครั้งที่ผ่านมา\n"
        "## ระเบียบวาระที่ 3 เรื่องสืบเนื่อง\n"
        "## ระเบียบวาระที่ 4 เรื่องเพื่อพิจารณา\n"
        "## ระเบียบวาระที่ 5 เรื่องอื่น ๆ (ถ้ามี)\n"
        "ในแต่ละวาระ ถ้ามีหลายเรื่องให้แยกเป็น ### 4.1, ### 4.2 ... "
        "แต่ละเรื่องเขียนสาระสำคัญเป็นย่อหน้าหรือรายการ แล้วปิดท้ายด้วยบรรทัด **มติที่ประชุม** ตามด้วยมติ\n"
        "ท้ายรายงานเพิ่ม:\n"
        "## สรุปงานที่ต้องดำเนินการ\n"
        "เป็นตาราง Markdown คอลัมน์: | ลำดับ | งาน | ผู้รับผิดชอบ | กำหนดเสร็จ |"
    ),
    "ทั่วไป (สรุป/มติ/งานที่ต้องทำ)": (
        "จัดทำรายงานการประชุมแบบกระชับ โครงสร้าง:\n"
        "## วัตถุประสงค์การประชุม\n"
        "## สรุปประเด็นที่หารือ  (แยกเป็น ### ตามหัวข้อ แต่ละหัวข้อสรุปเป็นรายการ)\n"
        "## ข้อตัดสินใจ / มติที่ประชุม\n"
        "## งานที่ต้องดำเนินการ  (ตาราง | ลำดับ | งาน | ผู้รับผิดชอบ | กำหนดเสร็จ |)\n"
        "## ประเด็นค้าง / ข้อสังเกต"
    ),
    "สั้น (Executive summary)": (
        "สรุปการประชุมสำหรับผู้บริหาร ไม่เกิน 1 หน้า โครงสร้าง:\n"
        "## สรุปภาพรวม  (3-5 บรรทัด)\n"
        "## ประเด็นสำคัญ  (ไม่เกิน 7 ข้อ)\n"
        "## มติ / สิ่งที่ตัดสินใจแล้ว\n"
        "## สิ่งที่ต้องติดตาม"
    ),
}

MAP_PROMPT = (
    "ต่อไปนี้คือบทถอดเสียงการประชุม ส่วนที่ {i} จาก {n}\n"
    "ให้สกัดบันทึกย่อแบบละเอียดเป็นรายการ ประกอบด้วย:\n"
    "- หัวข้อ/วาระที่หารือ\n- ข้อมูลข้อเท็จจริงสำคัญ (ตัวเลข วันที่ ชื่อบุคคล หน่วยงาน งบประมาณ)\n"
    "- ความเห็นของผู้เข้าประชุม (ระบุผู้พูดถ้าทราบ)\n- ข้อตัดสินใจ/มติ\n- งานที่มอบหมาย (ใคร ทำอะไร เมื่อไร)\n"
    "ห้ามสรุปจนข้อเท็จจริงตกหล่น ห้ามแต่งข้อมูลเพิ่ม\n\n--- บทถอดเสียง ---\n{text}"
)


# ---------------------------------------------------------------- LLM calls
def _call_llm(cfg: dict, system: str, user: str, max_tokens: int = 8000, on_status=None, cancel_event=None) -> str:
    p = cfg.get("provider", "builtin")
    if p == "builtin":
        from local_llm import get_engine
        return get_engine().chat(cfg, system, user, min(max_tokens, 4096), on_status, cancel_event)
    if p == "ollama":
        r = requests.post(
            cfg["ollama_url"].rstrip("/") + "/api/chat",
            json={
                "model": cfg["ollama_model"],
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "stream": False,
                "options": {"num_ctx": int(cfg.get("ollama_ctx", 16384)), "temperature": 0.2},
            },
            timeout=1800,
        )
        _raise(r)
        return r.json()["message"]["content"].strip()

    if p == "anthropic":
        if not cfg.get("anthropic_key"):
            raise RuntimeError("ยังไม่ได้ใส่ Anthropic API Key ในหน้าตั้งค่า")
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": cfg["anthropic_key"],
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": cfg["anthropic_model"],
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            timeout=600,
        )
        _raise(r)
        return "".join(b.get("text", "") for b in r.json()["content"]).strip()

    if p == "openai":
        r = requests.post(
            cfg["openai_base"].rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {cfg.get('openai_key', '')}"},
            json={
                "model": cfg["openai_model"],
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "temperature": 0.2,
            },
            timeout=600,
        )
        _raise(r)
        return r.json()["choices"][0]["message"]["content"].strip()

    raise ValueError(f"ไม่รู้จัก provider: {p}")


def _raise(r: requests.Response):
    if r.status_code >= 400:
        raise RuntimeError(f"AI API ตอบกลับ HTTP {r.status_code}: {r.text[:500]}")


def test_connection(cfg: dict, on_status=None) -> str:
    return _call_llm(cfg, "ตอบสั้น ๆ", "พิมพ์คำว่า 'เชื่อมต่อสำเร็จ' เท่านั้น", 50, on_status)


# ---------------------------------------------------------------- chunking
def split_chunks(text: str, max_chars: int):
    """แบ่งข้อความตามบรรทัด ไม่ตัดกลางประโยค"""
    chunks, cur, size = [], [], 0
    for line in text.splitlines():
        if size + len(line) > max_chars and cur:
            chunks.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def _meeting_header(info: dict) -> str:
    fields = [
        ("ชื่อการประชุม", info.get("title")), ("ครั้งที่", info.get("number")),
        ("วันที่", info.get("date")), ("สถานที่", info.get("place")),
        ("ประธาน", info.get("chair")), ("ผู้เข้าประชุม", ", ".join(info.get("attendees", []))),
    ]
    return "\n".join(f"{k}: {v}" for k, v in fields if v)


def summarize(transcript: str, info: dict, template: str, cfg: dict,
              on_status=None, cancel_event=None) -> str:
    if not transcript.strip():
        raise RuntimeError("ยังไม่มีบทถอดเสียง")
    status = on_status or (lambda *_: None)
    max_chars = int(cfg.get("chunk_chars", 12000))
    if cfg.get("provider") == "builtin":
        # โมเดลในเครื่องมี context จำกัด — ให้แต่ละช่วงใช้ไม่เกินราวครึ่งหนึ่งของ context (ภาษาไทย ~1 token/ตัวอักษร)
        max_chars = min(max_chars, int(int(cfg.get("llm_ctx", 16384)) * 0.45))
        from local_llm import get_engine
        get_engine().ensure(cfg, status, cancel_event)  # ดาวน์โหลด/โหลดโมเดลก่อน พร้อมแสดงความคืบหน้า
    chunks = split_chunks(transcript, max_chars)

    if len(chunks) == 1:
        material = "--- บทถอดเสียง ---\n" + transcript
    else:
        notes = []
        for i, ch in enumerate(chunks, 1):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("ยกเลิกแล้ว")
            status(f"กำลังสกัดประเด็นช่วงที่ {i}/{len(chunks)} …", (i - 1) / (len(chunks) + 1))
            notes.append(f"### บันทึกย่อช่วงที่ {i}\n" +
                         _call_llm(cfg, SYSTEM_PROMPT, MAP_PROMPT.format(i=i, n=len(chunks), text=ch), 3000,
                                   status, cancel_event))
        material = "--- บันทึกย่อจากบทถอดเสียง (เรียงตามลำดับเวลา) ---\n" + "\n\n".join(notes)

    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("ยกเลิกแล้ว")
    status("กำลังเรียบเรียงรายงานการประชุม …", len(chunks) / (len(chunks) + 1))
    instruction = TEMPLATES.get(template) or next(iter(TEMPLATES.values()))
    user = (
        f"ข้อมูลการประชุม:\n{_meeting_header(info) or '-ไม่ระบุ-'}\n\n"
        f"คำสั่ง:\n{instruction}\n\n"
        "หมายเหตุ: ไม่ต้องเขียนหัวรายงาน (ชื่อการประชุม วันที่ สถานที่ รายชื่อผู้เข้าประชุม) "
        "เพราะโปรแกรมจะใส่ให้เอง ให้เริ่มที่เนื้อหาทันที\n\n" + material
    )
    result = _call_llm(cfg, SYSTEM_PROMPT, user, 8000, status, cancel_event)
    status("สรุปเสร็จแล้ว", 1.0)
    return result
