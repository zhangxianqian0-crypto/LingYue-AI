import base64
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from config import Config
from models import aihubmix as hub
from models.image_client import ImageClient
from models.llm_client import LLM
from models.video_client import VideoClient
from models.vlm_client import VLM
from api.routers.configuration import check_aihubmix


@pytest.fixture
def simulated(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "CODE_DIR", str(tmp_path))
    monkeypatch.setattr(Config, "AIHUBMIX_API_KEY", "test-only")
    monkeypatch.setattr(hub.time, "sleep", lambda t: None)
    calls = []

    def fake(method, url, **kwargs):
        assert url.startswith(hub.HOST + "/")
        assert kwargs["headers"]["Authorization"] == "Bearer test-only"
        payload = kwargs["json"]
        calls.append((method, url, payload))
        r = Mock(ok=True, is_redirect=False)
        if url.endswith("models"):
            r.json.return_value = {"data": [{"id": "gpt-4.1-mini"}]}
        elif url.endswith("completions"):
            r.json.return_value = {"choices": [{"message": {"content": "一盏灯亮起"}}]}
        elif url.endswith("/generations"):
            buf = BytesIO()
            Image.new("RGB", (4, 4)).save(buf, format="PNG")
            r.json.return_value = {
                "status": "completed",
                "output": [{"b64_json": base64.b64encode(buf.getvalue()).decode()}],
            }
        elif url.endswith("/videos"):
            r.json.return_value = {"id": "task_mock", "status": "in_progress"}
        elif url.endswith("/task_mock"):
            r.json.return_value = {
                "status": "completed",
                "output": [{"content_url": url + "/content"}],
            }
        elif url.endswith("/content"):
            r.content = b"0000ftypisom"
        else:
            raise AssertionError(url)
        return r

    monkeypatch.setattr(hub.requests, "request", fake)
    return calls


def test_relative_workflow_media(monkeypatch, tmp_path):
    root = tmp_path / "code"
    monkeypatch.setattr(Config, "CODE_DIR", str(root))
    monkeypatch.setattr(Config, "TEMP_DIR", str(tmp_path / "temp"))
    frame = root / "result/image/frame.png"
    frame.parent.mkdir(parents=True)
    frame.write_bytes(b"frame")
    assert hub._media("code/result/image/frame.png") == hub._media(str(frame))
    assert hub._media("result/image/frame.png") == hub._media(str(frame))
    (tmp_path / "private.png").write_bytes(b"private")
    with pytest.raises(ValueError):
        hub._media("code/../private.png")


def test_text_and_vision(simulated, tmp_path):
    assert LLM().query("场景", model=Config.LLM_MODEL) == "一盏灯亮起"
    p = tmp_path / "image.png"
    p.write_bytes(b"test")
    assert VLM().query("看图", [str(p)], model=Config.VLM_MODEL) == "一盏灯亮起"
    assert simulated[-1][2]["messages"][0]["content"][1]["image_url"]["url"].startswith(
        "data:image/png"
    )
    assert all(body["model"] == "gpt-4.1-mini" for _, _, body in simulated)


def test_image_and_edit(simulated, tmp_path):
    c = ImageClient()
    paths = c.generate_image("图", model=Config.IMAGE_T2I_MODEL, save_dir=str(tmp_path))
    c.generate_image(
        "改图", image_paths=paths, model=Config.IMAGE_IT2I_MODEL, save_dir=str(tmp_path)
    )
    assert simulated[-1][2]["images"][0].startswith("data:image/png")
    assert simulated[0][2]["model"] == "qwen-image-2.0"


@pytest.mark.parametrize("mode", ["first", "last", "ref", "voice", "transfer"])
def test_video(simulated, tmp_path, mode):
    def media(name):
        path = tmp_path / name
        path.write_bytes(b"test")
        return str(path)

    first = media("first.png")
    options = {}
    model = Config.VIDEO_FIRST_FRAME_MODEL
    if mode == "last":
        options["last_image_path"] = media("last.png")
    if mode in ("ref", "voice"):
        model = Config.VIDEO_REFERENCE_MODEL
        options["reference_image_paths"] = [first]
        if mode == "voice":
            options["reference_audio_path"] = media("voice.mp3")
    if mode == "transfer":
        model = "ahm-wan2.7-videoedit"
        options.update(first_clip_path=media("clip.mp4"), reference_image_path=first)
    target = tmp_path / "result.mp4"
    VideoClient().generate_video("test", first, str(target), model=model, **options)
    assert target.exists()
    assert [item[0] for item in simulated] == ["POST", "GET", "GET"]
    body = simulated[0][2]
    assert body["model"] == model.removeprefix("ahm-")
    if mode in ("first", "last"):
        assert len(body["frame_images"]) == (2 if mode == "last" else 1)
    else:
        assert len(body["input_references"]) == (1 if mode == "ref" else 2)


def test_config_and_catalog(simulated, monkeypatch):
    assert check_aihubmix()["models"][0]["listed"]
    assert all(c[0] == "GET" for c in simulated)
    monkeypatch.setattr(Config, "AIHUBMIX_API_KEY", "")
    with pytest.raises(ValueError, match="密钥"):
        hub.chat(Config.LLM_MODEL, "test")
    assert len(simulated) == 1


def test_reject_external_content_url(simulated):
    with pytest.raises(ValueError):
        hub._result(
            "images",
            {
                "status": "completed",
                "output": [{"content_url": "https://invalid.example/ai/v1/images/1"}],
            },
        )
    assert not simulated
