"""บันทึกเสียงจากไมโครโฟน — เขียนลงไฟล์ FLAC ทีละช่วง ไม่กินแรมแม้ประชุมยาวหลายชั่วโมง"""
import queue
import threading

import numpy as np
import sounddevice as sd
import soundfile as sf


def list_input_devices():
    """คืนค่า [(index, ชื่อที่แสดง)] ของอุปกรณ์รับเสียงทั้งหมด"""
    devices = []
    try:
        hostapis = sd.query_hostapis()
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                api = hostapis[d["hostapi"]]["name"]
                devices.append((i, f"{d['name']}  [{api}]"))
    except Exception:
        pass
    return devices


class Recorder:
    def __init__(self):
        self.samplerate = 16000
        self.channels = 1
        self.path = None
        self.recording = False
        self.paused = False
        self.level = 0.0
        self.frames_written = 0
        self._q: queue.Queue = queue.Queue()
        self._stream = None
        self._writer_thread = None
        self._error = None

    # ---------- public ----------
    @property
    def elapsed(self) -> float:
        return self.frames_written / float(self.samplerate or 1)

    def start(self, path: str, device=None):
        if self.recording:
            return
        self.path = path
        self.frames_written = 0
        self.paused = False
        self._error = None
        self._q = queue.Queue()

        # 16 kHz mono เพียงพอสำหรับ Whisper และไฟล์เล็ก — ถ้าอุปกรณ์ไม่รองรับ ใช้ค่า default ของอุปกรณ์
        try:
            sd.check_input_settings(device=device, samplerate=16000, channels=1)
            self.samplerate = 16000
        except Exception:
            info = sd.query_devices(device, "input")
            self.samplerate = int(info["default_samplerate"])

        self.recording = True
        self._writer_thread = threading.Thread(target=self._writer, daemon=True)
        self._writer_thread.start()
        self._stream = sd.InputStream(
            device=device,
            samplerate=self.samplerate,
            channels=self.channels,
            dtype="float32",
            callback=self._callback,
            blocksize=0,
        )
        self._stream.start()

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self) -> str:
        if not self.recording:
            return self.path
        try:
            if self._stream:
                self._stream.stop()
                self._stream.close()
        finally:
            self._stream = None
            self.recording = False
            if self._writer_thread:
                self._writer_thread.join(timeout=10)
            self.level = 0.0
        if self._error:
            raise RuntimeError(self._error)
        return self.path

    # ---------- internal ----------
    def _callback(self, indata, frames, time_info, status):
        if self.paused:
            self.level = 0.0
            return
        self._q.put(indata.copy())
        self.level = float(np.sqrt(np.mean(np.square(indata))))

    def _writer(self):
        try:
            with sf.SoundFile(self.path, mode="w", samplerate=self.samplerate,
                              channels=self.channels, format="FLAC", subtype="PCM_16") as f:
                while self.recording or not self._q.empty():
                    try:
                        data = self._q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    f.write(data)
                    self.frames_written += len(data)
        except Exception as e:  # noqa: BLE001
            self._error = f"เขียนไฟล์เสียงไม่สำเร็จ: {e}"
            self.recording = False
