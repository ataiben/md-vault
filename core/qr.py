"""Decode a locally selected screenshot. Never open URLs found in a QR code."""
from __future__ import annotations

import io
from pathlib import Path
from typing import Union

from core.totp import OTPAUTH_URI_RE, parse_totp_config


def decode_totp_image(source: Union[Path, bytes]) -> str:
    import zxingcpp
    from PIL import Image

    if (len(source) if isinstance(source, bytes) else source.stat().st_size) > 32 * 1024 * 1024:
        raise ValueError("图片超过 32 MB，请先裁剪至二维码区域")
    image_file = io.BytesIO(source) if isinstance(source, bytes) else source
    try:
        with Image.open(image_file, formats=("PNG", "JPEG", "WEBP", "BMP")) as image:
            if image.width * image.height > 40_000_000:
                raise ValueError("图片分辨率过大，请先裁剪至二维码区域")
            codes = zxingcpp.read_barcodes(image.convert("L"), formats=zxingcpp.BarcodeFormat.QRCode)
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取图片，请选择有效的 PNG、JPEG、WebP 或 BMP") from exc
    if not codes:
        raise ValueError("未找到二维码，请使用清晰完整的截图")
    if len(codes) != 1:
        raise ValueError("发现多个二维码，请裁剪后只保留一个")
    text = codes[0].text.strip()
    if not OTPAUTH_URI_RE.fullmatch(text):
        raise ValueError("仅支持标准的 otpauth://totp/ 动态码二维码")
    try:
        parse_totp_config(text)
    except ValueError as exc:
        raise ValueError("二维码中的动态码配置无效，请检查密钥、位数和周期") from exc
    return text
