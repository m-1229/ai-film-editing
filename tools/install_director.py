"""Install pinned local Qwen3-VL weights for the optional llama.cpp director."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]/"models"/"director"
URL = "https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF/resolve/main/"
FILES = [
    ("mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",453974304,"30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d73c8cb596bd06d"),
    ("Qwen3VL-4B-Instruct-Q4_K_M.gguf",2497281664,"66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a"),
]


def install(name, size, digest):
    dst = ROOT/name
    if dst.exists() and dst.stat().st_size == size:
        with dst.open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest() == digest:
                return
    step = 16*1024*1024
    folder = ROOT/(name+".parts")
    folder.mkdir(parents=True, exist_ok=True)

    def fetch(i):
        path = folder/str(i)
        n = min(step, size-i)
        if not path.exists() or path.stat().st_size != n:
            subprocess.run(["curl","-fsSL","--retry","3","--max-time","90","-r",f"{i}-{i+n-1}",
                            "-o",str(path),URL+name+f"?download=true&part={i}"],check=True)
        if path.stat().st_size != n:
            raise ValueError(path)
        return path

    with ThreadPoolExecutor(6) as workers:
        parts = list(workers.map(fetch,range(0,size,step)))
    sha = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        staged = Path(tmp)/name
        with staged.open("wb") as output:
            for part in parts:
                chunk = part.read_bytes()
                sha.update(chunk)
                output.write(chunk)
        if sha.hexdigest() != digest:
            raise ValueError("模型文件校验失败")
        staged.replace(dst)
    print(name, "verified")
    for part in parts:
        part.unlink()
    folder.rmdir()


if __name__ == "__main__":
    for entry in FILES:
        install(*entry)
