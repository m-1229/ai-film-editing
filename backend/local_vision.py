"""Optional local-only llama.cpp vision inference for montage jobs."""
import atexit
import base64
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
import urllib.request

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]/"models"/"director"
MODEL = ROOT/"Qwen3VL-4B-Instruct-Q4_K_M.gguf"
PROJECTION = ROOT/"mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf"
SERVER = ROOT/"runtime"/("llama-server.exe" if os.name == "nt" else "llama-server")
_lock = threading.RLock()
_process = _idle = None
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def available():
    return (os.environ.get("MONTAGE_VISION", "1") != "0" and
            all(f.is_file() and f.stat().st_size for f in (MODEL, PROJECTION, SERVER)))


def stop():
    global _process
    with _lock:
        if _process and _process.poll() is None:
            _process.terminate()
            try:
                _process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                _process.kill()
        _process = None


atexit.register(stop)


def _start():
    global _process, _port, _token
    if _process and _process.poll() is None:
        return
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        _port = sock.getsockname()[1]
    _token = secrets.token_urlsafe(32)
    cmd = [str(SERVER), "-m", MODEL.name, "--mmproj", PROJECTION.name,
           "--host", "127.0.0.1", "--port", str(_port), "--api-key", _token,
           "-c", "8192", "-np", "1", "-ngl", "99", "--no-webui"]
    with (ROOT/"inference.log").open("wb") as log:
        _process = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for _ in range(240):
        if _process.poll() is not None:
            break
        try:
            _request("/health", None, 2)
            return
        except OSError:
            time.sleep(.25)
    stop()
    raise RuntimeError("本地视觉服务启动失败，查看 models/director/inference.log")


def _request(path, data, timeout):
    request = urllib.request.Request(f"http://127.0.0.1:{_port}"+path,
        data=json.dumps(data).encode() if data else None,
        headers={"Content-Type":"application/json", "Authorization":"Bearer "+_token})
    with _opener.open(request, timeout=timeout) as response:
        return json.load(response)


def ask(prompt, boards, schema):
    global _idle
    content = []
    for board in boards:
        ok, buf = cv2.imencode(".jpg", board, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if not ok:
            raise ValueError("分镜图编码失败")
        url = "data:image/jpeg;base64,"+base64.b64encode(buf).decode("ascii")
        content.append({"type":"image_url", "image_url":{"url":url}})
    content.append({"type":"text","text":prompt})
    with _lock:
        if _idle:
            _idle.cancel()
        _start()
        try:
            data = {"messages":[{"role":"user","content":content}],
                    "temperature":.15, "seed":42, "max_tokens":1600,
                    "response_format":{"type":"json_schema","json_schema":{
                        "name":"editor", "strict":True, "schema":schema}}}
            result = _request("/v1/chat/completions", data, 180)
            return json.loads(result["choices"][0]["message"]["content"])
        finally:
            _idle = threading.Timer(120, stop)
            _idle.daemon = True
            _idle.start()


def sheet(path, rows, width=288):
    """Rows of (label, sample times). Preserve source aspect ratio and margins."""
    cap = cv2.VideoCapture(str(path))
    height = round(width*.60)
    columns = max(len(times) for _,times in rows)
    board = np.full((len(rows)*height, columns*width, 3), 16, np.uint8)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25
        last = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))-1
        for i,(label,times) in enumerate(rows):
            for j,t in enumerate(times):
                index = max(0, round(t*fps))
                cap.set(cv2.CAP_PROP_POS_FRAMES, min(last,index) if last>=0 else index)
                ok, frame = cap.read()
                if not ok:
                    raise ValueError("分镜取样失败")
                h,w = frame.shape[:2]
                scale = min((width-2)/w, (height-2)/h)
                tw,th = max(1,round(w*scale)),max(1,round(h*scale))
                x,y = j*width+(width-tw)//2, i*height+(height-th)//2
                board[y:y+th,x:x+tw] = cv2.resize(frame,(tw,th),interpolation=cv2.INTER_AREA)
                name = (label[j] if isinstance(label, list) else
                        str(label) if label is not None else f"{t:.1f}s")
                pos = (j*width+6,i*height+21)
                for color, line in [((0,0,0),4), ((0,235,255),1)]:
                    cv2.putText(board,name,pos,cv2.FONT_HERSHEY_SIMPLEX,.61,color,line,cv2.LINE_AA)
    finally:
        cap.release()
    return board
