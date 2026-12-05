"""ทดสอบหลายโมเดลบนเครื่องนี้ แล้วเขียนรายงานเปรียบเทียบ

ใช้:  MeetingMinutesAI.exe --selftest "C:\\path\\meeting.mp3"
      MeetingMinutesAI.exe --selftest meeting.mp3 --asr tiny,large-v3-turbo,th-medium --llm typhoon25-4b,qwen3-8b
      python app.py --selftest meeting.mp3 --minutes 5          (ทดสอบเฉพาะ 5 นาทีแรก)

ไม่ระบุ --asr / --llm → เลือกโมเดลที่เหมาะกับ RAM / การ์ดจอของเครื่องให้อัตโนมัติ
ผลลัพธ์อยู่ในโฟลเดอร์ <ชื่อไฟล์เสียง>_selftest\\ ข้างไฟล์เสียง: report.md, results.json, ไฟล์ถอดเสียง/รายงานของแต่ละโมเดล
"""
import argparse
import datetime
import json
import re
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback


# ------------------------------------------------------------------ hardware
def ram_gb() -> float:
    try:
        if sys.platform == "win32":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 2**30
        with open("/proc/meminfo") as f:
            return int(f.readline().split()[1]) / 2**20
    except Exception:  # noqa: BLE001
        return 0.0


def cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        except OSError:
            pass
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def nvidia_gpu():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        out = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10, creationflags=flags).stdout.strip()
        return out.splitlines()[0] if out else None
    except Exception:  # noqa: BLE001
        return None


def hardware() -> dict:
    return {"os": f"{platform.system()} {platform.release()} ({platform.machine()})", "cpu": cpu_name(),
            "threads": os.cpu_count(), "ram_gb": round(ram_gb(), 1), "nvidia_gpu": nvidia_gpu(),
            "python": platform.python_version(), "frozen": bool(getattr(sys, "frozen", False))}


def pick_models(hw: dict):
    ram = hw["ram_gb"] or 8
    asr = ["large-v3-turbo", "th-large-v3"]
    llm = ["typhoon25-4b"]
    if ram >= 15:
        llm.append("typhoon21-12b")
    if ram >= 40:
        llm.append("typhoon25-30b")
    return asr, llm


# ------------------------------------------------------------------ helpers
def audio_seconds(path: str) -> float:
    from faster_whisper.audio import decode_audio
    return len(decode_audio(path, sampling_rate=16000)) / 16000.0


def cut_audio(path: str, minutes: float, out_dir: str) -> str:
    """ตัดเฉพาะ N นาทีแรกเพื่อให้ทดสอบหลายโมเดลได้เร็ว"""
    import soundfile as sf
    from faster_whisper.audio import decode_audio
    a = decode_audio(path, sampling_rate=16000)[: int(minutes * 60 * 16000)]
    out = os.path.join(out_dir, "clip.flac")
    sf.write(out, a, 16000, format="FLAC", subtype="PCM_16")
    return out


def fmt_s(x):
    return "-" if x is None else (f"{x:.0f} วิ" if x < 120 else f"{x / 60:.1f} นาที")


# ------------------------------------------------------------------ main
class Cancelled(Exception):
    pass


def run(argv=None, on_log=None, cancel=None, base_cfg=None) -> str:
    ap = argparse.ArgumentParser(prog="MeetingMinutesAI --selftest")
    ap.add_argument("audio")
    ap.add_argument("--asr", help="id โมเดลถอดเสียง คั่นด้วย , (ดูใน transcriber.ASR_MODELS)")
    ap.add_argument("--llm", help="id โมเดลสรุป คั่นด้วย , (ดูใน local_llm.LLM_MODELS)")
    ap.add_argument("--minutes", type=float, default=0, help="ทดสอบเฉพาะ N นาทีแรก (0 = ทั้งไฟล์)")
    ap.add_argument("--device", default="", help="cpu / cuda (ค่าเริ่มต้น: ตามการตั้งค่า)")
    ap.add_argument("--enhance", default="", help="on / off / both — ปรับเสียงห้องประชุมก่อนถอด (both = เทียบสองแบบ)")
    ap.add_argument("--backend", default="", help="cpu / vulkan / cuda สำหรับ AI ในตัว (คั่นด้วย , เพื่อเทียบหลายแบบ เช่น cpu,vulkan)")
    ap.add_argument("--out", default="", help="โฟลเดอร์ผลลัพธ์")
    args = ap.parse_args(argv)

    from config import load_config, models_dir
    from local_llm import LLM_BY_ID, get_engine
    from summarizer import summarize
    from transcriber import ASR_BY_ID, Transcriber, is_downloaded, quality_warning, resolve_model, segments_to_text

    audio = os.path.abspath(args.audio)
    out_dir = args.out or os.path.splitext(audio)[0] + "_selftest"
    os.makedirs(out_dir, exist_ok=True)
    log_path = os.path.join(out_dir, "selftest.log")
    log_f = open(log_path, "a", encoding="utf-8")

    def log(msg):
        line = f"[{datetime.datetime.now():%H:%M:%S}] {msg}"
        print(line, flush=True)
        log_f.write(line + "\n")
        log_f.flush()
        if on_log:
            on_log(line)

    def check_cancel():
        if cancel is not None and cancel.is_set():
            log("ยกเลิกการทดสอบ")
            results["cancelled"] = True
            save()
            raise Cancelled("ยกเลิกแล้ว")

    hw = hardware()
    log(f"เครื่อง: {json.dumps(hw, ensure_ascii=False)}")
    auto_asr, auto_llm = pick_models(hw)
    # --asr none = ไม่ถอดเสียงใหม่ ใช้ transcript_*.txt จากการทดสอบครั้งก่อนในโฟลเดอร์ผลลัพธ์
    asr_ids = [] if args.asr == "none" else ([x.strip() for x in args.asr.split(",")] if args.asr else auto_asr)
    # --llm none = ไม่ทดสอบ AI สรุป (เดิมเมื่อไม่ได้ติ๊ก หน้าต่างทดสอบไม่ส่ง --llm แล้วโปรแกรมเลือกให้เอง → ทดสอบทั้งที่ผู้ใช้ไม่ได้เลือก)
    llm_ids = [] if args.llm == "none" else ([x.strip() for x in args.llm.split(",")] if args.llm else auto_llm)
    for i in asr_ids:
        if i not in ASR_BY_ID:
            raise SystemExit(f"ไม่รู้จักโมเดลถอดเสียง: {i}")
    for i in llm_ids:
        if i not in LLM_BY_ID:
            raise SystemExit(f"ไม่รู้จักโมเดลสรุป: {i}")

    base = dict(base_cfg) if base_cfg else load_config()
    if args.device:
        base["whisper_device"] = args.device
        base["whisper_compute"] = "float16" if args.device == "cuda" else "int8"
    backends = [b.strip() for b in args.backend.split(",") if b.strip()] or [base.get("llm_backend", "cpu")]

    src = cut_audio(audio, args.minutes, out_dir) if args.minutes > 0 else audio
    dur = audio_seconds(src)
    log(f"ไฟล์ทดสอบ: {src} ({dur / 60:.1f} นาที)")

    results = {"hardware": hw, "audio": audio, "audio_seconds": dur, "asr": [], "llm": [],
               "started": datetime.datetime.now().isoformat(timespec="seconds")}

    def save():
        with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        write_report(out_dir, results)

    # ---------------- ASR ----------------
    tr = Transcriber(models_dir())
    enh_modes = {"on": [True], "off": [False], "both": [True, False]}.get(
        args.enhance, [bool(base.get("enhance_audio", True))])
    for mid, enh in [(x, e) for x in asr_ids for e in enh_modes]:
        check_cancel()
        cfg = dict(base, asr_model=mid, enhance_audio=enh)
        m = resolve_model(cfg)
        tag = "" if len(enh_modes) == 1 else (" [ปรับเสียง]" if enh else " [เสียงเดิม]")
        rid = mid + ("" if len(enh_modes) == 1 else ("+enh" if enh else "+raw"))
        r = {"id": rid, "model": mid, "enhance": enh, "label": m.label + tag, "ok": False}
        log(f"=== ถอดเสียง: {m.label}{tag}")
        try:
            r["first_download"] = m.engine == "local" and not is_downloaded(m, models_dir())
            t0 = time.time()
            if m.engine == "local":
                tr._load_local(m.model, cfg["whisper_device"], cfg["whisper_compute"], lambda s: log("  " + s))
            r["load_s"] = round(time.time() - t0, 1)
            t1 = time.time()
            segs = tr.transcribe(src, cfg, on_status=lambda s: log("  " + s), cancel_event=cancel)
            r["transcribe_s"] = round(time.time() - t1, 1)
            r["rtf"] = round(r["transcribe_s"] / max(dur, 1), 3)
            text = segments_to_text(segs, True)
            r.update(ok=True, segments=len(segs), chars=len(text), sample=segments_to_text(segs[:6], False)[:400],
                     chars_per_min=round(len("".join(x.text for x in segs).replace(" ", "")) / max(dur / 60, 0.1)),
                     warning=quality_warning(segs, dur, cfg.get("language", "th")))
            path = os.path.join(out_dir, f"transcript_{rid}.txt")
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write(text)
            r["file"] = os.path.basename(path)
            log(f"  ✓ โหลด {fmt_s(r['load_s'])} • ถอด {fmt_s(r['transcribe_s'])} (RTF {r['rtf']}) • {len(segs)} ช่วง"
                f" • {r['chars_per_min']} ตัวอักษร/นาที" + ("  ⚠ คุณภาพต่ำ" if r["warning"] else ""))
        except Exception as e:  # noqa: BLE001
            r["error"] = f"{type(e).__name__}: {e}"
            log("  ✗ " + r["error"])
            log_f.write(traceback.format_exc())
        finally:
            tr.unload()
        results["asr"].append(r)
        save()

    # ---------------- LLM ----------------
    prefer = ["th-large-v3", "large-v3", "large-v3-turbo", "th-large", "th-medium", "medium", "small", "tiny"]
    good = [r for r in results["asr"] if r["ok"] and r.get("chars")]
    if not asr_ids:
        prev = sorted(n for n in os.listdir(out_dir) if n.startswith("transcript_") and n.endswith(".txt"))
        for n in prev:
            rid = n[len("transcript_"):-4]
            with open(os.path.join(out_dir, n), encoding="utf-8-sig") as f:
                body = re.sub(r"^\[[\d:]+\]\s*", "", f.read(), flags=re.M)
            good.append({"id": rid, "model": rid.split("+")[0], "file": n, "chars": len(body),
                         "chars_per_min": round(len(body.replace(" ", "").replace("\n", "")) / max(dur / 60, 0.1))})
        log("ใช้บทถอดเสียงจากการทดสอบครั้งก่อน: " + (", ".join(prev) or "ไม่พบ"))
    ok = {r["id"]: r for r in good}
    best = None
    for p in prefer:  # โมเดลที่แม่นที่สุดก่อน; ถ้ามีทั้งปรับ/ไม่ปรับเสียง เลือกแบบที่ได้ข้อความต่อนาทีมากกว่าและไม่มีคำเตือน
        cands = [r for r in good if r.get("model", r["id"]) == p]
        if cands:
            best = max(cands, key=lambda r: (not r.get("warning"), r.get("chars_per_min", 0)))["id"]
            break
    best = best or next(iter(ok), None)
    if best is None:
        log("ไม่มีบทถอดเสียงที่ใช้ได้ ข้ามการทดสอบ AI สรุป")
    else:
        with open(os.path.join(out_dir, ok[best]["file"]), encoding="utf-8-sig") as f:
            transcript = f.read()
        results["llm_input"] = best
        info = {}  # ไม่ใส่ชื่อการประชุม — ไม่ให้ AI ใช้เป็นเนื้อหา
        eng = get_engine()
        for lid, be in [(x, b) for b in backends for x in llm_ids]:
            check_cancel()
            cfg = dict(base, provider="builtin", llm_model=lid, llm_backend=be)
            m = LLM_BY_ID[lid]
            label = m.label.split(" — ")[0] + (f" [{be.upper()}]" if len(backends) > 1 or be != "cpu" else "")
            r = {"id": lid, "backend": be, "label": label, "ok": False}
            log(f"=== สรุปรายงาน: {label} (จากบทถอดเสียงของ {best})")
            try:
                r["first_download"] = eng.local_model_path(eng.resolve(cfg)) is None
                t0 = time.time()
                last = [0.0]

                def dl(s, p=None):  # แสดงความคืบหน้าการดาวน์โหลดทุก ~10 วินาที
                    if time.time() - last[0] > 10:
                        last[0] = time.time()
                        log("  " + s)
                eng.ensure(cfg, dl, cancel)
                r["load_s"] = round(time.time() - t0, 1)
                t1 = time.time()
                md = summarize(transcript, info, base.get("template", "ราชการ (ระเบียบวาระ 1-5)"), cfg,
                               on_status=lambda s, p=None: log("  " + s) if not s.startswith(("ดาวน์โหลด", "กำลังโหลดโมเดลเข้า")) else None,
                               cancel_event=cancel)
                r["summarize_s"] = round(time.time() - t1, 1)
                r["used_backend"] = eng.active_backend
                if eng.active_backend != be and eng.last_gpu_error:
                    tail = [ln for ln in eng.last_gpu_error.splitlines() if " E " in ln or "rror" in ln][-3:]
                    log("  สาเหตุที่ใช้การ์ดจอไม่ได้: " + " | ".join(t.strip()[:160] for t in tail))
                if eng.active_backend != be and be != "auto":
                    r["label"] += f" → ใช้ {eng.active_backend.upper()} แทน"
                path = os.path.join(out_dir, f"minutes_{lid}_{be}.md")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(md)
                r.update(ok=True, chars=len(md), file=os.path.basename(path),
                         has_agenda="ระเบียบวาระ" in md or "##" in md)
                log(f"  ✓ โหลด {fmt_s(r['load_s'])} • สรุป {fmt_s(r['summarize_s'])} • {len(md)} ตัวอักษร")
            except Exception as e:  # noqa: BLE001
                r["error"] = f"{type(e).__name__}: {e}"
                log("  ✗ " + r["error"][:500])
                log_f.write(traceback.format_exc())
            finally:
                eng.stop()
            results["llm"].append(r)
            save()

    results["finished"] = datetime.datetime.now().isoformat(timespec="seconds")
    save()
    log(f"เสร็จแล้ว รายงาน: {os.path.join(out_dir, 'report.md')}")
    log_f.close()
    return os.path.join(out_dir, "report.md")


def write_report(out_dir: str, res: dict):
    hw = res["hardware"]
    L = ["# ผลทดสอบ ezeMeeting บนเครื่องนี้", "",
         f"- เครื่อง: {hw['cpu']} • {hw['threads']} threads • RAM {hw['ram_gb']} GB • GPU: {hw['nvidia_gpu'] or 'ไม่มี NVIDIA'}",
         f"- ระบบ: {hw['os']} • {'ไฟล์ .exe' if hw['frozen'] else 'Python ' + hw['python']}",
         f"- ไฟล์เสียง: {os.path.basename(res['audio'])} • ทดสอบ {res['audio_seconds'] / 60:.1f} นาที", "",
         "## ถอดเสียง", "",
         "| โมเดล | ผล | โหลดโมเดล | เวลาถอด | ความเร็ว (× เวลาจริง) | ตัวอักษร/นาที |", "|---|---|---|---|---|---|"]
    for r in res["asr"]:
        if r["ok"]:
            speed = f"{1 / r['rtf']:.1f}×" if r["rtf"] else "-"
            dl = " (รวมดาวน์โหลด)" if r.get("first_download") else ""
            mark = "⚠ คุณภาพต่ำ" if r.get("warning") else "✓"
            L.append(f"| {r['label']} | {mark} | {fmt_s(r['load_s'])}{dl} | {fmt_s(r['transcribe_s'])} | {speed} | {r.get('chars_per_min', '-')} |")
        else:
            L.append(f"| {r['label']} | ✗ {r.get('error', '')[:120]} | | | | |")
    L += ["", "ความเร็ว 2× หมายถึงเสียง 1 ชั่วโมงใช้เวลาถอดประมาณ 30 นาที • การพูดปกติได้ประมาณ 400-800 ตัวอักษร/นาที", ""]
    for r in res["asr"]:
        if r["ok"]:
            L += [f"**{r['label']}** — ตัวอย่างข้อความ", "", "> " + r["sample"].replace("\n", " "), ""]
    if res["llm"]:
        L += ["## สรุปรายงาน (AI ในตัว)", "", f"ใช้บทถอดเสียงจาก `{res.get('llm_input')}`", "",
              "| โมเดล | ผล | โหลดโมเดล | เวลาสรุป | ความยาวรายงาน |", "|---|---|---|---|---|"]
        for r in res["llm"]:
            if r["ok"]:
                dl = " (รวมดาวน์โหลด)" if r.get("first_download") else ""
                L.append(f"| {r['label']} | ✓ | {fmt_s(r['load_s'])}{dl} | {fmt_s(r['summarize_s'])} | {r['chars']} ตัวอักษร |")
            else:
                L.append(f"| {r['label']} | ✗ {r.get('error', '')[:120]} | | | |")
        L.append("")
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L))


if __name__ == "__main__":
    run()
