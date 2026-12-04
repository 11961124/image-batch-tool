"""Batch image compression. No GUI dependency; safe to test independently."""
from __future__ import annotations

import io
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps, UnidentifiedImageError

EXTENSIONS = {".png", ".jpg", ".jpeg"}
FIELDS = ["source", "output", "status", "reason", "format", "output_format", "before_bytes", "after_bytes", "before_size", "after_size"]


@dataclass(frozen=True)
class Options:
    source: Path
    target_bytes: int = 1_000_000
    output: Path | None = None
    overwrite: bool = False
    size_mode: str = "original"  # original, dimensions, longest, percent
    width: int = 0
    height: int = 0
    longest: int = 0
    percent: float = 100.0
    fit: str = "pad"  # pad or crop for conflicting dimensions
    allow_png_to_jpg: bool = False
    allow_quantize: bool = False
    quality_priority: bool = True
    output_format: str = "original"  # original, JPEG, PNG
    selected_files: tuple[Path, ...] = ()


def validate_options(o: Options) -> None:
    if not o.source.is_dir():
        raise ValueError("源文件夹不存在")
    if o.selected_files:
        if any(not path.is_file() or path.suffix.lower() not in EXTENSIONS for path in o.selected_files):
            raise ValueError("所选图片不存在或格式不受支持")
        if any(path.parent.resolve() != o.source.resolve() for path in o.selected_files):
            raise ValueError("多选图片需位于同一文件夹")
    if o.target_bytes < 1:
        raise ValueError("目标大小必须大于 0")
    if o.output_format not in {"original", "JPEG", "PNG"}:
        raise ValueError("输出格式无效")
    if o.overwrite and (o.output_format != "original" or o.allow_png_to_jpg):
        raise ValueError("格式转换不能覆盖原图，请输出到指定文件夹")
    if o.output_format == "JPEG" and not o.quality_priority:
        raise ValueError("统一输出 JPG 需要画质优先模式；JPG 编码属于有损操作")
    if o.size_mode not in {"original", "dimensions", "longest", "percent"}:
        raise ValueError("尺寸方式无效")
    if o.fit not in {"pad", "crop"}:
        raise ValueError("适配方式无效")
    if o.size_mode == "dimensions" and (o.width < 0 or o.height < 0 or not (o.width or o.height)):
        raise ValueError("请填写有效的宽度或高度")
    if o.size_mode == "longest" and o.longest < 1:
        raise ValueError("最长边必须大于 0")
    if o.size_mode == "percent" and o.percent <= 0:
        raise ValueError("缩放百分比必须大于 0")
    if not o.overwrite and o.output is None:
        raise ValueError("请选择输出文件夹")
    if not o.overwrite and not o.selected_files and o.output.resolve() == o.source.resolve():
        raise ValueError("输出文件夹不能与源文件夹相同")


def scan(o: Options) -> list[Path]:
    if o.selected_files:
        return sorted(set(o.selected_files), key=lambda p: str(p).lower())
    excluded = set()
    if o.output:
        excluded.add(o.output.resolve())
    files = []
    for root, dirs, names in os.walk(o.source, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink() and (Path(root) / d).resolve() not in excluded]
        for name in names:
            path = Path(root) / name
            if path.suffix.lower() in EXTENSIONS and not path.is_symlink():
                files.append(path)
    return sorted(files, key=lambda p: str(p).lower())


def target_size(size: tuple[int, int], o: Options) -> tuple[int, int]:
    w, h = size
    if o.size_mode == "original":
        return size
    if o.size_mode == "percent":
        factor = o.percent / 100
        return max(1, round(w * factor)), max(1, round(h * factor))
    if o.size_mode == "longest":
        factor = o.longest / max(w, h)
        return max(1, round(w * factor)), max(1, round(h * factor))
    if o.width and o.height:
        return o.width, o.height
    factor = (o.width / w) if o.width else (o.height / h)
    return max(1, round(w * factor)), max(1, round(h * factor))


def resize(image: Image.Image, size: tuple[int, int], fit: str) -> Image.Image:
    if image.size == size:
        return image
    w, h = image.size
    tw, th = size
    if abs(w / h - tw / th) < 1 / max(w, h, tw, th):
        return image.resize(size, Image.Resampling.LANCZOS)
    if fit == "crop":
        return ImageOps.fit(image, size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    fitted = ImageOps.contain(image, size, method=Image.Resampling.LANCZOS)
    background = (0, 0, 0, 0) if "A" in fitted.getbands() or "transparency" in fitted.info else (255, 255, 255)
    canvas = Image.new("RGBA" if len(background) == 4 else "RGB", size, background)
    if fitted.mode not in {"RGBA", "RGB"}:
        fitted = fitted.convert(canvas.mode)
    canvas.paste(fitted, ((tw - fitted.width) // 2, (th - fitted.height) // 2), fitted if fitted.mode == "RGBA" else None)
    return canvas


def _metadata(image: Image.Image) -> dict:
    meta = {}
    if image.info.get("icc_profile"):
        meta["icc_profile"] = image.info["icc_profile"]
    exif = image.getexif()
    if exif:
        exif.pop(274, None)  # pixels have been transposed
        meta["exif"] = exif.tobytes()
    return meta


def _encode(image: Image.Image, fmt: str, **kwargs) -> bytes:
    stream = io.BytesIO()
    image.save(stream, format=fmt, **kwargs)
    return stream.getvalue()


def _opaque(image: Image.Image) -> bool:
    if image.mode == "P" and "transparency" not in image.info:
        return True
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        return image.convert("RGBA").getchannel("A").getextrema()[0] == 255
    return True


def _jpeg_best(image: Image.Image, limit: int, meta: dict, quality_priority: bool) -> bytes | None:
    rgb = image.convert("RGB")
    best = None
    # Preserve chroma where possible. The second pass trades chroma detail for a higher luma quality.
    for subsampling in ((0, 2) if quality_priority else (2, 0)):
        low, high = 1, 95
        candidate = None
        while low <= high:
            quality = (low + high) // 2
            data = _encode(rgb, "JPEG", quality=quality, subsampling=subsampling, optimize=True, **meta)
            if len(data) <= limit:
                candidate = data
                low = quality + 1
            else:
                high = quality - 1
        if candidate is not None:
            best = candidate
            break
    return best


def _png_best(image: Image.Image, limit: int, meta: dict, quantize: bool) -> bytes | None:
    data = _encode(image, "PNG", optimize=True, compress_level=9, **meta)
    if len(data) <= limit:
        return data
    if not quantize:
        return None
    rgba = image.convert("RGBA") if not _opaque(image) else image.convert("RGB")
    method = Image.Quantize.FASTOCTREE if rgba.mode == "RGBA" else Image.Quantize.MEDIANCUT
    for colors in (256, 128, 64, 32, 16, 8, 4, 2):
        pal = rgba.quantize(colors=colors, method=method, dither=Image.Dither.NONE)
        data = _encode(pal, "PNG", optimize=True, compress_level=9, **meta)
        if len(data) <= limit:
            return data
    return None


def _check(data: bytes, fmt: str, size: tuple[int, int], limit: int) -> None:
    if len(data) > limit:
        raise ValueError("输出超过目标字节数")
    with Image.open(io.BytesIO(data)) as probe:
        probe.load()
        if probe.format != fmt or probe.size != size:
            raise ValueError("输出格式或尺寸校验失败")


def _atomic_write(path: Path, data: bytes, overwrite: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".compress-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(tmp, path)
        else:
            os.rename(tmp, path)  # Windows: fails if another process created this name
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_unique(path: Path, data: bytes) -> tuple[Path, bool]:
    for number in range(10_000):
        suffix = "" if number == 0 else "修改" + (str(number) if number > 1 else "")
        candidate = path.with_name(path.stem + suffix + path.suffix)
        if candidate.exists():
            continue
        try:
            _atomic_write(candidate, data)
            return candidate, number > 0
        except FileExistsError:
            continue
    raise FileExistsError("同名文件过多，无法分配新的输出文件名")


def process_one(path: Path, o: Options, backup_root: Path | None = None) -> dict:
    before = path.stat().st_size
    row = dict.fromkeys(FIELDS, "")
    row.update(source=str(path), before_bytes=before)
    try:
        with Image.open(path) as src:
            if src.format not in {"PNG", "JPEG"}:
                raise ValueError("文件内容不是 PNG 或 JPEG")
            fmt = src.format
            raw_size = src.size
            orientation = src.getexif().get(274, 1)
            src.load()
            image = ImageOps.exif_transpose(src)
            meta = _metadata(image)
            size = target_size(image.size, o)
            final_fmt = fmt if o.output_format == "original" else o.output_format
            extension_changed = o.output_format != "original" and path.suffix != (".jpg" if final_fmt == "JPEG" else ".png")
            row.update(format=fmt, output_format=final_fmt, before_size=f"{raw_size[0]}x{raw_size[1]}", after_size=f"{size[0]}x{size[1]}")
            unchanged = before <= o.target_bytes and size == image.size and orientation == 1 and final_fmt == fmt
            data = path.read_bytes() if unchanged else None
            reason = ("已达标，仅调整扩展名" if extension_changed else "已达标，原样复制") if unchanged else ""
            if data is None:
                image = resize(image, size, o.fit)
                if final_fmt == "JPEG":
                    if not _opaque(image):
                        raise ValueError("图片含透明像素，不能直接输出 JPG；请选 PNG")
                    if not o.quality_priority:
                        raise ValueError("无损优先模式不重编码 JPG；请改用画质优先模式")
                    data = _jpeg_best(image, o.target_bytes, meta, True)
                    if fmt != "JPEG":
                        reason = "已转换为 JPG"
                else:
                    data = _png_best(image, o.target_bytes, meta, o.allow_quantize and o.quality_priority)
                    if fmt != "PNG":
                        reason = "已转换为 PNG"
                    if data is None and o.output_format == "original" and o.allow_png_to_jpg and o.quality_priority and _opaque(image):
                        data = _jpeg_best(image, o.target_bytes, meta, True)
                        if data is not None:
                            final_fmt = "JPEG"
                            row["output_format"] = final_fmt
                            reason = "非透明 PNG 已转 JPG"
                if data is None:
                    raise ValueError("在当前尺寸、格式和画质选项下无法达到目标大小")
            _check(data, final_fmt, raw_size if unchanged else size, o.target_bytes)
            relative = path.relative_to(o.source)
            if final_fmt != fmt or extension_changed:
                relative = relative.with_suffix(".jpg" if final_fmt == "JPEG" else ".png")
            destination = path if o.overwrite else o.output / relative
            renamed = False
            if unchanged and destination == path:
                row.update(output=str(path), after_bytes=before, status="跳过", reason="已达标且尺寸无需修改")
                return row
            if o.overwrite:
                if unchanged:
                    row.update(output=str(path), after_bytes=before, status="跳过", reason="已达标且尺寸无需修改")
                    return row
                assert backup_root is not None
                backup = backup_root / path.relative_to(o.source)
                backup.parent.mkdir(parents=True, exist_ok=True)
                if backup.exists():
                    raise FileExistsError("备份文件已存在，停止覆盖")
                shutil.copy2(path, backup)
                try:
                    _atomic_write(path, data, overwrite=True)
                except Exception:
                    shutil.copy2(backup, path)
                    raise
                destination = path
            else:
                destination, renamed = _write_unique(destination, data)
                if renamed:
                    reason = (reason + "；" if reason else "") + "输出重名，已在文件名后加‘修改’"
            try:
                with Image.open(destination) as verify:
                    verify.load()
                    if verify.format != final_fmt or verify.size != (raw_size if unchanged else size) or destination.stat().st_size > o.target_bytes:
                        raise ValueError("磁盘文件验证失败")
            except Exception:
                if o.overwrite:
                    shutil.copy2(backup, path)
                else:
                    destination.unlink(missing_ok=True)
                raise
            row.update(output=str(destination), after_bytes=destination.stat().st_size,
                       status="跳过" if unchanged and not extension_changed and not renamed else "成功", reason=reason)
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        row.update(status="失败", reason=str(exc))
    return row


def run(o: Options, progress: Callable[[int, int, dict], None] | None = None,
        cancelled: Callable[[], bool] | None = None) -> tuple[list[dict], Path | None]:
    validate_options(o)
    paths = scan(o)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_root = o.source.parent / f"{o.source.name}_备份_{stamp}" if o.overwrite else None
    rows = []
    for index, path in enumerate(paths, 1):
        if cancelled and cancelled():
            break
        row = process_one(path, o, backup_root)
        rows.append(row)
        if progress:
            progress(index, len(paths), row)
    return rows, backup_root if backup_root and backup_root.exists() else None
