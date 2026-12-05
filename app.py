"""Meeting Minutes AI — บันทึกเสียง • ถอดเสียง • สรุปรายงานการประชุม
GUI: CustomTkinter | ถอดเสียง: faster-whisper | สรุป: Ollama / Claude / OpenAI-compatible
"""
import datetime
import multiprocessing
import os
import queue
import sys
import threading
import traceback
from tkinter import filedialog, messagebox

import customtkinter as ctk

from config import APP_VERSION, load_config, models_dir, save_config
from exporter import export_docx, export_markdown, export_text
from local_llm import BACKENDS, LLM_BY_ID, LLM_BY_LABEL, LLM_MODELS, Cancelled, get_engine
from recorder import Recorder, list_input_devices
from summarizer import TEMPLATES, summarize, test_connection
from transcriber import (ASR_BY_ID, ASR_BY_LABEL, ASR_MODELS, Transcriber, fmt_ts, is_downloaded,
                         quality_warning, resolve_model, segments_to_srt, segments_to_text)

THAI_MONTHS = ["มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
               "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
FONT = "Leelawadee UI" if sys.platform == "win32" else "Tahoma"
PROVIDERS = {"builtin": "AI ในตัวโปรแกรม (ไม่ต้องติดตั้งเพิ่ม)", "ollama": "Ollama (รันในเครื่อง)", "anthropic": "Anthropic Claude API",
             "openai": "OpenAI-compatible API"}
LANGS = {"th": "ไทย", "en": "อังกฤษ", "auto": "ตรวจจับอัตโนมัติ"}
AUDIO_TYPES = [("ไฟล์เสียง/วิดีโอ", "*.wav *.flac *.mp3 *.m4a *.aac *.ogg *.opus *.wma *.mp4 *.mkv *.webm"),
               ("ทุกไฟล์", "*.*")]


def thai_date(d: datetime.date) -> str:
    return f"{d.day} {THAI_MONTHS[d.month - 1]} {d.year + 543}"


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        ctk.set_appearance_mode(self.cfg.get("appearance", "light"))
        ctk.set_default_color_theme("blue")
        self.title(f"Meeting Minutes AI {APP_VERSION} — บันทึก • ถอดเสียง • สรุปรายงานการประชุม")
        self._fit_to_screen(1200, 820)

        self.f = ctk.CTkFont(family=FONT, size=14)
        self.fb = ctk.CTkFont(family=FONT, size=14, weight="bold")
        self.fh = ctk.CTkFont(family=FONT, size=16, weight="bold")
        self.ftext = ctk.CTkFont(family=FONT, size=15)

        self.ui_q: queue.Queue = queue.Queue()
        self.recorder = Recorder()
        self.transcriber = Transcriber(models_dir())
        self.audio_path = None
        self.segments = []
        self.cancel_evt = threading.Event()
        self.busy = False
        self.devices = []

        self._build()
        self._on_asr_change(ASR_BY_ID.get(self.cfg.get("asr_model"), ASR_BY_ID["large-v3-turbo"]).label, save=False)
        self._refresh_llm_status()
        self.after(100, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ============================================================ helpers
    def ui(self, fn, *a):
        """เรียกจาก worker thread เพื่อสั่งงาน UI อย่างปลอดภัย"""
        self.ui_q.put((fn, a))

    def _poll(self):
        try:
            while True:
                fn, a = self.ui_q.get_nowait()
                fn(*a)
        except queue.Empty:
            pass
        if self.recorder.recording:
            self.lbl_timer.configure(text=fmt_ts(self.recorder.elapsed))
            self.level_bar.set(min(self.recorder.level * 8, 1.0))
        self.after(100, self._poll)

    def _label(self, parent, text, bold=False):
        return ctk.CTkLabel(parent, text=text, font=self.fb if bold else self.f, anchor="w")

    def _run_bg(self, target, *args):
        def wrapper():
            try:
                target(*args)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.ui(self._set_busy, False)
                self.ui(messagebox.showerror, "เกิดข้อผิดพลาด", str(e))
        threading.Thread(target=wrapper, daemon=True).start()

    def _set_busy(self, busy: bool):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for b in (self.btn_transcribe, self.btn_summarize, self.btn_import, self.btn_rec):
            b.configure(state=state)
        self.btn_cancel.configure(state="normal" if busy else "disabled")
        self.btn_cancel2.configure(state="normal" if busy else "disabled")

    # ============================================================ layout
    def _fit_to_screen(self, want_w, want_h):
        """หน้าต่างไม่ล้นจอบนโน้ตบุ๊กที่ตั้งขยายหน้าจอ 125-150% (ขอบล่างเคยจมใต้ taskbar)"""
        try:
            scale = ctk.ScalingTracker.get_window_scaling(self)
        except Exception:  # noqa: BLE001
            scale = 1.0
        sw, sh = self.winfo_screenwidth() / scale, self.winfo_screenheight() / scale
        w, h = int(min(want_w, sw - 40)), int(min(want_h, sh - 90))  # เผื่อ taskbar + title bar
        self.geometry(f"{w}x{h}+{max(0, int((sw - w) / 2))}+10")
        self.minsize(min(900, w), min(600, h))
        self._bind_shortcuts_any_layout()

    def _bind_shortcuts_any_layout(self):
        """Ctrl+C/V/X/A/Z ใช้ได้แม้คีย์บอร์ดเป็นภาษาไทย
        Tk ผูกปุ่มลัดกับตัวอักษร (keysym) — เมื่อเลย์เอาต์เป็นไทย ปุ่ม V ให้ keysym เป็น 'อ' จึงวางข้อความไม่ได้
        ที่นี่ดูรหัสปุ่มจริง (Windows virtual-key) แทน"""
        if sys.platform != "win32":
            return
        vk = {86: "<<Paste>>", 67: "<<Copy>>", 88: "<<Cut>>", 65: "<<SelectAll>>", 90: "<<Undo>>", 89: "<<Redo>>"}

        def on_ctrl_key(event):
            if event.keysym.lower() in ("v", "c", "x", "a", "z", "y"):
                return None  # เลย์เอาต์อังกฤษ — Tk จัดการเอง
            virtual = vk.get(event.keycode)
            if not virtual:
                return None
            w = event.widget
            try:
                if virtual == "<<SelectAll>>":
                    if w.winfo_class() == "Text":
                        w.tag_add("sel", "1.0", "end-1c")
                    else:
                        w.select_range(0, "end")
                        w.icursor("end")
                else:
                    w.event_generate(virtual)
            except Exception:  # noqa: BLE001
                return None
            return "break"
        self.bind_all("<Control-KeyPress>", on_ctrl_key, add="+")

    def _build(self):
        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        t1 = self.tabs.add("① บันทึก & ถอดเสียง")
        t2 = self.tabs.add("② สรุปรายงานการประชุม")
        t3 = self.tabs.add("⚙ ตั้งค่า")
        try:
            self.tabs._segmented_button.configure(font=self.fb)
        except Exception:
            pass
        self._build_tab_record(t1)
        self._build_tab_summary(t2)
        self._build_tab_settings(t3)

    # ---------------------------------------------------------- tab 1
    def _build_tab_record(self, tab):
        top = ctk.CTkFrame(tab)
        top.pack(fill="x", padx=6, pady=6)

        self._label(top, "ไมโครโฟน:", True).grid(row=0, column=0, padx=8, pady=8, sticky="w")
        self.cmb_device = ctk.CTkOptionMenu(top, values=["-"], width=460, font=self.f, dropdown_font=self.f)
        self.cmb_device.grid(row=0, column=1, columnspan=3, padx=4, sticky="w")
        ctk.CTkButton(top, text="⟳", width=36, command=self._refresh_devices).grid(row=0, column=4, padx=4)

        self.btn_rec = ctk.CTkButton(top, text="●  เริ่มบันทึก", font=self.fb, fg_color="#c62828",
                                     hover_color="#8e0000", width=140, command=self._toggle_record)
        self.btn_rec.grid(row=1, column=0, padx=8, pady=8)
        self.btn_pause = ctk.CTkButton(top, text="❚❚  พัก", font=self.fb, width=110, state="disabled",
                                       command=self._toggle_pause)
        self.btn_pause.grid(row=1, column=1, padx=4, sticky="w")
        self.lbl_timer = ctk.CTkLabel(top, text="00:00:00", font=ctk.CTkFont(family="Consolas", size=28, weight="bold"))
        self.lbl_timer.grid(row=1, column=2, padx=16)
        self.level_bar = ctk.CTkProgressBar(top, width=220)
        self.level_bar.set(0)
        self.level_bar.grid(row=1, column=3, padx=8)
        self.btn_import = ctk.CTkButton(top, text="📂  นำเข้าไฟล์เสียง", font=self.fb, width=160,
                                        command=self._import_audio)
        self.btn_import.grid(row=1, column=5, padx=8)

        self.lbl_file = self._label(top, "ไฟล์เสียง: (ยังไม่มี)")
        self.lbl_file.grid(row=2, column=0, columnspan=6, padx=8, pady=(0, 8), sticky="w")

        mrow = ctk.CTkFrame(tab)
        mrow.pack(fill="x", padx=6, pady=(0, 6))
        self._label(mrow, "โมเดลถอดเสียง:", True).pack(side="left", padx=8, pady=8)
        self.cmb_asr = ctk.CTkOptionMenu(mrow, values=[m.label for m in ASR_MODELS], width=330,
                                         font=self.f, dropdown_font=self.f, command=self._on_asr_change)
        self.cmb_asr.pack(side="left", padx=4)
        self._label(mrow, "ภาษา:", True).pack(side="left", padx=(14, 4))
        self.cmb_lang = ctk.CTkOptionMenu(mrow, values=list(LANGS.values()), width=150, font=self.f,
                                          dropdown_font=self.f, command=self._on_lang_change)
        self.cmb_lang.set(LANGS.get(self.cfg.get("language", "th"), LANGS["th"]))
        self.cmb_lang.pack(side="left", padx=4)
        self.chk_enhance = ctk.CTkCheckBox(mrow, text="ปรับเสียงห้องประชุม", font=self.f, command=self._on_enhance_change)
        if self.cfg.get("enhance_audio", True):
            self.chk_enhance.select()
        self.chk_enhance.pack(side="left", padx=(14, 4))
        self.lbl_asr_info = ctk.CTkLabel(mrow, text="", font=ctk.CTkFont(family=FONT, size=12),
                                         text_color="gray", anchor="w", justify="left", wraplength=420)
        self.lbl_asr_info.pack(side="left", padx=12, fill="x", expand=True)

        bar = ctk.CTkFrame(tab)
        bar.pack(fill="x", padx=6, pady=(0, 6))
        self.btn_transcribe = ctk.CTkButton(bar, text="▶  ถอดเสียง", font=self.fb, width=140,
                                            fg_color="#2e7d32", hover_color="#1b5e20", command=self._start_transcribe)
        self.btn_transcribe.pack(side="left", padx=8, pady=8)
        self.btn_cancel = ctk.CTkButton(bar, text="ยกเลิก", width=80, state="disabled", fg_color="gray",
                                        command=self.cancel_evt.set)
        self.btn_cancel.pack(side="left", padx=4)
        self.pb_tr = ctk.CTkProgressBar(bar, width=260)
        self.pb_tr.set(0)
        self.pb_tr.pack(side="left", padx=10)
        self.lbl_tr_status = self._label(bar, "พร้อม")
        self.lbl_tr_status.pack(side="left", padx=6, fill="x", expand=True)
        self.chk_ts = ctk.CTkCheckBox(bar, text="แสดงเวลา", font=self.f, command=self._render_transcript)
        self.chk_ts.select()
        self.chk_ts.pack(side="right", padx=8)

        self._label(tab, "บทถอดเสียง (แก้ไขได้ก่อนนำไปสรุป):", True).pack(anchor="w", padx=10)
        self.txt_transcript = ctk.CTkTextbox(tab, font=self.ftext, wrap="word")
        self.txt_transcript.pack(fill="both", expand=True, padx=6, pady=6)

        self._refresh_devices()

    # ---------------------------------------------------------- tab 2
    def _build_tab_summary(self, tab):
        tab.grid_columnconfigure(1, weight=1)
        tab.grid_rowconfigure(0, weight=1)

        left = ctk.CTkScrollableFrame(tab, width=360, label_text="ข้อมูลการประชุม", label_font=self.fh)
        left.grid(row=0, column=0, sticky="nsew", padx=(6, 4), pady=6)
        self.info = {}
        today = thai_date(datetime.date.today())
        for key, label, default in [
            ("title", "ชื่อการประชุม", ""), ("number", "ครั้งที่", ""), ("date", "วันที่", today),
            ("place", "สถานที่", ""), ("chair", "ประธาน", ""), ("start_time", "เวลาเริ่ม (น.)", ""),
            ("end_time", "เวลาเลิก (น.)", ""), ("recorder", "ผู้จดรายงาน", self.cfg.get("recorder_name", "")),
        ]:
            self._label(left, label).pack(anchor="w", padx=6, pady=(6, 0))
            e = ctk.CTkEntry(left, font=self.f)
            e.insert(0, default)
            e.pack(fill="x", padx=6)
            self.info[key] = e
        self._label(left, "ผู้มาประชุม (บรรทัดละ 1 คน, ใส่ตำแหน่งได้)").pack(anchor="w", padx=6, pady=(8, 0))
        self.txt_attendees = ctk.CTkTextbox(left, height=150, font=self.f)
        self.txt_attendees.pack(fill="x", padx=6)
        self._label(left, "ผู้ไม่มาประชุม (ถ้ามี)").pack(anchor="w", padx=6, pady=(8, 0))
        self.txt_absent = ctk.CTkTextbox(left, height=70, font=self.f)
        self.txt_absent.pack(fill="x", padx=6)
        self._label(left, "รูปแบบรายงาน").pack(anchor="w", padx=6, pady=(8, 0))
        self.cmb_template = ctk.CTkOptionMenu(left, values=list(TEMPLATES.keys()), font=self.f, dropdown_font=self.f)
        self.cmb_template.set(self.cfg.get("template", list(TEMPLATES)[0]))
        self.cmb_template.pack(fill="x", padx=6, pady=(0, 10))

        right = ctk.CTkFrame(tab)
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 6), pady=6)
        bar = ctk.CTkFrame(right, fg_color="transparent")
        bar.pack(fill="x", pady=(6, 0))
        self.btn_summarize = ctk.CTkButton(bar, text="✨  สรุปรายงานการประชุม", font=self.fb, width=200,
                                           fg_color="#6a1b9a", hover_color="#4a148c", command=self._start_summarize)
        self.btn_summarize.pack(side="left", padx=8)
        self.btn_cancel2 = ctk.CTkButton(bar, text="ยกเลิก", width=80, state="disabled", fg_color="gray",
                                         command=self.cancel_evt.set)
        self.btn_cancel2.pack(side="left", padx=4)
        self.pb_sum = ctk.CTkProgressBar(bar, width=200)
        self.pb_sum.set(0)
        self.pb_sum.pack(side="left", padx=10)
        self.lbl_sum_status = self._label(bar, "")
        self.lbl_sum_status.pack(side="left", padx=6)
        self.lbl_ai = ctk.CTkLabel(right, text="", font=ctk.CTkFont(family=FONT, size=12), text_color="gray", anchor="w")
        self.lbl_ai.pack(anchor="w", padx=12)

        self._label(right, "รายงานการประชุม (Markdown — แก้ไขได้ก่อนส่งออก):", True).pack(anchor="w", padx=8, pady=(8, 0))
        self.txt_summary = ctk.CTkTextbox(right, font=self.ftext, wrap="word")
        self.txt_summary.pack(fill="both", expand=True, padx=6, pady=6)

        ex = ctk.CTkFrame(right, fg_color="transparent")
        ex.pack(fill="x", pady=(0, 8))
        self._label(ex, "ส่งออก:", True).pack(side="left", padx=8)
        for text, cmd in [("📄 Word (.docx)", self._export_docx), ("Markdown (.md)", self._export_md),
                          ("บทถอดเสียง (.txt)", self._export_txt), ("คำบรรยาย (.srt)", self._export_srt)]:
            ctk.CTkButton(ex, text=text, font=self.f, width=150, command=cmd).pack(side="left", padx=4)

    # ---------------------------------------------------------- tab 3
    def _build_tab_settings(self, tab):
        sf = ctk.CTkScrollableFrame(tab)
        sf.pack(fill="both", expand=True, padx=6, pady=6)
        sf.grid_columnconfigure(1, weight=1)
        self.set_w = {}
        r = 0

        def section(title):
            nonlocal r
            ctk.CTkLabel(sf, text=title, font=self.fh, anchor="w").grid(row=r, column=0, columnspan=3,
                                                                       sticky="w", padx=8, pady=(16, 4))
            r += 1

        def row(key, label, kind="entry", values=None, show=None, hint=""):
            nonlocal r
            self._label(sf, label).grid(row=r, column=0, sticky="w", padx=8, pady=4)
            if kind == "combo":
                w = ctk.CTkComboBox(sf, values=values, font=self.f, dropdown_font=self.f, width=420)
                w.set(str(self.cfg.get(key, "")))
            elif kind == "option":
                w = ctk.CTkOptionMenu(sf, values=values, font=self.f, dropdown_font=self.f, width=420)
                w.set(str(self.cfg.get(key, values[0])))
            else:
                w = ctk.CTkEntry(sf, font=self.f, width=420, show=show)
                w.insert(0, str(self.cfg.get(key, "")))
            w.grid(row=r, column=1, sticky="w", padx=4, pady=4)
            if hint:
                ctk.CTkLabel(sf, text=hint, font=ctk.CTkFont(family=FONT, size=12), text_color="gray",
                             anchor="w").grid(row=r, column=2, sticky="w", padx=6)
            self.set_w[key] = w
            r += 1

        section("โมเดลถอดเสียง")
        self._label(sf, "โมเดล").grid(row=r, column=0, sticky="w", padx=8, pady=4)
        self.cmb_asr2 = ctk.CTkOptionMenu(sf, values=[m.label for m in ASR_MODELS], width=420,
                                          font=self.f, dropdown_font=self.f, command=self._on_asr_change)
        self.cmb_asr2.grid(row=r, column=1, sticky="w", padx=4, pady=4)
        ctk.CTkButton(sf, text="📋 ตารางเปรียบเทียบโมเดล", font=self.f, command=self._show_model_table)\
            .grid(row=r, column=2, sticky="w", padx=6)
        r += 1

        ctk.CTkLabel(sf, text="💻 รันในเครื่อง (ข้อมูลไม่ออกนอกเครื่อง)", font=self.fb, anchor="w")\
            .grid(row=r, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        r += 1
        row("asr_custom_local", "โมเดลกำหนดเอง")
        ctk.CTkButton(sf, text="เลือกโฟลเดอร์…", width=110,
                      command=lambda: self._browse_into("asr_custom_local")).grid(row=r - 1, column=2, sticky="w", padx=6)
        ctk.CTkLabel(sf, text="ใช้เมื่อเลือก “กำหนดเอง” — ใส่ path โฟลเดอร์โมเดล CTranslate2 หรือชื่อ repo บน Hugging Face",
                     font=ctk.CTkFont(family=FONT, size=12), text_color="gray", anchor="w")\
            .grid(row=r, column=1, columnspan=2, sticky="w", padx=4)
        r += 1
        row("whisper_device", "ประมวลผลด้วย", "option", ["cpu", "cuda"], hint="cuda = การ์ดจอ NVIDIA")
        row("whisper_compute", "Compute type", "option", ["int8", "int8_float16", "float16", "float32"],
            hint="CPU ใช้ int8 • GPU ใช้ float16 หรือ int8_float16")

        ctk.CTkLabel(sf, text="☁ ผ่าน API (ไฟล์เสียงจะถูกส่งออกไปประมวลผลภายนอก)", font=self.fb, anchor="w")\
            .grid(row=r, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        r += 1
        row("groq_key", "Groq API Key", show="•", hint="สมัครที่ console.groq.com")
        row("asr_openai_key", "OpenAI API Key (ถอดเสียง)", show="•", hint="ว่างไว้ = ใช้ Key เดียวกับส่วนสรุป")
        row("asr_custom_base", "API กำหนดเอง: Base URL", hint="เซิร์ฟเวอร์ที่มี /audio/transcriptions")
        row("asr_custom_key", "API กำหนดเอง: Key", show="•")
        row("asr_custom_model", "API กำหนดเอง: Model")

        ctk.CTkLabel(sf, text="ตัวเลือกเพิ่มเติม", font=self.fb, anchor="w")\
            .grid(row=r, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        r += 1
        self._label(sf, "คำศัพท์เฉพาะ / ชื่อคน").grid(row=r, column=0, sticky="nw", padx=8, pady=4)
        self.txt_glossary = ctk.CTkTextbox(sf, height=70, width=420, font=self.f)
        self.txt_glossary.insert("1.0", self.cfg.get("glossary", ""))
        self.txt_glossary.grid(row=r, column=1, sticky="w", padx=4)
        ctk.CTkLabel(sf, text="เช่น ชื่อผู้บริหาร ชื่อระบบ คำย่อ — ช่วยให้ถอดแม่นขึ้น", font=ctk.CTkFont(family=FONT, size=12),
                     text_color="gray").grid(row=r, column=2, sticky="w", padx=6)
        r += 1

        section("AI สำหรับสรุปรายงาน")
        self._label(sf, "ผู้ให้บริการ").grid(row=r, column=0, sticky="w", padx=8, pady=4)
        self.cmb_provider = ctk.CTkOptionMenu(sf, values=list(PROVIDERS.values()), font=self.f,
                                              dropdown_font=self.f, width=420)
        self.cmb_provider.set(PROVIDERS.get(self.cfg.get("provider", "builtin")))
        self.cmb_provider.grid(row=r, column=1, sticky="w", padx=4)
        ctk.CTkButton(sf, text="ทดสอบการเชื่อมต่อ", font=self.f, command=self._test_ai).grid(row=r, column=2, sticky="w", padx=6)
        r += 1

        ctk.CTkLabel(sf, text="🧠 AI ในตัวโปรแกรม (llama.cpp — ทำงานในเครื่อง ไม่ต้องลง Ollama)", font=self.fb, anchor="w")\
            .grid(row=r, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        r += 1
        self._label(sf, "โมเดล").grid(row=r, column=0, sticky="w", padx=8, pady=4)
        self.cmb_llm = ctk.CTkOptionMenu(sf, values=[m.label for m in LLM_MODELS], font=self.f, dropdown_font=self.f,
                                         width=420, command=lambda _: self._refresh_llm_status())
        self.cmb_llm.set(LLM_BY_ID.get(self.cfg.get("llm_model"), LLM_MODELS[0]).label)
        self.cmb_llm.grid(row=r, column=1, sticky="w", padx=4, pady=4)
        self.lbl_llm_info = ctk.CTkLabel(sf, text="", font=ctk.CTkFont(family=FONT, size=12), text_color="gray",
                                         anchor="w", justify="left", wraplength=380)
        self.lbl_llm_info.grid(row=r, column=2, sticky="w", padx=6)
        r += 1
        self._label(sf, "ประมวลผลด้วย").grid(row=r, column=0, sticky="w", padx=8, pady=4)
        self.cmb_backend = ctk.CTkOptionMenu(sf, values=list(BACKENDS.values()), font=self.f, dropdown_font=self.f,
                                             width=420, command=lambda _: self._refresh_llm_status())
        self.cmb_backend.set(BACKENDS.get(self.cfg.get("llm_backend", "cpu")))
        self.cmb_backend.grid(row=r, column=1, sticky="w", padx=4, pady=4)
        ctk.CTkLabel(sf, text="Vulkan ใช้ได้กับการ์ดจอเกือบทุกยี่ห้อ ถ้ามีปัญหาให้กลับมาใช้ CPU",
                     font=ctk.CTkFont(family=FONT, size=12), text_color="gray").grid(row=r, column=2, sticky="w", padx=6)
        r += 1
        row("llm_ctx", "Context (tokens)", hint="16384 เหมาะกับ RAM 16 GB • ใหญ่ขึ้น = ใช้ RAM มากขึ้น")
        row("llm_custom", "โมเดลกำหนดเอง")
        ctk.CTkButton(sf, text="เลือกไฟล์ .gguf…", width=120, command=self._browse_gguf)\
            .grid(row=r - 1, column=2, sticky="w", padx=6)
        ctk.CTkLabel(sf, text="ใช้เมื่อเลือก “กำหนดเอง” — ไฟล์ .gguf ในเครื่อง หรือ repo:คำในชื่อไฟล์ เช่น Qwen/Qwen3-14B-GGUF:q4_k_m",
                     font=ctk.CTkFont(family=FONT, size=12), text_color="gray", anchor="w")\
            .grid(row=r, column=1, columnspan=2, sticky="w", padx=4)
        r += 1
        llm_bar = ctk.CTkFrame(sf, fg_color="transparent")
        llm_bar.grid(row=r, column=1, columnspan=2, sticky="we", padx=4, pady=(4, 8))
        self.btn_llm_prepare = ctk.CTkButton(llm_bar, text="⬇  ดาวน์โหลด / เตรียม AI ในตัว", font=self.fb,
                                             width=230, command=self._prepare_llm)
        self.btn_llm_prepare.pack(side="left")
        self.pb_llm = ctk.CTkProgressBar(llm_bar, width=200)
        self.pb_llm.set(0)
        self.pb_llm.pack(side="left", padx=10)
        self.lbl_llm_status = ctk.CTkLabel(llm_bar, text="", font=ctk.CTkFont(family=FONT, size=12), anchor="w")
        self.lbl_llm_status.pack(side="left", fill="x", expand=True)
        r += 1

        ctk.CTkLabel(sf, text="🔌 บริการอื่น", font=self.fb, anchor="w")\
            .grid(row=r, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        r += 1
        row("ollama_url", "Ollama URL", hint="ติดตั้งจาก ollama.com แล้ว ollama pull <model>")
        row("ollama_model", "Ollama model", hint="โมเดลที่รองรับภาษาไทยดี เช่น qwen2.5, typhoon")
        row("ollama_ctx", "Ollama context (tokens)")
        row("anthropic_key", "Anthropic API Key", show="•")
        row("anthropic_model", "Claude model")
        row("openai_base", "OpenAI-compatible Base URL", hint="เช่น api.openai.com/v1, Typhoon, LM Studio")
        row("openai_key", "API Key", show="•")
        row("openai_model", "Model")
        row("chunk_chars", "ขนาดแบ่งช่วง (ตัวอักษร)", hint="บทถอดเสียงยาวกว่านี้จะสรุปทีละช่วงก่อน")

        section("ทั่วไป")
        row("recordings_dir", "โฟลเดอร์เก็บไฟล์")
        ctk.CTkButton(sf, text="เลือก…", width=80, command=self._browse_dir).grid(row=r - 1, column=2, sticky="w", padx=6)
        row("recorder_name", "ชื่อผู้จดรายงาน (ค่าเริ่มต้น)")
        row("appearance", "ธีม", "option", ["light", "dark", "system"])

        ctk.CTkButton(sf, text="💾  บันทึกการตั้งค่า", font=self.fb, width=200, command=self._save_settings)\
            .grid(row=r, column=1, sticky="w", padx=4, pady=20)
        r += 1
        section("ทดสอบโมเดลบนเครื่องนี้")
        ctk.CTkButton(sf, text="🧪  ทดสอบหลายโมเดล…", font=self.fb, width=200, command=self._open_selftest)\
            .grid(row=r, column=1, sticky="w", padx=4, pady=4)
        ctk.CTkLabel(sf, text="ถอดเสียงและสรุปไฟล์เดียวกันด้วยหลายโมเดล แล้วเทียบความเร็ว/ผลลัพธ์ เพื่อเลือกโมเดลที่เหมาะกับเครื่อง",
                     font=ctk.CTkFont(family=FONT, size=12), text_color="gray").grid(row=r, column=2, sticky="w", padx=6)
        r += 1
        ctk.CTkLabel(sf, text=f"โมเดล Whisper เก็บที่: {models_dir()}", font=ctk.CTkFont(family=FONT, size=12),
                     text_color="gray").grid(row=r, column=0, columnspan=3, sticky="w", padx=8)

    # ============================================================ recording
    def _refresh_devices(self):
        self.devices = list_input_devices()
        names = [n for _, n in self.devices] or ["(ไม่พบไมโครโฟน)"]
        self.cmb_device.configure(values=names)
        saved = self.cfg.get("input_device")
        self.cmb_device.set(saved if saved in names else names[0])

    def _selected_device(self):
        name = self.cmb_device.get()
        for idx, n in self.devices:
            if n == name:
                return idx
        return None

    def _toggle_record(self):
        if not self.recorder.recording:
            out_dir = self.cfg.get("recordings_dir")
            os.makedirs(out_dir, exist_ok=True)
            fname = datetime.datetime.now().strftime("meeting_%Y%m%d_%H%M%S.flac")
            path = os.path.join(out_dir, fname)
            try:
                self.recorder.start(path, self._selected_device())
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("เริ่มบันทึกไม่ได้", str(e))
                return
            self.cfg["input_device"] = self.cmb_device.get()
            self.btn_rec.configure(text="■  หยุดบันทึก")
            self.btn_pause.configure(state="normal", text="❚❚  พัก")
            for b in (self.btn_import, self.btn_transcribe):
                b.configure(state="disabled")
            if not self.info["start_time"].get():
                self.info["start_time"].insert(0, datetime.datetime.now().strftime("%H.%M"))
            self.lbl_file.configure(text=f"กำลังบันทึก → {path}")
        else:
            try:
                path = self.recorder.stop()
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("บันทึกผิดพลาด", str(e))
                path = self.recorder.path
            self.btn_rec.configure(text="●  เริ่มบันทึก")
            self.btn_pause.configure(state="disabled", text="❚❚  พัก")
            for b in (self.btn_import, self.btn_transcribe):
                b.configure(state="normal")
            self.level_bar.set(0)
            self.info["end_time"].delete(0, "end")
            self.info["end_time"].insert(0, datetime.datetime.now().strftime("%H.%M"))
            self._set_audio(path)
            if messagebox.askyesno("บันทึกเสร็จแล้ว", f"บันทึกไฟล์แล้ว ({fmt_ts(self.recorder.elapsed)})\nต้องการถอดเสียงเลยหรือไม่?"):
                self._start_transcribe()

    def _toggle_pause(self):
        if self.recorder.paused:
            self.recorder.resume()
            self.btn_pause.configure(text="❚❚  พัก")
        else:
            self.recorder.pause()
            self.btn_pause.configure(text="▶  ต่อ")

    def _import_audio(self):
        path = filedialog.askopenfilename(title="เลือกไฟล์เสียงการประชุม", filetypes=AUDIO_TYPES)
        if path:
            self._set_audio(path)

    def _set_audio(self, path):
        self.audio_path = path
        self.lbl_file.configure(text=f"ไฟล์เสียง: {path}")

    # ============================================================ transcription
    def _start_transcribe(self):
        if not self.audio_path or not os.path.exists(self.audio_path):
            messagebox.showwarning("ไม่มีไฟล์เสียง", "กรุณาบันทึกเสียงหรือนำเข้าไฟล์เสียงก่อน")
            return
        if self.segments and not messagebox.askyesno("ถอดเสียงใหม่", "บทถอดเสียงเดิมจะถูกแทนที่ ต้องการดำเนินการต่อหรือไม่?"):
            return
        self.cancel_evt.clear()
        self._set_busy(True)
        self.segments = []
        self.txt_transcript.delete("1.0", "end")
        self.pb_tr.set(0)
        self._run_bg(self._transcribe_worker)

    def _transcribe_worker(self):
        c = dict(self.cfg)
        status = lambda t: self.ui(lambda: self.lbl_tr_status.configure(text=t))  # noqa: E731

        def on_seg(seg):
            self.segments.append(seg)
            line = (f"[{fmt_ts(seg.start)}] " if self.chk_ts.get() else "") + seg.text + "\n"
            self.ui(lambda l=line: (self.txt_transcript.insert("end", l), self.txt_transcript.see("end")))

        def on_prog(p):
            self.ui(lambda: (self.pb_tr.set(p), self.lbl_tr_status.configure(text=f"กำลังถอดเสียง… {p * 100:.0f}%")))

        self.transcriber.transcribe(self.audio_path, c, on_status=status, on_segment=on_seg,
                                    on_progress=on_prog, cancel_event=self.cancel_evt)
        self.ui(self._update_asr_info)  # อัปเดตสถานะ "ดาวน์โหลดแล้ว"
        cancelled = self.cancel_evt.is_set()
        warn = None
        if not cancelled:
            try:
                from faster_whisper.audio import decode_audio
                dur = len(decode_audio(self.audio_path, sampling_rate=16000)) / 16000.0
            except Exception:  # noqa: BLE001
                dur = self.segments[-1].end if self.segments else 0
            warn = quality_warning(self.segments, dur, c.get("language", "th"))
        # บันทึกอัตโนมัติข้างไฟล์เสียง
        try:
            base = os.path.splitext(self.audio_path)[0]
            export_text(base + "_transcript.txt", segments_to_text(self.segments, True))
        except OSError:
            pass

        def done():
            self._set_busy(False)
            self.pb_tr.set(1 if not cancelled else self.pb_tr.get())
            self.lbl_tr_status.configure(text="ยกเลิกแล้ว" if cancelled else f"ถอดเสียงเสร็จ {len(self.segments)} ช่วง")
            if warn:
                self.lbl_tr_status.configure(text="⚠ ถอดเสียงเสร็จ แต่คุณภาพอาจต่ำ")
                messagebox.showwarning("คุณภาพการถอดเสียง", warn)
            elif not cancelled:
                self.tabs.set("② สรุปรายงานการประชุม")
        self.ui(done)

    # ------------------------------------------------------------ model selection
    def _on_asr_change(self, label, save=True):
        m = ASR_BY_LABEL[label]
        self.cfg["asr_model"] = m.id
        for w in (getattr(self, "cmb_asr", None), getattr(self, "cmb_asr2", None)):
            if w is not None:
                w.set(label)
        if m.langs and self.cfg.get("language") not in m.langs:
            self._on_lang_change(LANGS[m.langs[0]])
            self.cmb_lang.set(LANGS[m.langs[0]])
        self._update_asr_info()
        if save:
            save_config(self.cfg)

    def _on_enhance_change(self):
        self.cfg["enhance_audio"] = bool(self.chk_enhance.get())
        save_config(self.cfg)

    def _on_lang_change(self, label):
        self.cfg["language"] = next(k for k, v in LANGS.items() if v == label)
        save_config(self.cfg)

    def _update_asr_info(self):
        m = ASR_BY_ID.get(self.cfg.get("asr_model"), ASR_BY_ID["large-v3-turbo"])
        parts = []
        if m.engine == "local":
            try:
                rm = resolve_model(self.cfg)
                ready = is_downloaded(rm, models_dir())
            except RuntimeError:
                ready = False
            if m.size:
                parts.append(f"ขนาด {m.size}")
            parts.append("✓ ดาวน์โหลดแล้ว" if ready else "⬇ จะดาวน์โหลดเมื่อใช้ครั้งแรก")
        else:
            parts.append("☁ ใช้อินเทอร์เน็ต ส่งไฟล์เสียงไปประมวลผลภายนอก")
        if m.note:
            parts.append(m.note)
        self.lbl_asr_info.configure(text=" • ".join(parts))

    def _show_model_table(self):
        win = ctk.CTkToplevel(self)
        win.title("เปรียบเทียบโมเดลถอดเสียง")
        win.geometry("900x560")
        win.transient(self)
        box = ctk.CTkTextbox(win, font=ctk.CTkFont(family=FONT, size=14), wrap="word")
        box.pack(fill="both", expand=True, padx=10, pady=10)
        lines = []
        for m in ASR_MODELS:
            where = "ในเครื่อง" if m.engine == "local" else "API"
            ready = " ✓ ดาวน์โหลดแล้ว" if m.engine == "local" and is_downloaded(m, models_dir()) else ""
            lines.append(f"{m.label}\n    [{where}] {m.size or '-'} — {m.note}{ready}\n    โมเดล: {m.model or '(กำหนดเองในหน้าตั้งค่า)'}\n")
        box.insert("1.0", "\n".join(lines))
        box.configure(state="disabled")

    def _browse_into(self, key):
        d = filedialog.askdirectory(title="เลือกโฟลเดอร์โมเดล")
        if d:
            w = self.set_w[key]
            w.delete(0, "end")
            w.insert(0, d)

    # ------------------------------------------------------------ built-in LLM
    def _llm_cfg_from_ui(self):
        cfg = dict(self.cfg)
        cfg["llm_model"] = LLM_BY_LABEL[self.cmb_llm.get()].id
        cfg["llm_backend"] = next(k for k, v in BACKENDS.items() if v == self.cmb_backend.get())
        cfg["llm_custom"] = self.set_w["llm_custom"].get().strip()
        return cfg

    def _refresh_llm_status(self):
        cfg = self._llm_cfg_from_ui()
        m = LLM_BY_ID[cfg["llm_model"]]
        info = f"ไฟล์ {m.size} • ต้องการ RAM ~{m.ram} • {m.note}" if m.size else m.note
        try:
            st = get_engine().status(cfg)
            ready = ("✓ โมเดลพร้อม" if st["model_ready"] else "⬇ ยังไม่ได้ดาวน์โหลดโมเดล") + " • " + \
                    ("✓ llama.cpp พร้อม" if st["server_ready"] else "⬇ ยังไม่มี llama.cpp")
        except RuntimeError as e:
            ready = str(e)
        self.lbl_llm_info.configure(text=info)
        self.lbl_llm_status.configure(text=ready)
        prov = self.cfg.get("provider", "builtin")
        name = LLM_BY_ID.get(self.cfg.get("llm_model"), LLM_MODELS[0]).label.split(" — ")[0] if prov == "builtin" else {
            "ollama": f"Ollama: {self.cfg.get('ollama_model')}", "anthropic": f"Claude: {self.cfg.get('anthropic_model')}",
            "openai": f"API: {self.cfg.get('openai_model')}"}.get(prov, prov)
        self.lbl_ai.configure(text=f"AI ที่ใช้สรุป: {name}  (เปลี่ยนได้ที่ ⚙ ตั้งค่า)")

    def _prepare_llm(self):
        cfg = self._llm_cfg_from_ui()
        self.cancel_evt.clear()
        self.btn_llm_prepare.configure(state="disabled")

        def prog(msg, p=None):
            self.ui(lambda: (self.lbl_llm_status.configure(text=msg), p is not None and self.pb_llm.set(p)))

        def work():
            try:
                get_engine().ensure(cfg, prog, self.cancel_evt)
                prog("✓ AI ในตัวพร้อมใช้งาน (โหลดอยู่ในหน่วยความจำแล้ว)", 1.0)
            except Cancelled as e:
                prog(str(e))
            except Exception as e:  # noqa: BLE001
                prog("✗ เตรียมไม่สำเร็จ")
                self.ui(messagebox.showerror, "AI ในตัว", str(e))
            finally:
                self.ui(lambda: self.btn_llm_prepare.configure(state="normal"))
        threading.Thread(target=work, daemon=True).start()

    def _browse_gguf(self):
        p = filedialog.askopenfilename(title="เลือกไฟล์โมเดล .gguf", filetypes=[("GGUF model", "*.gguf")])
        if p:
            w = self.set_w["llm_custom"]
            w.delete(0, "end")
            w.insert(0, p)
            self.cmb_llm.set(LLM_BY_ID["custom"].label)
            self._refresh_llm_status()

    # ------------------------------------------------------------ self-test
    def _open_selftest(self):
        import selftest
        if getattr(self, "_st_win", None) is not None and self._st_win.winfo_exists():
            self._st_win.focus()
            return
        hw = selftest.hardware()
        auto_asr, auto_llm = selftest.pick_models(hw)
        win = ctk.CTkToplevel(self)
        self._st_win = win
        win.title("ทดสอบหลายโมเดลบนเครื่องนี้")
        try:
            sc = ctk.ScalingTracker.get_window_scaling(self)
        except Exception:  # noqa: BLE001
            sc = 1.0
        win.geometry(f"{int(min(980, self.winfo_screenwidth() / sc - 40))}x{int(min(720, self.winfo_screenheight() / sc - 90))}+20+10")
        win.transient(self)
        win.grid_columnconfigure(1, weight=1)
        win.grid_rowconfigure(1, weight=1)
        gpu = hw["nvidia_gpu"] or "ไม่มี NVIDIA"
        ctk.CTkLabel(win, text=f"เครื่องนี้: {hw['cpu']} • {hw['threads']} threads • RAM {hw['ram_gb']} GB • GPU: {gpu}",
                     font=self.fb, anchor="w").grid(row=0, column=0, columnspan=2, sticky="we", padx=12, pady=(12, 4))

        left = ctk.CTkScrollableFrame(win, width=330)
        left.grid(row=1, column=0, sticky="nsw", padx=(12, 6), pady=6)
        self._label(left, "ไฟล์เสียงสำหรับทดสอบ", True).pack(anchor="w", padx=6, pady=(4, 0))
        frow = ctk.CTkFrame(left, fg_color="transparent")
        frow.pack(fill="x", padx=6)
        st_file = ctk.CTkEntry(frow, font=self.f)
        if self.audio_path:
            st_file.insert(0, self.audio_path)
        st_file.pack(side="left", fill="x", expand=True)

        def pick():
            p = filedialog.askopenfilename(parent=win, title="เลือกไฟล์เสียงการประชุม", filetypes=AUDIO_TYPES)
            if p:
                st_file.delete(0, "end")
                st_file.insert(0, p)
        ctk.CTkButton(frow, text="เลือก…", width=60, command=pick).pack(side="left", padx=(4, 0))
        mrow = ctk.CTkFrame(left, fg_color="transparent")
        mrow.pack(fill="x", padx=6, pady=(6, 0))
        self._label(mrow, "ทดสอบเฉพาะ (นาทีแรก)").pack(side="left")
        st_min = ctk.CTkEntry(mrow, width=60, font=self.f)
        st_min.insert(0, "3")
        st_min.pack(side="left", padx=6)
        self._label(mrow, "0 = ทั้งไฟล์").pack(side="left")

        self._label(left, "โมเดลถอดเสียง", True).pack(anchor="w", padx=6, pady=(12, 0))
        asr_vars = {}
        for m in ASR_MODELS:
            if m.id.startswith("custom"):
                continue
            v = ctk.BooleanVar(value=m.id in auto_asr)
            ctk.CTkCheckBox(left, text=m.label, variable=v, font=self.f).pack(anchor="w", padx=10, pady=2)
            asr_vars[m.id] = v
        self._label(left, "AI สรุปรายงาน (AI ในตัว)", True).pack(anchor="w", padx=6, pady=(12, 0))
        llm_vars = {}
        for m in LLM_MODELS:
            if m.id == "custom":
                continue
            v = ctk.BooleanVar(value=m.id in auto_llm)
            ctk.CTkCheckBox(left, text=f"{m.label.split(' — ')[0]} ({m.size}, RAM {m.ram})", variable=v,
                            font=self.f).pack(anchor="w", padx=10, pady=2)
            llm_vars[m.id] = v
        self._label(left, "การปรับเสียงห้องประชุม (ถอดเสียง)").pack(anchor="w", padx=6, pady=(10, 0))
        st_enh = ctk.CTkOptionMenu(left, values=["เปิด", "ปิด", "เทียบ เปิด กับ ปิด"], font=self.f, dropdown_font=self.f)
        st_enh.set("เปิด" if self.cfg.get("enhance_audio", True) else "ปิด")
        st_enh.pack(fill="x", padx=10, pady=(0, 4))
        self._label(left, "AI ประมวลผลด้วย").pack(anchor="w", padx=6, pady=(10, 0))
        st_be = ctk.CTkOptionMenu(left, values=["CPU", "GPU (Vulkan)", "เทียบ CPU กับ GPU"], font=self.f, dropdown_font=self.f)
        st_be.set("CPU")
        st_be.pack(fill="x", padx=10, pady=(0, 4))
        self._label(left, "ติ๊กไว้ล่วงหน้าตาม RAM ของเครื่อง • โมเดลที่ยังไม่มีจะดาวน์โหลดอัตโนมัติ").pack(anchor="w", padx=6, pady=8)

        right = ctk.CTkFrame(win)
        right.grid(row=1, column=1, sticky="nsew", padx=(6, 12), pady=6)
        bar = ctk.CTkFrame(right, fg_color="transparent")
        bar.pack(fill="x", pady=6)
        btn_start = ctk.CTkButton(bar, text="▶  เริ่มทดสอบ", font=self.fb, width=140, fg_color="#2e7d32", hover_color="#1b5e20")
        btn_start.pack(side="left", padx=8)
        cancel = threading.Event()
        btn_stop = ctk.CTkButton(bar, text="หยุด", width=80, fg_color="gray", state="disabled", command=cancel.set)
        btn_stop.pack(side="left", padx=4)
        btn_open = ctk.CTkButton(bar, text="📂 เปิดโฟลเดอร์ผลลัพธ์", width=170, state="disabled")
        btn_open.pack(side="left", padx=4)
        box = ctk.CTkTextbox(right, font=ctk.CTkFont(family=FONT, size=13), wrap="word")
        box.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        box.insert("end", "เลือกไฟล์เสียงและโมเดล แล้วกด \"เริ่มทดสอบ\"\n")
        out = {"dir": None}

        def append(line):
            box.insert("end", line + "\n")
            box.see("end")

        def open_dir():
            if out["dir"] and sys.platform == "win32":
                os.startfile(out["dir"])  # noqa: S606
        btn_open.configure(command=open_dir)

        def start():
            audio = st_file.get().strip()
            if not audio or not os.path.isfile(audio):
                messagebox.showwarning("ไฟล์เสียง", "กรุณาเลือกไฟล์เสียงสำหรับทดสอบ", parent=win)
                return
            asr = [k for k, v in asr_vars.items() if v.get()]
            llm = [k for k, v in llm_vars.items() if v.get()]
            if not asr:
                messagebox.showwarning("โมเดล", "เลือกโมเดลถอดเสียงอย่างน้อย 1 ตัว", parent=win)
                return
            argv = [audio, "--asr", ",".join(asr), "--minutes", st_min.get().strip() or "0",
                    "--enhance", {"เปิด": "on", "ปิด": "off"}.get(st_enh.get(), "both")]
            if llm:
                argv += ["--llm", ",".join(llm), "--backend",
                         {"CPU": "cpu", "GPU (Vulkan)": "vulkan"}.get(st_be.get(), "cpu,vulkan")]
            out["dir"] = os.path.splitext(audio)[0] + "_selftest"
            cancel.clear()
            box.delete("1.0", "end")
            btn_start.configure(state="disabled")
            btn_stop.configure(state="normal")

            def work():
                try:
                    report = selftest.run(argv, on_log=lambda l: self.ui(append, l), cancel=cancel, base_cfg=dict(self.cfg))
                    with open(report, encoding="utf-8") as f:
                        text = f.read()
                    self.ui(lambda: (box.delete("1.0", "end"), box.insert("1.0", text), btn_open.configure(state="normal")))
                except selftest.Cancelled:
                    self.ui(append, "— หยุดการทดสอบแล้ว (ผลที่ได้ถึงตอนนี้อยู่ในโฟลเดอร์ผลลัพธ์) —")
                    self.ui(lambda: btn_open.configure(state="normal"))
                except BaseException as e:  # noqa: BLE001
                    traceback.print_exc()
                    self.ui(append, f"✗ ทดสอบล้มเหลว: {e}")
                finally:
                    self.ui(lambda: (btn_start.configure(state="normal"), btn_stop.configure(state="disabled")))
            threading.Thread(target=work, daemon=True).start()
        btn_start.configure(command=start)

    def _render_transcript(self):
        if not self.segments:
            return
        self.txt_transcript.delete("1.0", "end")
        self.txt_transcript.insert("1.0", segments_to_text(self.segments, bool(self.chk_ts.get())))

    # ============================================================ summary
    def _meeting_info(self) -> dict:
        info = {k: e.get().strip() for k, e in self.info.items()}
        info["attendees"] = [x.strip() for x in self.txt_attendees.get("1.0", "end").splitlines() if x.strip()]
        info["absent"] = [x.strip() for x in self.txt_absent.get("1.0", "end").splitlines() if x.strip()]
        return info

    def _start_summarize(self):
        transcript = self.txt_transcript.get("1.0", "end").strip()
        if not transcript:
            messagebox.showwarning("ยังไม่มีบทถอดเสียง", "กรุณาถอดเสียงก่อน หรือวางข้อความลงในช่องบทถอดเสียง")
            return
        from summarizer import SHORT_TRANSCRIPT, content_length
        if content_length(transcript) < SHORT_TRANSCRIPT and not messagebox.askyesno(
                "บทถอดเสียงสั้นมาก", f"บทถอดเสียงมีเนื้อหาเพียง {content_length(transcript)} ตัวอักษร\n"
                "AI อาจสร้างรายงานที่มีข้อมูลไม่ครบหรือไม่ถูกต้อง\n\nต้องการสรุปต่อหรือไม่?"):
            return
        if self.txt_summary.get("1.0", "end").strip() and not messagebox.askyesno(
                "สรุปใหม่", "รายงานเดิมจะถูกแทนที่ ต้องการดำเนินการต่อหรือไม่?"):
            return
        self.cfg["template"] = self.cmb_template.get()
        if self.cfg.get("provider") == "builtin":
            try:
                st = get_engine().status(self.cfg)
            except RuntimeError as e:
                messagebox.showerror("AI ในตัว", str(e))
                return
            if not st["model_ready"]:
                m = st["model"]
                if not messagebox.askyesno("ดาวน์โหลดโมเดล AI", f"ต้องดาวน์โหลดโมเดล {m.label} "
                                           f"{('ขนาดประมาณ ' + m.size) if m.size else ''} (ครั้งเดียว)"
                                           f"{'' if st['server_ready'] else ' และตัวรัน llama.cpp'}\n\nดาวน์โหลดเลยหรือไม่?"):
                    return
        self.cancel_evt.clear()
        self._set_busy(True)
        self.pb_sum.set(0)
        self._run_bg(self._summarize_worker, transcript, self._meeting_info(), self.cmb_template.get())

    def _summarize_worker(self, transcript, info, template):
        def status(s, p=None):
            self.ui(lambda: (self.lbl_sum_status.configure(text=s), p is not None and self.pb_sum.set(p)))

        result = summarize(transcript, info, template, self.cfg, on_status=status, cancel_event=self.cancel_evt)
        if self.audio_path:
            try:
                export_markdown(os.path.splitext(self.audio_path)[0] + "_minutes.md", result, info)
            except OSError:
                pass

        def done():
            self._set_busy(False)
            self.txt_summary.delete("1.0", "end")
            self.txt_summary.insert("1.0", result)
        self.ui(done)

    # ============================================================ export
    def _default_name(self, suffix):
        base = os.path.splitext(os.path.basename(self.audio_path))[0] if self.audio_path else "meeting"
        return base + suffix

    def _ask_save(self, ext, types, suffix):
        return filedialog.asksaveasfilename(defaultextension=ext, filetypes=types,
                                            initialdir=self.cfg.get("recordings_dir"),
                                            initialfile=self._default_name(suffix))

    def _export_docx(self):
        body = self.txt_summary.get("1.0", "end").strip()
        if not body:
            messagebox.showwarning("ยังไม่มีรายงาน", "กรุณาสรุปรายงานก่อน")
            return
        path = self._ask_save(".docx", [("Word", "*.docx")], "_รายงานการประชุม.docx")
        if path:
            try:
                export_docx(path, body, self._meeting_info())
            except PermissionError:
                messagebox.showerror("บันทึกไม่ได้", "ไฟล์อาจเปิดอยู่ใน Word กรุณาปิดไฟล์แล้วลองใหม่")
                return
            if messagebox.askyesno("ส่งออกสำเร็จ", f"บันทึกแล้ว:\n{path}\n\nเปิดไฟล์เลยหรือไม่?") and sys.platform == "win32":
                os.startfile(path)  # noqa: S606

    def _export_md(self):
        body = self.txt_summary.get("1.0", "end").strip()
        path = body and self._ask_save(".md", [("Markdown", "*.md")], "_minutes.md")
        if path:
            export_markdown(path, body, self._meeting_info())
            messagebox.showinfo("ส่งออกสำเร็จ", path)

    def _export_txt(self):
        text = self.txt_transcript.get("1.0", "end").strip()
        path = text and self._ask_save(".txt", [("Text", "*.txt")], "_transcript.txt")
        if path:
            export_text(path, text)
            messagebox.showinfo("ส่งออกสำเร็จ", path)

    def _export_srt(self):
        if not self.segments:
            messagebox.showwarning("ไม่มีข้อมูลเวลา", "ไฟล์ .srt ต้องมาจากการถอดเสียงในโปรแกรม")
            return
        path = self._ask_save(".srt", [("SubRip", "*.srt")], ".srt")
        if path:
            export_text(path, segments_to_srt(self.segments))
            messagebox.showinfo("ส่งออกสำเร็จ", path)

    # ============================================================ settings
    def _collect_settings(self) -> dict:
        cfg = dict(self.cfg)
        for k, w in self.set_w.items():
            v = w.get().strip()
            if k in ("chunk_chars", "ollama_ctx", "llm_ctx"):
                try:
                    v = int(v)
                except ValueError:
                    v = self.cfg[k]
            cfg[k] = v
        cfg["glossary"] = self.txt_glossary.get("1.0", "end").strip()
        cfg["provider"] = next(k for k, v in PROVIDERS.items() if v == self.cmb_provider.get())
        cfg["llm_model"] = LLM_BY_LABEL[self.cmb_llm.get()].id
        cfg["llm_backend"] = next(k for k, v in BACKENDS.items() if v == self.cmb_backend.get())
        return cfg

    def _save_settings(self):
        self.cfg = self._collect_settings()
        save_config(self.cfg)
        self._update_asr_info()
        self._refresh_llm_status()
        ctk.set_appearance_mode(self.cfg["appearance"])
        messagebox.showinfo("ตั้งค่า", "บันทึกการตั้งค่าแล้ว")

    def _browse_dir(self):
        d = filedialog.askdirectory(initialdir=self.cfg.get("recordings_dir"))
        if d:
            w = self.set_w["recordings_dir"]
            w.delete(0, "end")
            w.insert(0, d)

    def _test_ai(self):
        cfg = self._collect_settings()

        def work():
            reply = test_connection(cfg, lambda m, p=None: self.ui(lambda: self.lbl_llm_status.configure(text=m)))
            self.ui(messagebox.showinfo, "ทดสอบ AI", f"ตอบกลับจาก {PROVIDERS[cfg['provider']]}:\n\n{reply}")
        self._run_bg(work)

    # ============================================================ close
    def _on_close(self):
        if self.recorder.recording:
            if not messagebox.askyesno("กำลังบันทึกอยู่", "ต้องการหยุดบันทึกและปิดโปรแกรมหรือไม่?\n(ไฟล์เสียงจะถูกบันทึกไว้)"):
                return
            try:
                self.recorder.stop()
            except Exception:  # noqa: BLE001
                pass
        self.cancel_evt.set()
        try:
            get_engine().stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            save_config(self.cfg)
        except OSError:
            pass
        self.destroy()


def _fix_std_streams():
    """ไฟล์ .exe แบบไม่มี console: sys.stdout/stderr เป็น None → ไลบรารีที่พิมพ์แถบความคืบหน้า
    (เช่น ตอนดาวน์โหลดโมเดลจาก Hugging Face) จะ error — ส่งไปลงไฟล์ log แทน"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    from config import app_dir
    try:
        log = open(os.path.join(app_dir(), "app.log"), "a", encoding="utf-8", buffering=1)
    except OSError:
        log = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log


def main():
    multiprocessing.freeze_support()
    _fix_std_streams()
    if "--selftest" in sys.argv:
        from selftest import run
        argv = [a for a in sys.argv[1:] if a != "--selftest"]
        try:
            report = run(argv)
            msg, ok = f"ทดสอบเสร็จแล้ว\n\nรายงาน: {report}", True
        except SystemExit as e:
            msg, ok = f"ใช้งาน: MeetingMinutesAI.exe --selftest <ไฟล์เสียง> [--asr ...] [--llm ...] [--minutes N]\n\n{e}", False
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            msg, ok = f"ทดสอบล้มเหลว: {e}", False
        if getattr(sys, "frozen", False):  # .exe ไม่มี console → แจ้งผลด้วยหน้าต่าง
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            (messagebox.showinfo if ok else messagebox.showerror)("ezeMeeting self-test", msg)
            root.destroy()
            if ok and sys.platform == "win32":
                os.startfile(report)  # noqa: S606
        return
    if sys.platform == "win32":
        try:  # ให้ตัวหนังสือคมบนจอ High-DPI
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
