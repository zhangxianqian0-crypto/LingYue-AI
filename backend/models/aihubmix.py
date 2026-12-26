"""AIHubMix adapters. Only the fixed gateway receives the key. Never replay billable POSTs."""

import base64
import io
import mimetypes
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image

from config import Config
from path_security import resolve_allowed_local_file

HOST = "https://aihubmix.com"


def _request(method, path, payload=None, binary=False):
    key = Config.AIHUBMIX_API_KEY.strip()
    if not key:
        raise ValueError("请在设置页填写 AIHubMix 密钥并保存。")
    url = urljoin(HOST, path)
    if urlsplit(url).netloc != "aihubmix.com" or urlsplit(url).scheme != "https":
        raise ValueError("AIHubMix 返回的文件地址无效。")
    try:
        response = requests.request(
            method,
            url,
            headers={"Authorization": f"Bearer {key}"},
            json=payload,
            timeout=(15, 360),
            allow_redirects=False,
        )
        if not response.ok or response.is_redirect:
            if response.status_code == 403 and "async_not_enabled" in response.text:
                raise RuntimeError("请先在 AIHubMix 账户开启异步任务，再生成视频。")
            detail = {
                400: "请检查模型、提示词和参考素材",
                401: "请在设置中检查密钥",
                402: "请检查平台余额",
                403: "请检查模型权限和异步任务开关",
                429: "请求过多或额度不足，请稍后再试",
            }.get(response.status_code, "请检查服务状态与模型可用性")
            raise RuntimeError(f"AIHubMix 请求失败（{response.status_code}），{detail}。")
        return response.content if binary else response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("AIHubMix 连接异常。请核对平台任务记录后再试，避免重复扣费。") from None


def _media(value, kind="image"):
    value = str(value)
    if value.startswith(("https://", "http://", f"data:{kind}/")):
        return value
    # Workflow agents store paths like code/result/image/..., relative to the backend.
    local = Path(value.removeprefix("file://"))
    roots = [Path(Config.CODE_DIR), Path(Config.TEMP_DIR)]
    for root in roots:
        if local.parts and local.parts[0] == root.name:
            local = root / local.relative_to(root.name)
            break
    path = Path(resolve_allowed_local_file(str(local), roots))
    mime = mimetypes.guess_type(path.name)[0] or ""
    if not mime.startswith(kind + "/") or path.stat().st_size > 50 * 1024 * 1024:
        raise ValueError("请使用格式正确、大小不超过 50 MB 的参考素材。")
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def chat(model, prompt, images=None):
    parts = [{"type": "text", "text": prompt}]
    for source in images or []:
        parts.append({"type": "image_url", "image_url": {"url": _media(source)}})
    response = _request(
        "POST",
        "/v1/chat/completions",
        {
            "model": model.removeprefix("ahm-"),
            "messages": [{"role": "user", "content": parts}],
            "max_tokens": 12000,
        },
    )
    choices = response.get("choices") or []
    result = choices[0].get("message", {}).get("content") if choices else None
    if not result or choices[0].get("finish_reason") == "length":
        raise RuntimeError("AIHubMix 未返回完整文本，请缩短内容或减少集数。")
    return result


def _result(kind, task):
    deadline = time.monotonic() + 1200
    while task.get("status") in ("queued", "pending", "in_progress", "processing", "running"):
        task_id = task.get("id", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", task_id):
            raise RuntimeError("AIHubMix 任务编号无效。")
        if time.monotonic() >= deadline:
            raise RuntimeError("等待生成超时，请先到 AIHubMix 查看任务记录。")
        time.sleep(4)
        task = _request("GET", f"/ai/v1/{kind}/{task_id}")
    if task.get("status") != "completed" or not task.get("output"):
        raise RuntimeError("AIHubMix 生成未完成，请到平台查看失败原因。")
    item = task["output"][0]
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"], validate=True)
    url = item.get("content_url")
    if not url or not urlsplit(url).path.startswith(f"/ai/v1/{kind}/"):
        raise RuntimeError("AIHubMix 没有返回可下载的媒体。")
    return _request("GET", url, binary=True)


def image(model, prompt, references, size, save_dir):
    w, h = map(int, size.replace("*", "x").split("x"))
    if min(w, h) < 1:
        raise ValueError("图片尺寸无效")
    scale = min(1.0, (4194304 / (w * h)) ** 0.5)
    body = {
        "model": model.removeprefix("ahm-"),
        "prompt": prompt,
        "size": f"{int(w * scale)}x{int(h * scale)}",
        "n": 1,
        "response_format": "b64_json",
    }
    if references:
        if len(references) > 3:
            raise ValueError("当前绘图模型单次最多接受 3 张参考图，请减少参考素材。")
        body["images"] = [_media(p) for p in references]
    data = _result("images", _request("POST", "/ai/v1/images/generations", body))
    path = Path(save_dir) / f"qy_{uuid.uuid4().hex}.png"
    with Image.open(io.BytesIO(data)) as img:
        img.save(path, format="PNG")
    return [str(path.resolve())]


def video(
    model,
    prompt,
    save_path,
    duration,
    resolution,
    ratio,
    first,
    last,
    images,
    clips,
    audio_path,
    generate_audio,
):
    model = model.removeprefix("ahm-")
    body = {
        "model": model,
        "prompt": prompt,
        "resolution": (resolution or "720p").lower(),
        "duration": min(max(2, duration), 10 if model.endswith("videoedit") else 15),
    }
    if generate_audio is not None and not model.endswith("videoedit"):
        body["generate_audio"] = bool(generate_audio)
    if model.endswith("-i2v"):
        if not first or clips or audio_path or images:
            raise ValueError("首帧模式需要起始图片，其他素材请使用参考模式。")
        body["frame_images"] = [
            {"frame_type": name, "image_url": {"url": _media(path)}}
            for name, path in (("first_frame", first), ("last_frame", last))
            if path
        ]
    else:
        if ratio not in ("16:9", "9:16", "1:1", "4:3", "3:4"):
            raise ValueError("参考模式不支持该画幅，请更换比例。")
        body["aspect_ratio"] = ratio
        refs = [("video", p) for p in clips]
        refs += [("image", p) for p in images or ([first] if first else [])]
        if audio_path:
            refs.append(("audio", audio_path))
        if not refs:
            raise ValueError("请先提供参考素材。")
        body["input_references"] = [
            {"type": kind + "_url", "url": _media(p, kind)} for kind, p in refs
        ]
    data = _result("videos", _request("POST", "/ai/v1/videos", body))
    if b"ftyp" not in data[:32]:
        raise RuntimeError("AIHubMix 未返回有效的 MP4 视频。")
    Path(save_path).parent.mkdir(parents=True, exist_ok=True)
    Path(save_path).write_bytes(data)
    return save_path
