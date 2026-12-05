"""แนบ llama.cpp (llama-server) ไปกับโปรแกรมตอน build — เครื่องปลายทางจะไม่ต้องดาวน์โหลดตัวรันเอง

ใช้: python prepare_llama.py dist\\MeetingMinutesAI\\llama [cpu vulkan ...]
"""
import os
import sys
import tempfile

from local_llm import LocalLLM


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join("dist", "MeetingMinutesAI", "llama")
    backends = sys.argv[2:] or ["cpu"]
    eng = LocalLLM(tempfile.mkdtemp())
    for b in backends:
        exe = eng.install_server(b, on_progress=lambda m, p=None: print(f"\r{m}", end="", flush=True),
                                 target_dir=os.path.join(out, b))
        print(f"\n[{b}] OK -> {exe}")


if __name__ == "__main__":
    main()
