"""AI ในตัวโปรแกรม — ไม่ต้องติดตั้ง Ollama

ใช้ llama.cpp (llama-server) ซึ่งเป็นเอนจินเดียวกับที่ Ollama / LM Studio ใช้ภายใน
  1. ตัวรัน llama-server: ใช้ตัวที่แนบมากับโปรแกรม (โฟลเดอร์ llama\\cpu ข้าง .exe) หรือดาวน์โหลดจาก GitHub ของ llama.cpp อัตโนมัติ
  2. โมเดล (.gguf): ดาวน์โหลดจาก Hugging Face ครั้งเดียว เก็บที่ %APPDATA%\\MeetingMinutesAI\\llm_models
  3. เปิด llama-server เบื้องหลัง (127.0.0.1 เท่านั้น ไม่เปิดสู่เครือข่าย) แล้วคุยผ่าน API แบบ OpenAI
ข้อมูลการประชุมไม่ออกนอกเครื่อง
"""
import glob
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from dataclasses import dataclass

import requests

# llama.cpp มีทั้ง release แบบมีเวอร์ชัน (เช่น v0.7.0 ไม่มีไฟล์โปรแกรม) และ build รายวัน (bXXXX มีไฟล์ .zip)
# จึงดึงรายการ release ล่าสุดหลายอันแล้วเลือกอันแรกที่มีไฟล์ตรงกับเครื่อง
GITHUB_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30"
HF_BASE = "https://huggingface.co"
IS_WIN = sys.platform == "win32"
EXE_NAME = "llama-server.exe" if IS_WIN else "llama-server"


@dataclass
class LlmModel:
    id: str
    label: str
    repo: str          # Hugging Face repo
    pattern: str       # ส่วนของชื่อไฟล์ .gguf ที่ต้องการ เช่น q4_k_m
    size: str
    ram: str
    note: str
    no_think: bool = False  # Qwen3 แบบมีโหมดคิด → ปิดด้วย /no_think


LLM_MODELS = [
    LlmModel("typhoon25-4b", "Typhoon 2.5 4B (ไทย) — เร็ว", "typhoon-ai/typhoon2.5-qwen3-4b-gguf", "q4_k_m",
             "2.5 GB", "8 GB", "LLM ภาษาไทยจาก SCB 10X เร็ว เหมาะกับเครื่อง RAM 8 GB • มักเขียนเรื่องเดียวกันซ้ำหลายวาระ"),
    LlmModel("typhoon21-12b", "Typhoon 2.1 12B (ไทย) — แนะนำ", "typhoon-ai/typhoon2.1-gemma3-12b-gguf", "q4_k_m",
             "7.3 GB", "16 GB", "LLM ภาษาไทยจาก SCB 10X (Gemma 3) จัดวาระและงานที่ต้องทำได้ดีกว่า 4B ชัดเจน • ช้ากว่าราว 2 เท่า (ประชุม 1 ชม. สรุปราว 20-30 นาที)"),
    LlmModel("qwen3-8b", "Qwen3 8B", "Qwen/Qwen3-8B-GGUF", "q4_k_m",
             "5 GB", "16 GB", "หลายภาษา เก่งการเรียบเรียง ช้ากว่า 4B ราว 2 เท่า", no_think=True),
    LlmModel("typhoon25-30b", "Typhoon 2.5 30B-A3B (ไทย) — คุณภาพสูงสุด", "scb10x/typhoon2.5-qwen3-30b-a3b-gguf",
             "q4_k_m", "18 GB", "32 GB", "ภาษาไทยดีที่สุด เป็น MoE ใช้งานจริงแค่ 3B จึงไม่ช้ามาก แต่ต้องมี RAM มาก"),
    LlmModel("custom", "กำหนดเอง (.gguf)", "", "", "", "", "ไฟล์ .gguf ในเครื่อง หรือ repo บน Hugging Face"),
]
LLM_BY_ID = {m.id: m for m in LLM_MODELS}
LLM_BY_LABEL = {m.label: m for m in LLM_MODELS}
BACKENDS = {"auto": "อัตโนมัติ (ใช้การ์ดจอถ้าได้ ไม่งั้นใช้ CPU)", "cpu": "CPU (ใช้ได้ทุกเครื่อง)",
            "vulkan": "GPU — Vulkan (NVIDIA/AMD/Intel)", "cuda": "GPU — NVIDIA CUDA"}


class Cancelled(Exception):
    pass


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


def strip_think(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return re.sub(r"^.*?</think>", "", text, flags=re.S).strip()  # กรณีไม่มีแท็กเปิด


# ======================================================================= downloads
def _download(url, dest, on_progress=None, cancel=None, label=""):
    """ดาวน์โหลดพร้อมแสดงความคืบหน้า และต่อไฟล์ที่ค้างได้ (.part)"""
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    done = os.path.getsize(part) if os.path.exists(part) else 0
    headers = {"Range": f"bytes={done}-"} if done else {}
    with requests.get(url, headers=headers, stream=True, timeout=60, allow_redirects=True) as r:
        if r.status_code == 416:  # ดาวน์โหลดครบแล้ว
            os.replace(part, dest)
            return dest
        r.raise_for_status()
        if done and r.status_code != 206:
            done = 0  # เซิร์ฟเวอร์ไม่รองรับการต่อไฟล์ → เริ่มใหม่
        total = done + int(r.headers.get("Content-Length", 0))
        last, win = 0.0, [(time.time(), done)]  # หน้าต่างเวลา ~5 วินาทีสำหรับคำนวณความเร็วปัจจุบัน
        with open(part, "ab" if done else "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 20):
                if cancel is not None and cancel.is_set():
                    raise Cancelled("ยกเลิกการดาวน์โหลด (ดาวน์โหลดต่อจากเดิมได้ภายหลัง)")
                f.write(chunk)
                done += len(chunk)
                now = time.time()
                if on_progress and (now - last > 0.3):
                    last = now
                    win.append((now, done))
                    while len(win) > 2 and now - win[0][0] > 5:
                        win.pop(0)
                    speed = (done - win[0][1]) / max(now - win[0][0], 0.1)
                    pct = done / total if total else 0
                    msg = f"{label} {human(done)} / {human(total)}" + (f"  ({human(speed)}/s)" if speed else "")
                    on_progress(msg, pct)
    os.replace(part, dest)
    return dest


def _extract(archive, dest):
    os.makedirs(dest, exist_ok=True)
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest)


# ======================================================================= engine
class LocalLLM:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.models_dir = os.path.join(data_dir, "llm_models")
        self.bin_dir = os.path.join(data_dir, "llama")
        exe_dir = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
        self.bundled_dir = os.path.join(exe_dir, "llama")
        self.log_path = os.path.join(data_dir, "llama-server.log")
        self._proc = None
        self._key = None
        self.port = None
        self.active_backend = None
        self.last_gpu_error = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ server binary
    def find_server(self, backend: str):
        for root in (os.path.join(self.bin_dir, backend), os.path.join(self.bundled_dir, backend)):
            hits = glob.glob(os.path.join(root, "**", EXE_NAME), recursive=True)
            if hits:
                return hits[0]
        return None

    @staticmethod
    def _pick_assets(assets, backend):
        names = {a["name"]: a for a in assets}
        if IS_WIN:
            if backend == "cuda":
                cands = sorted(n for n in names if re.search(r"bin-win-cuda-12[\d.]*-x64\.zip$", n)) or \
                        sorted(n for n in names if re.search(r"bin-win-cuda-[\d.]+-x64\.zip$", n))
                if not cands:
                    raise RuntimeError("ไม่พบ llama.cpp รุ่น CUDA ใน release ล่าสุด")
                main = cands[-1]
                ver = re.search(r"cuda-([\d.]+)-x64", main).group(1)
                rt = [n for n in names if n.startswith("cudart") and f"cuda-{ver}-x64" in n]
                return [names[main]] + [names[n] for n in rt[:1]]
            pat = {"cpu": r"bin-win-cpu-x64\.zip$", "vulkan": r"bin-win-vulkan-x64\.zip$"}[backend]
        elif sys.platform == "darwin":
            pat = r"bin-macos-arm64\.(zip|tar\.gz)$"
        else:
            pat = {"vulkan": r"bin-ubuntu-vulkan-x64\.(zip|tar\.gz)$"}.get(backend, r"bin-ubuntu-x64\.(zip|tar\.gz)$")
        for n, a in names.items():
            if re.search(pat, n):
                return [a]
        raise RuntimeError(f"ไม่พบไฟล์ llama.cpp สำหรับ {backend} ใน release ล่าสุด")

    def install_server(self, backend="cpu", on_progress=None, cancel=None, target_dir=None):
        target = target_dir or os.path.join(self.bin_dir, backend)
        if on_progress:
            on_progress("กำลังตรวจหา llama.cpp รุ่นล่าสุด…", 0)
        headers = {"Accept": "application/vnd.github+json"}
        if os.environ.get("GITHUB_TOKEN"):  # ใช้ตอน build บน GitHub Actions เลี่ยง rate limit
            headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
        r = requests.get(GITHUB_API, timeout=30, headers=headers)
        r.raise_for_status()
        releases = r.json()
        if isinstance(releases, dict):  # endpoint แบบ /releases/latest
            releases = [releases]
        rel, assets, last_err = None, None, None
        for cand in releases:
            if cand.get("draft"):
                continue
            try:
                assets = self._pick_assets(cand.get("assets", []), backend)
                rel = cand
                break
            except RuntimeError as e:
                last_err = e
        if rel is None:
            raise last_err or RuntimeError("ไม่พบ release ของ llama.cpp")
        tmp = os.path.join(self.data_dir, "tmp")
        if os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)
        for a in assets:
            arc = _download(a["browser_download_url"], os.path.join(tmp, a["name"]), on_progress, cancel,
                            f"ดาวน์โหลด llama.cpp {rel.get('tag_name', '')}")
            _extract(arc, target)
            os.remove(arc)
        exe = self.find_server(backend) if target_dir is None else \
            (glob.glob(os.path.join(target, "**", EXE_NAME), recursive=True) or [None])[0]
        if not exe:
            raise RuntimeError("แตกไฟล์ llama.cpp แล้วแต่ไม่พบ llama-server")
        if not IS_WIN:
            os.chmod(exe, 0o755)
        return exe

    # ------------------------------------------------------------ model files
    def _model_dir(self, m: LlmModel):
        return os.path.join(self.models_dir, m.repo.replace("/", "--"))

    def remote_files(self, m: LlmModel):
        """[(ชื่อไฟล์, ขนาด)] ของไฟล์ .gguf ที่ตรงกับ pattern (รวมไฟล์แบ่งส่วน -00001-of-0000N)"""
        r = requests.get(f"{HF_BASE}/api/models/{m.repo}/tree/main", timeout=30)
        if r.status_code == 404:
            raise RuntimeError(f"ไม่พบ repo {m.repo} บน Hugging Face")
        r.raise_for_status()
        files = [(f["path"], f.get("lfs", {}).get("size") or f.get("size", 0)) for f in r.json()
                 if f.get("type") == "file" and f["path"].lower().endswith(".gguf")
                 and "mmproj" not in f["path"].lower() and m.pattern.lower() in f["path"].lower()]
        if not files:
            raise RuntimeError(f"ไม่พบไฟล์ .gguf ที่มีคำว่า '{m.pattern}' ใน {m.repo}")
        files.sort()
        split = [f for f in files if re.search(r"-0*1-of-\d+\.gguf$", f[0])]
        if split:  # เลือกชุดแบ่งส่วนชุดแรก
            prefix = re.sub(r"-0*1-of-\d+\.gguf$", "", split[0][0])
            return [f for f in files if f[0].startswith(prefix)]
        return files[:1]

    def local_model_path(self, m: LlmModel):
        """path ไฟล์ .gguf ตัวแรกถ้าดาวน์โหลดครบแล้ว (ไม่ต่อเน็ต)"""
        if m.id == "custom" and m.repo.lower().endswith(".gguf"):
            return m.repo if os.path.isfile(m.repo) else None
        d = self._model_dir(m)
        marker = os.path.join(d, ".complete")
        if not os.path.exists(marker):
            return None
        with open(marker, encoding="utf-8") as f:
            first = f.readline().strip()
        p = os.path.join(d, first)
        return p if os.path.isfile(p) else None

    def download_model(self, m: LlmModel, on_progress=None, cancel=None):
        files = self.remote_files(m)
        d = self._model_dir(m)
        for i, (name, size) in enumerate(files, 1):
            dest = os.path.join(d, name)
            if os.path.isfile(dest) and (not size or os.path.getsize(dest) == size):
                continue
            label = f"ดาวน์โหลดโมเดล{f' ส่วนที่ {i}/{len(files)}' if len(files) > 1 else ''}"
            _download(f"{HF_BASE}/{m.repo}/resolve/main/{name}", dest, on_progress, cancel, label)
        with open(os.path.join(d, ".complete"), "w", encoding="utf-8") as f:
            f.write("\n".join(n for n, _ in files))
        return os.path.join(d, files[0][0])

    # ------------------------------------------------------------ server process
    @staticmethod
    def _free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def running(self):
        return self._proc is not None and self._proc.poll() is None

    def start(self, exe, model_path, ctx, backend, on_progress=None):
        key = (exe, model_path, int(ctx), backend)
        if self.running() and self._key == key:
            return
        self.stop()
        self.port = self._free_port()
        args = [exe, "-m", model_path, "--host", "127.0.0.1", "--port", str(self.port),
                "-c", str(int(ctx))]
        if backend == "cpu":
            args += ["-ngl", "0"]
        # GPU: ไม่กำหนด -ngl ให้ llama.cpp เลือกจำนวน layer ที่ใส่หน่วยความจำการ์ดจอได้เอง
        # (เคยบังคับ 999 → Qwen3 8B บน Radeon 780M หน่วยความจำไม่พอแล้วปิดตัว)
        log = open(self.log_path, "w", encoding="utf-8", errors="replace")
        flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
        self._proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, cwd=os.path.dirname(exe),
                                      creationflags=flags)
        self._key = key
        t0 = time.time()
        while True:
            if self._proc.poll() is not None:
                log.close()
                tail = open(self.log_path, encoding="utf-8", errors="replace").read()[-1500:]
                self._proc = None
                raise RuntimeError(f"llama-server ปิดตัวระหว่างโหลดโมเดล (RAM อาจไม่พอ หรือไฟล์เสีย)\n\n{tail}")
            try:
                if requests.get(f"http://127.0.0.1:{self.port}/health", timeout=2).status_code == 200:
                    return
            except requests.RequestException:
                pass
            if time.time() - t0 > 600:
                self.stop()
                raise RuntimeError("โหลดโมเดลนานเกิน 10 นาที")
            if on_progress:
                on_progress(f"กำลังโหลดโมเดลเข้าหน่วยความจำ… {int(time.time() - t0)} วินาที", None)
            time.sleep(1)

    def stop(self):
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    self._proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        self._proc = None
        self._key = None

    # ------------------------------------------------------------ high level
    def resolve(self, cfg) -> LlmModel:
        m = LLM_BY_ID.get(cfg.get("llm_model"), LLM_MODELS[0])
        if m.id == "custom":
            spec = cfg.get("llm_custom", "").strip()
            if not spec:
                raise RuntimeError("ยังไม่ได้ระบุโมเดลแบบกำหนดเอง (ไฟล์ .gguf หรือ repo:คำในชื่อไฟล์)")
            if spec.lower().endswith(".gguf") and os.path.isfile(spec):
                return LlmModel("custom", m.label, spec, "", "", "", "")
            repo, _, pat = spec.partition(":")
            return LlmModel("custom", m.label, repo.strip(), (pat or "q4_k_m").strip(), "", "", "")
        return m

    def status(self, cfg) -> dict:
        m = self.resolve(cfg)
        backend = cfg.get("llm_backend", "cpu")
        return {"model": m, "model_ready": self.local_model_path(m) is not None,
                "server_ready": any(self.find_server(b) for b in (["vulkan", "cpu"] if backend == "auto" else [backend])),
                "running": self.running()}

    def ensure(self, cfg, on_progress=None, cancel=None):
        """เตรียมทุกอย่างให้พร้อม แล้วคืน base URL ของ API"""
        with self._lock:
            want = cfg.get("llm_backend", "cpu")
            m = self.resolve(cfg)
            path = self.local_model_path(m) or self.download_model(m, on_progress, cancel)
            tries = {"auto": ["vulkan", "cpu"] if sys.platform != "darwin" else ["cpu"],
                     "cpu": ["cpu"]}.get(want, [want, "cpu"])  # GPU ใช้ไม่ได้ → ถอยไปใช้ CPU
            # เซิร์ฟเวอร์รันโมเดลนี้อยู่แล้วด้วย backend ที่ยอมรับได้ (รวมถึง CPU หลังถอยจาก GPU) → ใช้ต่อ ไม่โหลดใหม่
            if self.running() and self._key and self._key[1] == path and self.active_backend in tries \
                    and int(self._key[2]) == int(cfg.get("llm_ctx", 16384)):
                return f"http://127.0.0.1:{self.port}/v1", m
            last_err = None
            for backend in tries:
                try:
                    exe = self.find_server(backend) or self.install_server(backend, on_progress, cancel)
                    self.start(exe, path, cfg.get("llm_ctx", 16384), backend, on_progress)
                    self.active_backend = backend
                    if backend != tries[0] and on_progress:
                        on_progress(f"ใช้การ์ดจอไม่ได้ ({str(last_err).splitlines()[0][:80]}) — ใช้ CPU แทน", None)
                    return f"http://127.0.0.1:{self.port}/v1", m
                except Cancelled:
                    raise
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    self.last_gpu_error = f"{backend}: {e}" if backend != "cpu" else self.last_gpu_error
            raise last_err

    def chat(self, cfg, system, user, max_tokens=4096, on_progress=None, cancel=None):
        base, m = self.ensure(cfg, on_progress, cancel)
        if m.no_think:
            user += "\n\n/no_think"
        r = requests.post(f"{base}/chat/completions", timeout=3600, json={
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.2, "top_p": 0.9, "max_tokens": max_tokens, "stream": False,
        })
        if r.status_code >= 400:
            raise RuntimeError(f"AI ในตัวตอบกลับ HTTP {r.status_code}: {r.text[:400]}")
        return strip_think(r.json()["choices"][0]["message"]["content"])


_ENGINE = None


def get_engine():
    global _ENGINE
    if _ENGINE is None:
        from config import app_dir
        _ENGINE = LocalLLM(app_dir())
    return _ENGINE
