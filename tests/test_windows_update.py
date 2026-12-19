import hashlib
from io import BytesIO

import pytest

from windows import desktop


def release(tag="V3.10.0"):
    name = f"PatentAgent-{tag}-win-x64.exe"
    return {"tag_name": tag, "assets": [{
        "name": name, "size": 4,
        "browser_download_url": f"https://github.com/{desktop.REPO}/releases/download/{tag}/{name}",
        "digest": "sha256:" + hashlib.sha256(b"good").hexdigest(),
    }]}


def test_stable_newer_only():
    assert desktop.candidate(release(), "3.9.9")[0] == "V3.10.0"
    assert desktop.candidate(release(), "3.10.0") is None
    assert desktop.candidate(release(), "4.0.0") is None
    assert desktop.candidate(dict(release(), prerelease=True), "3.0.0") is None


@pytest.mark.parametrize("changes", [{"digest": None}, {"browser_download_url": "https://example.org/a.exe"},
                                     {"name": "other.exe"}, {"size": -1}])
def test_reject_invalid_asset(changes):
    data = release()
    data["assets"][0].update(changes)
    with pytest.raises(ValueError):
        desktop.candidate(data, "3.0.0")


@pytest.mark.parametrize("content", [b"bad!", b"go", b"good!", b"good"])
def test_verified_download(tmp_path, monkeypatch, content):
    monkeypatch.setattr(desktop.urllib.request, "urlopen", lambda *a, **kw: BytesIO(content))
    update = desktop.candidate(release(), "3.0.0")
    if content == b"good":
        assert desktop.download(update, tmp_path, print).read_bytes() == content
    else:
        with pytest.raises(ValueError):
            desktop.download(update, tmp_path, print)
        assert not list(tmp_path.iterdir())
