"""Recover one failed cover without fetching the video again."""
from io import BytesIO
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from PIL import Image

from fetchers.youtube_tls import youtube_get

DOMAINS = ('ytimg.com', 'hdslb.com', 'douyinpic.com', 'douyincdn.com', 'xhscdn.com', 'twimg.com', 'sinaimg.cn')


def save_cover(url: str, directory: Path, headers: dict) -> Path:
    parts = urlsplit(url)
    host = parts.hostname or ''
    if (parts.scheme != 'https' or parts.username is not None or parts.port not in (None, 443)
            or not any(host == d or host.endswith('.' + d) for d in DOMAINS)):
        raise ValueError('该封面地址不支持独立重试，请重新解析作品。')
    data = bytearray()
    deadline = monotonic() + 25
    with youtube_get(url, headers=headers, stream=True, allow_redirects=False, timeout=(4, 8)) as response:
        if response.status_code != 200:
            raise ValueError(f'封面请求返回 HTTP {response.status_code}，请重新识别作品。')
        for chunk in response.iter_content(65536):
            if monotonic() > deadline or len(data) + len(chunk) > 8 * 1024 * 1024:
                raise ValueError('封面超过 8 MB 或下载超时。')
            data.extend(chunk)
    with Image.open(BytesIO(data), formats=['JPEG', 'PNG', 'WEBP']) as image:
        if image.width * image.height > 20_000_000 or getattr(image, 'is_animated', False):
            raise ValueError('仅支持 2000 万像素以内的静态封面。')
        image.load()
        extension = image.format.lower()
    dest = directory / f'cover_{uuid4().hex}.{extension}'
    with dest.open('xb') as out:
        try:
            out.write(data)
            out.flush()
        except OSError:
            dest.unlink(missing_ok=True)
            raise
    return dest
