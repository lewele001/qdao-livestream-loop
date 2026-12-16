import os
import re
import json
import subprocess
import tempfile
from pathlib import Path
from flask import Flask, request, jsonify, send_file, render_template_string
import requests

app = Flask(__name__)

# ==================== 配置 ====================
DOWNLOAD_DIR = Path("./downloads")
DOWNLOAD_DIR.mkdir(exist_ok=True)
FFMPEG_PATH = "ffmpeg"  # 如内置ffmpeg可改为绝对路径
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.bilibili.com/",
}


# ==================== 核心工具函数 ====================
def get_file_size(url: str) -> int:
    """通过 Range 请求获取文件完整大小"""
    resp = requests.head(url, headers={**HEADERS, "Range": "bytes=0-0"}, timeout=10)
    cr = resp.headers.get("Content-Range", "")
    if "/" in cr:
        return int(cr.split("/")[-1])
    return int(resp.headers.get("Content-Length", 0))


def download_stream(url: str, save_path: Path) -> None:
    """下载单个流文件（视频/音频）"""
    resp = requests.get(url, headers=HEADERS, stream=True, timeout=30)
    resp.raise_for_status()
    with open(save_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=1024 * 256):
            f.write(chunk)


def merge_av(video_path: Path, audio_path: Path, output_path: Path) -> bool:
    """调用 ffmpeg 无损合并音视频"""
    cmd = [
        FFMPEG_PATH, "-y",
        "-i", str(video_path),
        "-i", str(audio_path),
        "-c:v", "copy", "-c:a", "copy",
        str(output_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    return result.returncode == 0


def parse_playinfo(html: str) -> dict | None:
    """从页面 HTML 中提取 window.__playinfo__ JSON"""
    match = re.search(r"window\.__playinfo__\s*=\s*(\{.*?\})\s*</script>", html, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


# ==================== 路由：视频解析与下载 ====================
@app.route("/parse", methods=["POST"])
def parse_video():
    url = request.json.get("url", "").strip()
    if not url:
        return jsonify({"code": -1, "msg": "缺少url参数"})

    try:
        # 1. 抓取页面
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        playinfo = parse_playinfo(resp.text)
        if not playinfo:
            return jsonify({"code": -1, "msg": "无法解析视频流信息"})

        dash = playinfo.get("data", {}).get("dash")
        if not dash:
            return jsonify({"code": -1, "msg": "未找到DASH流"})

        # 取最高画质视频和音频
        video_stream = sorted(dash.get("video", []), key=lambda x: x.get("bandwidth", 0))[-1]
        audio_stream = sorted(dash.get("audio", []), key=lambda x: x.get("bandwidth", 0))[-1]

        video_url = video_stream["baseUrl"]
        audio_url = audio_stream["baseUrl"]

        # 2. 获取文件大小
        video_size = get_file_size(video_url)
        audio_size = get_file_size(audio_url)

        # 3. 提取标题作为文件名
        title_match = re.search(r"<title>(.*?)_哔哩哔哩", resp.text)
        title = title_match.group(1) if title_match else "bilibili_video"
        safe_title = re.sub(r'[\\/*?:"<>|]', "_", title)

        # 4. 下载并合并
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            v_path = tmp / "video.m4s"
            a_path = tmp / "audio.m4s"
            out_path = DOWNLOAD_DIR / f"{safe_title}.mp4"

            download_stream(video_url, v_path)
            download_stream(audio_url, a_path)

            if not merge_av(v_path, a_path, out_path):
                return jsonify({"code": -1, "msg": "ffmpeg合并失败"})

        return jsonify({
            "code": 0,
            "msg": "下载成功",
            "data": {
                "filename": out_path.name,
                "video_size": video_size,
                "audio_size": audio_size,
            }
        })
    except Exception as e:
        return jsonify({"code": -1, "msg": str(e)})


# ==================== 路由：直播录制 ====================
@app.route("/live", methods=["POST"])
def record_live():
    live_url = request.json.get("url", "").strip()
    loop = request.json.get("loop", False)
    if not live_url:
        return jsonify({"code": -1, "msg": "缺少直播流url"})

    filename = f"live_{int(__import__('time').time())}.flv"
    out_path = DOWNLOAD_DIR / filename
    cmd = [FFMPEG_PATH, "-y"]
    if loop:
        cmd += ["-stream_loop", "-1"]
    cmd += ["-i", live_url, "-c", "copy", str(out_path)]

    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return jsonify({"code": 0, "msg": "录制已启动", "data": {"filename": filename}})
    except Exception as e:
        return jsonify({"code": -1, "msg": str(e)})


# ==================== 路由：文件下载 ====================
@app.route("/download/<filename>")
def download_file(filename):
    filepath = DOWNLOAD_DIR / filename
    if not filepath.exists():
        return jsonify({"code": -1, "msg": "文件不存在"}), 404
    return send_file(filepath, as_attachment=True)


# ==================== 简易前端页面 ====================
@app.route("/")
def index():
    return render_template_string("""
<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>B站下载器</title>
<style>
body{font-family:sans-serif;max-width:700px;margin:40px auto;padding:0 20px}
input,button{padding:8px 12px;margin:4px 0;width:100%;box-sizing:border-box}
button{cursor:pointer;background:#00a1d6;color:#fff;border:none;border-radius:4px}
#result{margin-top:16px;padding:12px;background:#f6f6f6;border-radius:4px;white-space:pre-wrap}
</style></head><body>
<h2>🎬 B站视频下载器 (Python版)</h2>
<label>视频链接：</label>
<input id="url" placeholder="https://www.bilibili.com/video/BV...">
<button onclick="doParse()">解析并下载</button>
<hr>
<label>直播流地址：</label>
<input id="liveUrl" placeholder="直播FLV流URL">
<label><input type="checkbox" id="loop"> 循环录制</label>
<button onclick="doLive()">开始录制</button>
<div id="result"></div>
<script>
async function doParse(){
  const r=document.getElementById('result');
  r.textContent='解析下载中...';
  const res=await fetch('/parse',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({url:document.getElementById('url').value})});
  const d=await res.json();
  r.textContent=JSON.stringify(d,null,2);
  if(d.code===0) r.textContent+=`\n📥 点击下载: /download/${d.data.filename}`;
}
async function doLive(){
  const r=document.getElementById('result');
  const res=await fetch('/live',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({url:document.getElementById('liveUrl').value,loop:document.getElementById('loop').checked})});
  r.textContent=JSON.stringify(await res.json(),null,2);
}
</script></body></html>
""")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=True)