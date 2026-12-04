# -*- coding: utf-8 -*-
"""imgio.py - 共享的贴图 alpha 检测 / 剥离与纯标准库 PNG / TGA 编解码工具。

由 formats/vrmio.py 与各前置转换器（fbx2pmx / uemodel2pmx / psk2pmx）共同调用，
避免在多个转换器里重复维护 PNG/TGA 解码或跨转换器互相调用私有函数。

优先使用 Pillow（C 解码更快、支持格式更全）；未安装 Pillow 时回退到纯标准库
PNG / TGA 实现。
"""
import io
import shutil
import struct
import zlib

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def png_chunk(typ, data):
    """封装一个 PNG chunk（长度 + 类型 + 负载 + CRC32）。"""
    return (struct.pack(">I", len(data)) + typ + data
            + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))


def png_unfilter(ftype, line, prev, bpp):
    """原地还原一条 PNG 扫描线的行滤波（支持 filter type 0..4，8 位）。"""
    if ftype == 0:
        return
    n = len(line)
    if ftype == 1:
        for i in range(bpp, n):
            line[i] = (line[i] + line[i - bpp]) & 0xFF
    elif ftype == 2:
        for i in range(n):
            line[i] = (line[i] + prev[i]) & 0xFF
    elif ftype == 3:
        for i in range(n):
            a = line[i - bpp] if i >= bpp else 0
            line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
    elif ftype == 4:
        for i in range(n):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
            pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
            line[i] = (line[i] + pr) & 0xFF


def _parse_png(data, keep_other=False):
    """解析 8 位、非隔行 PNG（color_type 0/2/3/4/6）。
    返回 (width, height, color_type, raw_pixels, plte, trns, other) 或 None。
    """
    if not data or data[:8] != PNG_MAGIC:
        return None
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    idat = bytearray()
    plte = trns = None
    other = []
    n = len(data)
    while pos + 8 <= n:
        ln, typ = struct.unpack_from(">I4s", data, pos)
        cdata = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR" and len(cdata) >= 13:
            width, height, bit_depth, color_type, _c, _f, interlace = (
                struct.unpack(">IIBBBBB", cdata[:13]))
        elif typ == b"IDAT":
            idat += cdata
        elif typ == b"PLTE":
            plte = cdata
        elif typ == b"tRNS":
            trns = cdata
        elif typ == b"IEND":
            break
        elif keep_other:
            other.append((typ, cdata))
        pos += 12 + ln
    if (not width or not height or interlace or bit_depth != 8
            or color_type not in (0, 2, 3, 4, 6)):
        return None
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    ch_in = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    stride = width * ch_in
    if len(raw) < height * (stride + 1):
        return None
    prev = bytearray(stride)
    out = bytearray(height * stride)
    p = 0
    for y in range(height):
        ftype = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        png_unfilter(ftype, line, prev, ch_in)
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return width, height, color_type, out, plte, trns, other


def decode_png_rgba_bytes(data):
    """纯标准库 PNG 字节解码 → (width, height, RGBA bytes)，失败返回 None。"""
    parsed = _parse_png(data)
    if parsed is None:
        return None
    width, height, ct, pix, plte, trns, _ = parsed
    npix = width * height
    if ct == 6:
        return width, height, bytes(pix)
    out = bytearray(npix * 4)
    if ct == 2:
        out[0::4] = pix[0::3]
        out[1::4] = pix[1::3]
        out[2::4] = pix[2::3]
        out[3::4] = b"\xff" * npix
    elif ct == 4:
        g = pix[0::2]
        out[0::4] = g
        out[1::4] = g
        out[2::4] = g
        out[3::4] = pix[1::2]
    elif ct == 0:
        out[0::4] = pix
        out[1::4] = pix
        out[2::4] = pix
        out[3::4] = b"\xff" * npix
    else:                                           # 3 = palette
        if plte is None:
            return None
        n_pal = len(plte) // 3
        for i, pi in enumerate(pix):
            base = i * 4
            if pi < n_pal:
                o = pi * 3
                out[base] = plte[o]
                out[base + 1] = plte[o + 1]
                out[base + 2] = plte[o + 2]
            out[base + 3] = trns[pi] if (trns and pi < len(trns)) else 255
    return width, height, bytes(out)


def decode_png_rgba(src):
    """纯标准库 PNG 文件解码 → (width, height, RGBA bytes)，失败返回 None。"""
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError:
        return None
    return decode_png_rgba_bytes(data)


def png_alpha_stats_image(im):
    """已经用 Pillow 打开的图像 → (总像素数, 透明像素数 a<250, 半透明像素数 10<a<245) 或 None。

    FBX 转换判断透明时已经解过一遍贴图，用它算好交给后面的 PMX → VRM，不用再解一遍。
    """
    if im.mode in ("RGBA", "LA", "PA"):
        a = im.getchannel("A")
    elif im.mode == "P" and "transparency" in im.info:
        a = im.convert("RGBA").getchannel("A")
    else:
        return None                                # 没有 alpha（tRNS 色键和纯 Python 版一样忽略）
    h = a.histogram()
    return (sum(h), sum(h[:250]), sum(h[11:245]))


def load_alpha(src):
    """→ ((宽, 高, alpha), png)：alpha 是每像素 1 字节的 alpha 通道（没有 alpha 通道的图为
    None = 全不透明），拿不到位图时整个三元组为 None；png 是用同一次解码算好的
    png_alpha_stats 结果（只有 PNG 能这样算），算不了为 NotImplemented。

    只取 alpha 通道：4K 贴图的 RGBA 有 64 MB，alpha 只有 16 MB（几张图会同时解）。
    """
    try:
        from PIL import Image
    except ImportError:
        got = decode_png_rgba(src)
        return (got and (got[0], got[1], bytes(got[2][3::4]))), NotImplemented
    try:
        with Image.open(src) as im:
            if im.mode in ("RGBA", "LA", "PA"):
                alpha = im.getchannel("A").tobytes()
            elif "transparency" in im.info:
                alpha = im.convert("RGBA").getchannel("A").tobytes()
            else:
                alpha = None                        # 转成 RGBA 后 alpha 全是 255
            got = (im.size[0], im.size[1], alpha)
            png = NotImplemented
            if im.format == "PNG":
                try:
                    png = png_alpha_stats_image(im)
                except Exception:  # noqa: BLE001  交给 PMX → VRM 自己再解
                    pass
    except Exception:  # noqa: BLE001
        return None, NotImplemented
    return got, png


def _strip_png_alpha_bytes(data):
    """纯标准库 PNG 字节去 alpha → 新的不透明 PNG 字节；原图已不透明或无法处理时返回 None。"""
    if not data or data[:8] != PNG_MAGIC:
        return None
    parsed = _parse_png(data, keep_other=True)
    if parsed is None:
        return None
    width, height, ct, pix, plte, _trns, other = parsed
    npix = width * height
    if ct == 6:
        new_ct, ch_out = 2, 3
        new = bytearray(npix * 3)
        new[0::3] = pix[0::4]
        new[1::3] = pix[1::4]
        new[2::3] = pix[2::4]
    elif ct == 4:
        new_ct, ch_out = 0, 1
        new = pix[0::2]
    elif ct == 3:
        if plte is None:
            return None
        new_ct, ch_out = 2, 3
        n_pal = len(plte) // 3
        new = bytearray(npix * 3)
        for i, pi in enumerate(pix):
            if pi < n_pal:
                o = pi * 3
                b = i * 3
                new[b] = plte[o]
                new[b + 1] = plte[o + 1]
                new[b + 2] = plte[o + 2]
    else:                                           # 0 或 2：本来就是不透明的
        return None
    nstride = width * ch_out
    new_raw = bytearray(height * (nstride + 1))
    for y in range(height):
        dst_off = y * (nstride + 1)
        new_raw[dst_off] = 0
        new_raw[dst_off + 1:dst_off + 1 + nstride] = new[y * nstride:(y + 1) * nstride]
    comp = zlib.compress(bytes(new_raw), 9)
    buf = bytearray(PNG_MAGIC)
    buf += png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, new_ct, 0, 0, 0))
    for typ, cdata in other:
        buf += png_chunk(typ, cdata)
    buf += png_chunk(b"IDAT", comp)
    buf += png_chunk(b"IEND", b"")
    return bytes(buf)


def _strip_png_alpha(src, dst):
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError:
        return False
    if data[:8] != PNG_MAGIC:
        return False
    out = _strip_png_alpha_bytes(data)
    if out is None:
        try:
            shutil.copyfile(src, dst)
        except OSError:
            return False
        return "no_alpha"
    try:
        with open(dst, "wb") as f:
            f.write(out)
    except OSError:
        return False
    return "stripped"


def _tga_decode_rle(pix, width, height, depth):
    bpp = depth // 8
    out = bytearray()
    want = width * height * bpp
    i, n = 0, len(pix)
    while len(out) < want and i < n:
        h = pix[i]
        i += 1
        run = (h & 0x7F) + 1
        if h & 0x80:
            chunk = pix[i:i + bpp]
            i += bpp
            out += chunk * run
        else:
            ln = run * bpp
            out += pix[i:i + ln]
            i += ln
    return out


def _strip_tga_alpha(src, dst):
    try:
        with open(src, "rb") as f:
            data = f.read()
    except OSError:
        return False
    if len(data) < 18:
        return False
    id_len = data[0]
    cmap_type = data[1]
    img_type = data[2]
    if img_type not in (1, 2, 3, 9, 10, 11) or data[16] not in (16, 24, 32):
        try:
            shutil.copyfile(src, dst)
        except OSError:
            return False
        return "no_alpha"
    width, height = struct.unpack("<HH", data[12:16])
    depth = data[16]
    desc = data[17]
    if width <= 0 or height <= 0 or width > 8192 or height > 8192:
        try:
            shutil.copyfile(src, dst)
        except OSError:
            return False
        return "no_alpha"
    cmap_len = struct.unpack("<H", data[3:5])[0]
    cmap_entry = data[7]
    off = 18 + id_len
    if cmap_type:
        off += cmap_len * (cmap_entry // 8)
    pix = bytearray(data[off:])
    if img_type in (9, 10, 11):
        pix = _tga_decode_rle(pix, width, height, depth)
    bpp_in = depth // 8
    n = width * height
    need = n * bpp_in
    if len(pix) < need:
        pix.extend(bytes(need - len(pix)))
    had_alpha = depth in (16, 32)
    if depth == 32:
        out = bytearray(n * 3)
        out[0::3] = pix[0:need:4]
        out[1::3] = pix[1:need:4]
        out[2::3] = pix[2:need:4]
    elif depth == 24:
        out = pix[:need]
    else:                                           # 16-bit 1555/555 → 去掉 alpha 位，扩到 8-bit BGR
        out = bytearray(n * 3)
        for i in range(n):
            base = i * 2
            v = pix[base] | (pix[base + 1] << 8)
            r = (((v >> 10) & 0x1F) * 255 + 15) // 31
            g = (((v >> 5) & 0x1F) * 255 + 15) // 31
            b = ((v & 0x1F) * 255 + 15) // 31
            o = i * 3
            out[o] = b
            out[o + 1] = g
            out[o + 2] = r
    hdr = bytearray(18)
    hdr[2] = 2                                      # uncompressed truecolour
    hdr[12:16] = struct.pack("<HH", width, height)
    hdr[16] = 24
    hdr[17] = desc                                  # 保留上下原点标记位
    try:
        with open(dst, "wb") as f:
            f.write(bytes(hdr))
            f.write(bytes(out))
    except OSError:
        return False
    return "stripped" if had_alpha else "no_alpha"


def strip_alpha_pure(src, dst):
    """纯标准库去 alpha（支持 MMD 常用的 PNG 和 TGA）。"""
    try:
        with open(src, "rb") as f:
            head = f.read(18)
    except OSError:
        return False
    if head[:8] == PNG_MAGIC:
        return _strip_png_alpha(src, dst)
    if (len(head) >= 18 and head[2] in (1, 2, 3, 9, 10, 11)
            and head[16] in (16, 24, 32)):
        return _strip_tga_alpha(src, dst)
    try:
        shutil.copyfile(src, dst)
        return "no_alpha"
    except OSError:
        return False


def strip_alpha(src, dst):
    """去掉贴图的透明通道写出到 dst。

    返回：
      "stripped"  - 原图含 alpha，已写成不透明 RGB
      "no_alpha"  - 原图无 alpha（原样拷贝）
      False       - 解码 / 写入失败，由调用方决定是否回退原样拷贝
    """
    try:
        from PIL import Image
        with Image.open(src) as im:
            has_alpha = (im.mode in ("RGBA", "LA", "PA")
                         or (im.mode == "P" and "transparency" in im.info))
            if has_alpha:
                im.convert("RGB").save(dst)
                return "stripped"
        shutil.copyfile(src, dst)
        return "no_alpha"
    except ImportError:
        pass
    except Exception:  # noqa: BLE001
        return False
    return strip_alpha_pure(src, dst)


def strip_alpha_bytes(data, mime):
    """在内存中去掉图像字节的 alpha 通道 → (新字节, mime)。

    供 VRM 内存直通路径处理判定为不透明的贴图，避免落盘写临时 _noalpha 文件；
    原图本来不透明或无法处理时原样返回。
    """
    if not data or mime == "image/jpeg":
        return data, mime
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            has_alpha = (im.mode in ("RGBA", "LA", "PA")
                         or (im.mode == "P" and "transparency" in im.info))
            if not has_alpha:
                return data, mime
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "PNG")
            return buf.getvalue(), "image/png"
    except ImportError:
        pass
    except Exception:  # noqa: BLE001
        return data, mime
    if data[:8] == PNG_MAGIC:
        out = _strip_png_alpha_bytes(data)
        if out is not None:
            return out, "image/png"
    return data, mime


def copy_texture(src, dst, remove_alpha=False):
    """拷贝贴图到 dst；remove_alpha=True 时尝试写成不透明 RGB，失败时回退原样拷贝。"""
    if remove_alpha:
        try:
            r = strip_alpha(src, dst)
            if r:
                return r
        except Exception:  # noqa: BLE001
            pass
    shutil.copyfile(src, dst)
    return "copied"
