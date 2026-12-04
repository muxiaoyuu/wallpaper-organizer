#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
壁纸整理工具 GUI 版（CustomTkinter 现代深色界面）
版本号由 VERSION_MAJOR / VERSION_MINOR 统一管理：大改升主版本，小改升次版本
========================
功能：
  1. 扫描 Wallpaper Engine 壁纸目录，按"软件内播放列表(文件夹)"分组，勾选多选
  2. 有 directories 的壁纸：把图片子文件夹改名后移动
  3. 无 directories 但有 scene.pkg 的壁纸：从 pkg 提取图片，命名 01.jpg/png 起，放入 标题-NP 文件夹
  4. 拖拽 scene.pkg 到功能区域：单独提取图片到 目标目录/包名/ 下
  5. 现代深色 UI（CustomTkinter + pywinstyles），大字体，全过程写日志

依赖：lz4 pillow texture2ddecoder customtkinter pywinstyles
"""

import os
import re
import sys
import json
import io
import hashlib
import shutil
import struct
import queue
import threading
import functools
import ctypes
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk

# ---- pkg 解码依赖（可选，用时才报）----
try:
    import lz4.block as _lz4
except ImportError:
    _lz4 = None
try:
    from PIL import Image as _Image
except ImportError:
    _Image = None

# 版本号：大改升主版本(1.0→2.0)，小改升次版本(2.1→2.2)
VERSION_MAJOR = 4
VERSION_MINOR = 0
VERSION = f"{VERSION_MAJOR}.{VERSION_MINOR}"
APP_TITLE = f"壁纸整理工具（wallpaper）  v{VERSION}"
IMG_EXT = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp', '.tif', '.tiff'}
BAD_CHARS = re.compile(r'[\\/:*?"<>|]')
MAGIC_PREFIX = b"PKGV00"

DEFAULT_WALLPAPER_DIR = r"D:\steam\steamapps\workshop\content\431960"
DEFAULT_DEST_DIR = r"D:\ye\good"
DEFAULT_WE_CONFIG = r"D:\steam\steamapps\common\wallpaper_engine\config.json"
LOG_NAME = "wallpaper_move_log.txt"
SETTINGS_NAME = "wallpaper_organizer_settings.json"   # 自动识别结果缓存
DONE_NAME = "wallpaper_done_records.json"             # 已整理记录

# 列表列宽（表头与数据行共用，保证严格对齐）
COL_SEL = 28
COL_TITLE = 480      # 壁纸名称加宽
COL_GROUP = 130
COL_ID = 110
COL_COUNT = 70
COL_SRC = 90


# ---------------- 路径自动识别 ----------------

def find_steam_roots():
    """找出所有可能的 Steam 安装根路径（注册表 + 常见盘符）。"""
    roots = []
    # 注册表
    try:
        import winreg
        for hive, path in [(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Valve\Steam"),
                           (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
                           (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam")]:
            try:
                with winreg.OpenKey(hive, path) as k:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            v, _ = winreg.QueryValueEx(k, name)
                            if v and os.path.isdir(v):
                                roots.append(v)
                        except FileNotFoundError:
                            pass
            except Exception:
                pass
    except Exception:
        pass
    # 常见路径
    for drive in "CDEFG":
        for p in (f"{drive}:\\Program Files (x86)\\Steam", f"{drive}:\\Steam", f"{drive}:\\steam"):
            if os.path.isdir(p) and p not in roots:
                roots.append(p)
    return roots


def auto_detect_paths():
    """自动探测 wallpaper 壁纸实际目录与 config.json，返回 (wall_dir, config_path)。"""
    best_wall, best_cfg = '', ''
    # 1) 从 Steam 根推导
    for root in find_steam_roots():
        wall = os.path.join(root, "steamapps", "workshop", "content", "431960")
        cfg = os.path.join(root, "steamapps", "common", "wallpaper_engine", "config.json")
        if os.path.isdir(wall) and not best_wall:
            best_wall = wall
        if os.path.isfile(cfg) and not best_cfg:
            best_cfg = cfg
    # 2) 无线索时：按常见路径逐个验证
    for p in (DEFAULT_WALLPAPER_DIR, r"C:\Program Files (x86)\Steam\steamapps\workshop\content\431960"):
        if os.path.isdir(p):
            best_wall = best_wall or p
            break
    for p in (DEFAULT_WE_CONFIG, r"C:\Program Files (x86)\Steam\steamapps\common\wallpaper_engine\config.json"):
        if os.path.isfile(p):
            best_cfg = best_cfg or p
            break
    # 3) 有壁纸目录但没 config：从壁纸目录反推 Steam 根再找 config
    if best_wall and not best_cfg:
        parts = best_wall.split(os.sep)
        if "steamapps" in parts:
            i = parts.index("steamapps")
            root = os.sep.join(parts[:i])
            cand = os.path.join(root, "steamapps", "common", "wallpaper_engine", "config.json")
            if os.path.isfile(cand):
                best_cfg = cand
    # 4) 有 config 但没壁纸目录：反推
    if best_cfg and not best_wall:
        parts = best_cfg.split(os.sep)
        if "steamapps" in parts:
            i = parts.index("steamapps")
            root = os.sep.join(parts[:i])
            cand = os.path.join(root, "steamapps", "workshop", "content", "431960")
            if os.path.isdir(cand):
                best_wall = cand
    wall = best_wall or DEFAULT_WALLPAPER_DIR
    cfg = best_cfg or DEFAULT_WE_CONFIG
    return norm_drive(wall), norm_drive(cfg)


def norm_drive(path):
    """把盘符字母规范为大写：d:\\... → D:\\..."""
    if not path:
        return path
    if len(path) >= 2 and path[1] == ':' and path[0].isalpha():
        return path[0].upper() + path[1:]
    return path


def load_settings():
    """读缓存的路径设置。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), SETTINGS_NAME)
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for k in ('wall_dir', 'config_path', 'dest_dir'):
                if k in data:
                    data[k] = norm_drive(data[k])
            return data
        except Exception:
            pass
    return {}


def save_settings(wall_dir, config_path, dest_dir):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), SETTINGS_NAME)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'wall_dir': wall_dir, 'config_path': config_path, 'dest_dir': dest_dir},
                      f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_done_records():
    """读已整理记录：{id: 整理后的文件夹名}。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), DONE_NAME)
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_done_records(records):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), DONE_NAME)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(records, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# 字体（与 WorkBuddy 对话框接近：微软雅黑 11pt）
FONT_FAMILY = "Microsoft YaHei UI"
FONT_SIZE = 11
FONT = (FONT_FAMILY, FONT_SIZE)
FONT_BOLD = (FONT_FAMILY, FONT_SIZE, "bold")
FONT_SMALL = (FONT_FAMILY, FONT_SIZE - 1)


# ---------------- 通用工具 ----------------

def clean_title(title: str, fallback: str) -> str:
    """清洗命名：去广告/尺寸/P数；所有符号（含空格标点）替换为 -；
    多个 - 合并为一个；只保留 文字-文字 形式（末尾 -张数P 由整理流程追加）。"""
    def _clean(t):
        if not t:
            return ''
        s = re.sub(r'\[[^\]]*\]', '', t)
        s = re.sub(r'节选\s*\d+\s*[Pp]\s*\d*\s*[Vv]?', '', s)
        s = re.sub(r'\d+\s*[Pp]\s*\d*\s*[Vv]?', '', s)
        s = re.sub(r'\d+(\.\d+)?\s*(MB|GB|M|G)\b', '', s, flags=re.I)
        # 只保留字母/数字/中日韩文字，其它（空格、标点、符号、emoji）一律换成 -
        s = re.sub(r'[^0-9A-Za-z\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]', '-', s)
        s = re.sub(r'-{2,}', '-', s)     # 多个 - 合并为一个
        return s.strip('-')             # 去掉首尾 -
    result = _clean(title)
    if result:
        return result
    result = _clean(fallback)
    return result or fallback


def count_images(folder: str) -> int:
    n = 0
    for _, _, files in os.walk(folder):
        for f in files:
            if os.path.splitext(f)[1].lower() in IMG_EXT:
                n += 1
    return n


def smart_decode(raw: bytes) -> str:
    """自适应解码中日英韩：UTF-8 优先，否则按语言特征选 cp932(日)/euc-kr(韩)/gb18030(中)。"""
    if isinstance(raw, str):
        return raw
    # UTF-8 系优先（Wallpaper Engine 默认），成功后直接返回
    for enc in ('utf-8-sig', 'utf-8'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    # 日文：cp932 解码后含假名（且非乱码）→ 判定为日文
    try:
        s = raw.decode('cp932')
        if any(0x3040 <= ord(c) <= 0x30ff for c in s):
            return s
    except (UnicodeDecodeError, LookupError):
        pass
    # 韩文：euc-kr 解码后谚文多且不含 CJK 汉字 → 判定为韩文
    try:
        s = raw.decode('euc-kr')
        n_han = sum(1 for c in s if 0xac00 <= ord(c) <= 0xd7af)
        n_cjk = sum(1 for c in s if 0x4e00 <= ord(c) <= 0x9fff)
        if n_han > 0 and n_cjk == 0:
            return s
    except (UnicodeDecodeError, LookupError):
        pass
    # 中文：gb18030（覆盖 gbk/big5）
    for enc in ('gb18030', 'big5', 'utf-16'):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode('utf-8', errors='replace')


def read_title(wall_dir: str) -> str:
    pj = os.path.join(wall_dir, 'project.json')
    if os.path.isfile(pj):
        try:
            with open(pj, 'rb') as f:
                data = f.read()
            # 先尝试按 JSON 解析（utf-8 系），失败则用智能解码后解析
            for enc in ('utf-8-sig', 'utf-8', 'gb18030', 'cp932', 'euc-kr'):
                try:
                    obj = json.loads(data.decode(enc))
                    return str(obj.get('title', ''))
                except (UnicodeDecodeError, json.JSONDecodeError, LookupError):
                    continue
            # 兜底：正则抓 title 字段
            m = re.search(r'"title"\s*:\s*"([^"]*)"', smart_decode(data))
            if m:
                return m.group(1)
        except Exception:
            pass
    return ''


def load_playlists(config_path: str):
    """从 config.json 读取播放列表：<用户ID>.general.browser.folders = [{title, items:{wid:{}}}]"""
    result = []
    if not os.path.isfile(config_path):
        return result
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        for uid, node in data.items():
            if not isinstance(node, dict):
                continue
            browser = node.get('general', {}).get('browser', {}) if isinstance(node.get('general'), dict) else {}
            folders = browser.get('folders') if isinstance(browser, dict) else None
            if isinstance(folders, list):
                for folder in folders:
                    if not isinstance(folder, dict):
                        continue
                    title = str(folder.get('title', ''))
                    items = folder.get('items', {})
                    ids = set(items.keys()) if isinstance(items, dict) else set()
                    result.append({'title': title, 'ids': ids})
    except Exception:
        pass
    return result


# ---------------- pkg 提取（内嵌自 extract_pkg.py）----------------

def parse_pkg(data: bytes):
    if len(data) < 16 or data[4:10] != MAGIC_PREFIX:
        raise ValueError("不是有效的 PKG 格式文件")
    count = struct.unpack('<I', data[12:16])[0]
    off = 16
    entries = []
    for _ in range(count):
        name_len = struct.unpack('<I', data[off:off + 4])[0]
        off += 4
        name = smart_decode(data[off:off + name_len])
        off += name_len
        off += 4  # offset
        size = struct.unpack('<I', data[off:off + 4])[0]
        off += 4
        entries.append((name, size))
    return entries, off


def parse_tex(blob: bytes):
    """解析 tex 第一帧的 mip0（兼容旧调用）。"""
    full = parse_tex_full(blob)
    if full is None or not full['frames']:
        return None
    f = full['frames'][0]
    return (full['image_format'], f['w'], f['h'], f['is_lz4'], f['dec_bytes'], f['data'])


def parse_tex_full(blob: bytes):
    """完整解析 tex：Header/Flags/imageCount/每帧 mip0。
    返回 dict: {format, flags, w, h, image_format, is_video, frames:[{w,h,is_lz4,dec_bytes,data}]}。"""
    if len(blob) < 60 or blob[:8] != b"TEXV0005":
        return None
    try:
        # Magic: TEXV0005\0 (9) + TEXI0001\0 (9) = 18
        if blob[9:17] != b"TEXI0001":
            return None
        fmt, flags, tex_w, tex_h, img_w, img_h, unk = struct.unpack("<7i", blob[18:46])
        container = blob[46:54]
        if container not in (b"TEXB0001", b"TEXB0002", b"TEXB0003", b"TEXB0004"):
            return None
        off = 55
        image_count = struct.unpack("<i", blob[off:off + 4])[0]
        off += 4
        image_format = -1
        is_video = 0
        if container in (b"TEXB0003", b"TEXB0004"):
            image_format = struct.unpack("<i", blob[off:off + 4])[0]
            off += 4
            if container == b"TEXB0004":
                is_video = struct.unpack("<i", blob[off:off + 4])[0]
                off += 4
        # TEXB0001/0002 没有 image_count 字段（老版本），需回退
        if image_count <= 0 or image_count > 10000:
            image_count = 1
            off = 55   # 老版本直接从 55 开始是 mip_count
        frames = []
        for _ in range(image_count):
            mip_count = struct.unpack("<i", blob[off:off + 4])[0]
            off += 4
            mip0 = None
            for mi in range(mip_count):
                mw, mh, is_lz4, dec_bytes, byte_count = struct.unpack("<5i", blob[off:off + 20])
                off += 20
                data = blob[off:off + byte_count]
                off += byte_count
                if mi == 0:
                    mip0 = {'w': mw, 'h': mh, 'is_lz4': is_lz4,
                            'dec_bytes': dec_bytes, 'data': data}
            if mip0 is not None:
                frames.append(mip0)
        return {'format': fmt, 'flags': flags, 'w': img_w, 'h': img_h,
                'image_format': image_format, 'is_video': is_video, 'frames': frames}
    except Exception:
        return None


# FreeImage 格式子集：13=PNG 2=JPEG 25=GIF 35=WEBP 31=MP4 -1=raw
EMBEDDED_EXT = {13: '.png', 2: '.jpg', 25: '.gif', 35: '.webp', 31: '.mp4'}


def decode_tex_frame(full, frame):
    """解码 tex 的一帧。返回 (PIL.Image, ext) 或 (原始bytes, ext) 或 None。"""
    image_format = full['image_format']
    w, h = frame['w'], frame['h']
    data = frame['data']
    # 视频纹理：mip 数据本身就是 MP4
    if full['is_video'] == 1 or (full['flags'] & 32):
        return data, '.mp4'
    # 内嵌完整图片格式（PNG/JPEG/GIF/WEBP/MP4）
    if image_format in EMBEDDED_EXT:
        ext = EMBEDDED_EXT[image_format]
        if ext == '.mp4':
            return data, ext
        if _Image is None:
            return None
        try:
            img = _Image.open(io.BytesIO(data))
            img.load()
            return img.convert('RGBA'), ext
        except Exception:
            return None
    # raw 像素数据
    if image_format == -1:
        raw = data
        if frame['is_lz4']:
            if _lz4 is None:
                return None
            try:
                raw = _lz4.decompress(data, uncompressed_size=frame['dec_bytes'])
            except Exception:
                return None
        if _Image is None:
            return None
        fmt = full['format']
        try:
            if fmt == 0:
                img = _Image.frombytes("RGBA", (w, h), raw)
            elif fmt == 7:
                img = _dxt_decode(raw, w, h, 1)
            elif fmt == 6:
                img = _dxt_decode(raw, w, h, 3)
            elif fmt == 4:
                img = _dxt_decode(raw, w, h, 5)
            elif fmt == 8:
                img = _Image.frombytes("LA", (w, h), raw)
            elif fmt == 9:
                img = _Image.frombytes("L", (w, h), raw)
            else:
                return None
            return (img, '.png') if img is not None else None
        except Exception:
            return None
    return None


def tex_to_image(tex_data: bytes):
    """兼容旧调用：返回第一帧 (PIL.Image, ext)。"""
    full = parse_tex_full(tex_data)
    if full is None or not full['frames']:
        return None
    return decode_tex_frame(full, full['frames'][0])


def _dxt_decode(data, width, height, dxt_type):
    if _Image is None:
        return None
    try:
        import texture2ddecoder as _td
        if dxt_type == 1:
            raw = _td.decode_bc1(data, width, height)
            return _Image.frombytes("RGBA", (width, height), raw, "raw", "BGRA")
        elif dxt_type == 5:
            raw = _td.decode_bc3(data, width, height)
            return _Image.frombytes("RGBA", (width, height), raw, "raw", "BGRA")
    except Exception:
        pass
    # 纯 Python 回退（DXT1）
    import struct as _s
    block_size = 8 if dxt_type == 1 else 16
    out = bytearray(width * height * 4)

    def color565(c):
        r = (c >> 11) & 0x1F
        g = (c >> 5) & 0x3F
        b = c & 0x1F
        return ((r * 255 + 15) // 31, (g * 255 + 31) // 63, (b * 255 + 15) // 31)

    for by in range(0, height, 4):
        for bx in range(0, width, 4):
            idx = ((by // 4) * (width // 4) + (bx // 4)) * block_size
            if idx + block_size > len(data):
                continue
            c0, c1 = _s.unpack("<HH", data[idx:idx + 4])
            col0, col1 = color565(c0), color565(c1)
            table = data[idx + 4:idx + 8]
            if c0 > c1:
                colors = [col0, col1,
                          ((2*col0[0]+col1[0])//3, (2*col0[1]+col1[1])//3, (2*col0[2]+col1[2])//3),
                          ((col0[0]+2*col1[0])//3, (col0[1]+2*col1[1])//3, (col0[2]+2*col1[2])//3)]
            else:
                colors = [col0, col1,
                          ((col0[0]+col1[0])//2, (col0[1]+col1[1])//2, (col0[2]+col1[2])//2),
                          (0, 0, 0)]
            for py in range(4):
                for px in range(4):
                    pib = py * 4 + px
                    code = (table[pib // 4] >> (2 * (pib % 4))) & 0x3
                    r, g, b = colors[code]
                    a = 255
                    ox, oy = bx + px, by + py
                    if ox < width and oy < height:
                        o = (oy * width + ox) * 4
                        out[o], out[o+1], out[o+2], out[o+3] = r, g, b, a
    return _Image.frombytes("RGBA", (width, height), bytes(out))


# 可直接原样提取的文件扩展名（图片 / 动图 / 视频 / 音频）
RAW_MEDIA_EXT = {
    '.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp', '.tif', '.tiff',  # 图片/动图
    '.mp4', '.webm', '.avi', '.mov', '.mkv',                              # 视频
}


def _write_media(out_dir, idx, ext, payload):
    """写一个媒体文件，返回路径；payload 为 PIL.Image 或 bytes。"""
    fname = f"{idx:03d}{ext}"
    fp = os.path.join(out_dir, fname)
    try:
        if hasattr(payload, 'save'):
            payload.save(fp)
        else:
            with open(fp, 'wb') as f:
                f.write(payload)
        return fp
    except Exception:
        return None


def extract_pkg_media(pkg_path: str, out_dir: str, start_idx: int = 1):
    """从 pkg 提取图片、动图、视频、音频到 out_dir，命名 001.ext…
    返回 (保存路径列表, 统计dict)。"""
    global _lz4, _Image
    if _Image is None or _lz4 is None:
        raise RuntimeError("缺少依赖 pillow / lz4")
    with open(pkg_path, 'rb') as f:
        data = f.read()
    entries, data_off = parse_pkg(data)
    os.makedirs(out_dir, exist_ok=True)
    pos = data_off
    saved = []
    idx = start_idx
    stats = {'image': 0, 'animation': 0, 'video': 0, 'audio': 0}
    for name, size in entries:
        blob = data[pos:pos + size]
        pos += size
        lower = name.lower()
        ext = os.path.splitext(lower)[1]
        if lower.endswith('.tex'):
            full = parse_tex_full(blob)
            if full is None or not full['frames']:
                continue
            frames = full['frames']
            decoded = [decode_tex_frame(full, fr) for fr in frames]
            decoded = [d for d in decoded if d is not None]
            if not decoded:
                continue
            is_video = full['is_video'] == 1 or bool(full['flags'] & 32)
            first = decoded[0][0]
            # 视频纹理：直接写 mp4
            if is_video or (isinstance(first, bytes) and first[:4] in (b'\x00\x00\x00\x18', b'\x1a\x45\xdf\xa3')):
                fp = _write_media(out_dir, idx, '.mp4', decoded[0][0])
                if fp:
                    saved.append(fp); idx += 1; stats['video'] += 1
            # 多帧 GIF 动图：合成 GIF
            elif len(decoded) > 1 and all(hasattr(d[0], 'save') for d in decoded):
                imgs = [d[0] for d in decoded]
                dur = 100
                fp = os.path.join(out_dir, f"{idx:03d}.gif")
                try:
                    imgs[0].save(fp, save_all=True, append_images=imgs[1:],
                                 duration=dur, loop=0, disposal=2)
                    saved.append(fp); idx += 1; stats['animation'] += 1
                except Exception:
                    # 合成失败则逐帧导出
                    for im in imgs:
                        fp2 = _write_media(out_dir, idx, '.png', im)
                        if fp2:
                            saved.append(fp2); idx += 1; stats['image'] += 1
            else:
                payload, dext = decoded[0]
                fp = _write_media(out_dir, idx, dext, payload)
                if fp:
                    saved.append(fp); idx += 1
                    stats['image'] += 1
        elif ext in RAW_MEDIA_EXT:
            payload = blob
            fp = _write_media(out_dir, idx, ext, payload)
            if fp:
                saved.append(fp); idx += 1
                if ext in ('.gif', '.webp'):
                    stats['animation'] += 1
                elif ext in ('.mp4', '.webm', '.avi', '.mov', '.mkv'):
                    stats['video'] += 1
                else:
                    stats['image'] += 1
    return saved, stats


def extract_pkg_images(pkg_path: str, out_dir: str, start_idx: int = 1):
    """兼容旧调用：只返回保存路径列表（含图片/动图/视频/音频）。"""
    saved, _ = extract_pkg_media(pkg_path, out_dir, start_idx)
    return saved


def pkg_count_media(pkg_path: str):
    """只读 pkg 头部，统计可提取的媒体条目数（图片/动图/视频/音频）。"""
    try:
        with open(pkg_path, 'rb') as f:
            head = f.read(16)
            if len(head) < 16 or head[4:10] != MAGIC_PREFIX:
                return 0
            count = struct.unpack('<I', head[12:16])[0]
            media = 0
            f.seek(16)
            for _ in range(count):
                nl_bytes = f.read(4)
                if len(nl_bytes) < 4:
                    break
                nl = struct.unpack('<I', nl_bytes)[0]
                name = smart_decode(f.read(nl))
                f.read(8)  # offset + size
                lower = name.lower()
                if lower.endswith('.tex') or os.path.splitext(lower)[1] in RAW_MEDIA_EXT:
                    media += 1
            return media
    except Exception:
        return 0


# ---------------- 扫描壁纸 ----------------

def scan_wallpapers(root: str, playlists: list):
    """扫描壁纸根目录。返回 dict 列表。只读 pkg 头部统计图片数，不解码。"""
    result = []
    if not os.path.isdir(root):
        return result
    # 建立 wid -> 播放列表名 映射
    wid2pl = {}
    for pl in playlists:
        for wid in pl['ids']:
            wid2pl.setdefault(str(wid), []).append(pl['title'])

    for entry in os.listdir(root):
        wall_dir = os.path.join(root, entry)
        if not os.path.isdir(wall_dir) or not os.path.isfile(os.path.join(wall_dir, 'project.json')):
            continue
        title = read_title(wall_dir)
        name = clean_title(title, entry)
        # 来源优先级：directories → files → pkg → 其他文件夹（扫描所有图片，排除 preview）
        dirs_path = os.path.join(wall_dir, 'directories')
        files_path = os.path.join(wall_dir, 'files')
        subs = []
        img_files = []
        source = '无图片'
        total = 0
        pkg_path = ''

        # 1) directories（优先）
        if os.path.isdir(dirs_path):
            for sub in os.listdir(dirs_path):
                sp = os.path.join(dirs_path, sub)
                if os.path.isdir(sp):
                    c = count_images(sp)
                    subs.append((sp, c))
                    total += c
            if total > 0:
                source = 'directories'

        # 2) files（其次）
        if source == '无图片' and os.path.isdir(files_path):
            img_files = [p for p in list_images(files_path) if not is_preview(p)]
            if img_files:
                total = len(img_files)
                source = 'files'

        # 3) pkg 提取（然后其次）
        if source == '无图片':
            for f in os.listdir(wall_dir):
                if f.lower().endswith('.pkg'):
                    pkg_path = os.path.join(wall_dir, f)
                    break
            if pkg_path:
                total = pkg_count_media(pkg_path)   # 只读头部
                source = 'pkg'

        # 4) 其他文件夹（最后）：递归扫描壁纸目录下所有图片，排除 preview
        if source == '无图片':
            img_files = [p for p in list_images(wall_dir) if not is_preview(p)]
            if img_files:
                total = len(img_files)
                source = '其他'

        result.append({
            'id': entry,
            'dir': wall_dir,
            'title': title or entry,
            'name': name,
            'subs': subs,
            'img_files': img_files,
            'pkg': pkg_path,
            'source': source,
            'count': total,
            'group': '、'.join(wid2pl.get(entry, [])) or '（未分组）',
            'selected': False,   # 默认全部不选，由用户勾选
            'manual': False,
        })
    result.sort(key=lambda x: (x['group'], x['id']))
    return result


# ---------------- 整理后：文件夹融合 / 重排 ----------------

def is_preview(path):
    """判断是否预览图：preview.jpg/png/gif…（不参与整理）。"""
    base = os.path.basename(path).lower()
    return base.startswith('preview.') or base == 'preview'


def list_images(folder):
    """列出文件夹内所有图片（含子目录），按名称排序。"""
    out = []
    for root, _, files in os.walk(folder):
        for f in files:
            if os.path.splitext(f)[1].lower() in IMG_EXT:
                out.append(os.path.join(root, f))
    out.sort(key=lambda p: os.path.basename(p))
    return out


def natural_key(s):
    """自然排序回退（非 Windows）：数字按数值，文本不区分大小写。"""
    return [(0, int(t), '') if t.isdigit() else (1, 0, t.lower()) for t in re.split(r'(\d+)', s)]


# Windows 资源管理器的比较函数（中文按拼音、数字按数值），与系统排序完全一致
try:
    _cmp_logical = ctypes.windll.shlwapi.StrCmpLogicalW
    _cmp_logical.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
    _cmp_logical.restype = ctypes.c_int
except Exception:
    _cmp_logical = None


def windows_key(s):
    """用于sorted的key：调用 Windows StrCmpLogicalW，非 Windows 回退 natural_key。"""
    if _cmp_logical is not None:
        return functools.cmp_to_key(lambda a, b: _cmp_logical(a, b))(s)
    return natural_key(s)


def windows_sorted(items, reverse=False):
    """按 Windows 资源管理器名称排序。"""
    if _cmp_logical is not None:
        return sorted(items, key=functools.cmp_to_key(_cmp_logical), reverse=reverse)
    return sorted(items, key=natural_key, reverse=reverse)


def scan_done_folders(dest, reverse=False):
    """扫描目标目录里含图片的文件夹；排序同 Windows 资源管理器；默认删除空文件夹。"""
    result = []
    if not os.path.isdir(dest):
        return result
    for name in windows_sorted(os.listdir(dest), reverse=reverse):
        path = os.path.join(dest, name)
        if not os.path.isdir(path):
            continue
        files = list_images(path)
        if not files:
            # 默认删除空文件夹（不含任何图片），避免干扰
            try:
                if not os.listdir(path):
                    os.rmdir(path)
            except Exception:
                pass
            continue
        result.append({'name': name, 'path': path, 'count': len(files),
                       'files': files, 'selected': False})
    return result


def file_md5(path):
    """按图片内容计算 MD5，用于内容去重（与文件名无关）。"""
    h = hashlib.md5()
    try:
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def base_folder_name(name):
    """从文件夹名去掉末尾的 -数字P，得到基础名。如 NinJa-28P → NinJa。"""
    return re.sub(r'-\d+P$', '', name, flags=re.I).strip() or name


def unique_images(folders):
    """汇总多个文件夹的图片并按内容去重。返回 (所有文件, 去重后文件, 文件夹路径列表)。"""
    all_files = []
    folder_paths = []
    for f in folders:
        p = f['path'] if isinstance(f, dict) else f
        folder_paths.append(p)
        all_files.extend(list_images(p))
    seen = {}
    unique = []
    for p in all_files:
        h = file_md5(p)
        if h and h in seen:
            continue
        if h:
            seen[h] = p
        unique.append(p)
    return all_files, unique, folder_paths


def fuse_folders(folders, dest, base_name, progress=None, delete_original=False, do_rename=True, custom_name='', prepared=None):
    """融合多个文件夹：图片按内容去重，可选重新编号 001...，输出到新文件夹。
    输出名：custom_name 非空则用它；否则 = 基础名 + 实际张数P（如 XXX-35P）。
    do_rename=True 重排 001-999；False 保留原文件名（同名加后缀）。
    prepared: 可选 (all_files, unique, folder_paths)，避免重复计算哈希。
    返回 (输出目录, 原始张数, 去重后张数, 跳过数, 已删除的原文件夹列表)。"""
    if prepared is not None:
        all_files, unique, folder_paths = prepared
    else:
        all_files, unique, folder_paths = unique_images(folders)
    total = len(all_files)
    # 新文件夹名：优先用弹窗自定义名，否则保留原基础名+实际张数P
    new_name = custom_name.strip() if custom_name and custom_name.strip() else f"{base_folder_name(base_name)}-{len(unique)}P"
    out = os.path.join(dest, new_name)
    n = 1
    while os.path.exists(out):
        n += 1
        out = os.path.join(dest, f"{new_name}_{n}")
    os.makedirs(out, exist_ok=True)
    used_names = {}
    for i, src in enumerate(unique, 1):
        if do_rename:
            ext = os.path.splitext(src)[1].lower() or '.jpg'
            fname = f"{i:03d}{ext}"
        else:
            fname = os.path.basename(src)
            stem, ext = os.path.splitext(fname)
            if fname.lower() in used_names:
                k = used_names[fname.lower()] + 1
                used_names[fname.lower()] = k
                fname = f"{stem}_{k}{ext}"
            else:
                used_names[fname.lower()] = 1
        dst = os.path.join(out, fname)
        with open(src, 'rb') as fs, open(dst, 'wb') as fd:
            fd.write(fs.read())
        if progress:
            progress(i, len(unique))
    # 融合后删除原文件夹（可选，默认勾选）
    deleted = []
    if delete_original:
        for p in folder_paths:
            ap = os.path.abspath(p)
            ao = os.path.abspath(out)
            if ap == ao or ao.startswith(ap + os.sep) or ap.startswith(ao + os.sep):
                continue   # 安全：不删输出目录或其祖先
            try:
                shutil.rmtree(p)
                deleted.append(p)
            except Exception:
                pass
    return out, total, len(unique), total - len(unique), deleted


def renumber_folder(folder, progress=None):
    """单个文件夹图片重排为 001.jpg, 002.jpg…（最多 999）。返回 (目录, 张数)。
    处理文件名冲突：先全部改成 .__tmp__ 临时名，再统一编号。"""
    files = list_images(folder)
    for i, p in enumerate(files, 1):
        tmp = p + '.__tmp__'
        os.replace(p, tmp)
        files[i - 1] = tmp
    n = 0
    for i, tmp in enumerate(files, 1):
        if i > 999:
            # 超过 999 的保持原序号（极少见）
            dst = tmp.replace('.__tmp__', '')
        else:
            ext = os.path.splitext(tmp.replace('.__tmp__', ''))[1].lower() or '.jpg'
            dst = os.path.join(folder, f"{i:03d}{ext}")
        os.replace(tmp, dst)
        n += 1
        if progress:
            progress(i, len(files))
    return folder, n


# ---------------- 主界面 ----------------

# ---------------- 虚拟滚动列表 ----------------

class VirtualList:
    """tk.Canvas 虚拟滚动：只创建可见行 + 缓冲行，滚动时复用控件填新数据。
    factory() -> widgets；updater(item, widgets)；row_h 固定行高。"""
    ROW_H = 34
    BUFFER = 4  # 上下各多渲染几行，滚动无白边

    def __init__(self, parent, factory, updater, bg):
        self.factory = factory
        self.updater = updater
        self.bg = bg
        self.frame = tk.Frame(parent, bg=bg)
        self.frame.pack(fill='both', expand=True, padx=6, pady=(2, 6))
        self.canvas = tk.Canvas(self.frame, bg=bg, highlightthickness=0, bd=0)
        self.vsb = tk.Scrollbar(self.frame, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.vsb.pack(side='right', fill='y')
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.inner_id = self.canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self.items = []
        self.rows = []          # 固定行池: [(widgets, row_frame), ...]
        self._pool_size = 0
        self._last_start = None
        self.canvas.bind('<Configure>', self._on_configure)
        # 鼠标滚轮（Windows/Mac/Linux）
        self.canvas.bind('<MouseWheel>', self._on_wheel)
        self.canvas.bind('<Button-4>', lambda e: self.canvas.yview_scroll(-3, 'units'))
        self.canvas.bind('<Button-5>', lambda e: self.canvas.yview_scroll(3, 'units'))
        self.inner.bind('<MouseWheel>', self._on_wheel)

    def _on_wheel(self, event):
        try:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)) * 3, 'units')
        except Exception:
            pass
        return 'break'

    def _on_configure(self, event=None):
        # canvas 尺寸变化 → 同步 inner 宽度（否则行宽只有1px），调整行池并重新填充
        try:
            w = self.canvas.winfo_width()
            if w > 1:
                self.canvas.itemconfigure(self.inner_id, width=w)
                self.inner.configure(width=w)
        except Exception:
            pass
        self._ensure_pool()
        self.fill(force=True)

    def _on_scroll(self, first, last):
        self.vsb.set(first, last)
        self.fill()

    def _ensure_pool(self):
        """按可见高度创建足够的行控件，多余的不创建。"""
        try:
            h = self.canvas.winfo_height()
        except Exception:
            h = 400
        if h <= 1:
            h = 400
        need = h // self.ROW_H + 2 * self.BUFFER + 2
        need = max(need, 6)
        while len(self.rows) < need:
            widgets, row_frame = self.factory()
            row_frame.place(in_=self.inner, x=0, y=0, relwidth=1, height=self.ROW_H)
            self.rows.append((widgets, row_frame))
        self._pool_size = need

    def set_items(self, items):
        """设置数据列表，更新滚动区高度。"""
        self.items = list(items)
        total = len(self.items) * self.ROW_H
        self.canvas.configure(scrollregion=(0, 0, max(total, 1), max(total, 1)))
        try:
            w = self.canvas.winfo_width()
            self.canvas.itemconfigure(self.inner_id, width=max(w, 1), height=max(total, 1))
            self.inner.configure(width=max(w, 1))
        except Exception:
            self.canvas.itemconfigure(self.inner_id, height=max(total, 1))
        self._ensure_pool()
        self._last_start = None
        self.fill(force=True)

    def fill(self, force=False):
        """按当前滚动位置，把可见数据填入行池。只改文字/勾选，不新建控件。"""
        if not self.rows:
            return
        top = float(self.canvas.yview()[0]) * max(len(self.items) * self.ROW_H, 1)
        start = max(0, int(top // self.ROW_H) - self.BUFFER)
        if not force and start == self._last_start:
            return
        self._last_start = start
        for i, (widgets, row_frame) in enumerate(self.rows):
            idx = start + i
            if idx < len(self.items):
                it = self.items[idx]
                self.updater(it, widgets)
                row_frame.place(in_=self.inner, x=0, y=idx * self.ROW_H,
                                relwidth=1, height=self.ROW_H)
                row_frame.lift()
            else:
                row_frame.place_forget()


# ---------------- 主界面（CustomTkinter 现代深色风格）----------------

class App:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1180x680")
        self.root.minsize(1000, 640)   # 最小高度保证底部栏完整可见

        # 路径：优先用缓存（有效则直接用），否则自动探测并保存
        st = load_settings()
        wall = st.get('wall_dir', '')
        cfg = st.get('config_path', '')
        if not (wall and os.path.isdir(wall)) or not (cfg and os.path.isfile(cfg)):
            wall, cfg = auto_detect_paths()
            save_settings(wall, cfg, st.get('dest_dir', DEFAULT_DEST_DIR))
            self._auto_detected = True
        else:
            self._auto_detected = False
        self.wall_dir = tk.StringVar(value=wall)
        self.dest_dir = tk.StringVar(value=st.get('dest_dir', DEFAULT_DEST_DIR))
        self.config_path = tk.StringVar(value=cfg)
        self.group_var = tk.StringVar(value='全部')
        self.search_var = tk.StringVar()
        self.done_search_var = tk.StringVar()   # 整理后页搜索
        self.done_sort_reverse = False          # 整理后页排序：False升序 / True降序
        self.status_var = tk.StringVar(value="就绪 — 点【扫描壁纸】开始，或把 scene.pkg 拖到下方区域")

        self.items = []
        self.row_widgets = {}     # item -> (frame, check_var)
        self.done_records = load_done_records()   # 已整理记录 {id: 文件夹名}
        self.done_items = []
        self.playlists = []
        self.drag_pkgs = []
        self.worker = None
        self._log_lock = threading.Lock()
        self.theme = "dark"       # 当前主题：dark / light
        self.card_frames = []     # 需要跟随主题换背景的卡片
        self.log_visible = False  # 日志默认隐藏

        # 窗口美化（Windows 11 深色标题栏）
        try:
            import pywinstyles
            pywinstyles.apply_style(root, "dark")
        except Exception:
            pass

        self._build_ui()
        # 启动后自动扫描一次，打开即可看到壁纸列表
        self.root.after(300, self._scan)

    # ---------- UI 构建 ----------
    def _build_ui(self):
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        # ===== 底部栏：最先 pack，永久占据窗口底部，窗口缩小时绝不被挤出 =====
        self.BOTTOM_W = 1080
        bot = ctk.CTkFrame(self.root, corner_radius=10, width=self.BOTTOM_W, height=52)
        bot.pack(side='bottom', pady=(5, 10))   # 第一个 pack → 优先占底部
        bot.pack_propagate(False)
        self.bot_bar = bot
        self.card_frames.append(bot)

        # 顶部标题栏（标题 + 标签切换 + 主题按钮，合为一行）
        header = ctk.CTkFrame(self.root, corner_radius=10, height=58)
        header.pack(fill='x', padx=12, pady=(10, 6))
        header.pack_propagate(False)
        self.card_frames.append(header)
        ctk.CTkLabel(header, text="壁纸整理工具（wallpaper）", font=ctk.CTkFont(size=18, weight="bold")).pack(side='left', padx=(16, 6))
        ctk.CTkLabel(header, text=f"v{VERSION}", font=ctk.CTkFont(size=11),
                     text_color=("gray60", "gray40")).pack(side='left')
        # 标签切换按钮（集成在标题栏，类似 Word）
        self.tab_buttons = {}
        tabbar = ctk.CTkFrame(header, fg_color="transparent")
        tabbar.pack(side='left', padx=(24, 0))
        for name in ("整理前", "整理后", "pkg提取", "日志"):
            b = ctk.CTkButton(tabbar, text=name, width=66, height=28,
                              font=ctk.CTkFont(size=12), fg_color="transparent",
                              text_color=("gray30", "gray70"),
                              command=lambda n=name: self._switch_tab(n))
            b.pack(side='left', padx=2)
            self.tab_buttons[name] = b
        self.theme_btn = ctk.CTkButton(header, text="☀ 浅色", width=72, height=28,
                                       font=ctk.CTkFont(size=12), command=self._toggle_theme)
        self.theme_btn.pack(side='right', padx=14)

        # 路径卡片（2 行，全局可见）
        paths = ctk.CTkFrame(self.root, corner_radius=10)
        paths.pack(fill='x', padx=12, pady=5)
        paths.grid_columnconfigure(1, weight=1)
        self.card_frames.append(paths)
        rows = [
            ("壁纸目录", self.wall_dir, self._pick_wall_dir, "扫描壁纸", self._scan),
            ("目标目录", self.dest_dir, self._pick_dest_dir, "打开", self._open_dest),
        ]
        for r, (label, var, browse, btn_text, cmd) in enumerate(rows):
            ctk.CTkLabel(paths, text=label, font=ctk.CTkFont(size=13), width=72, anchor='w').grid(
                row=r, column=0, sticky='w', padx=(14, 4), pady=5)
            ctk.CTkEntry(paths, textvariable=var, font=ctk.CTkFont(size=13), height=30).grid(
                row=r, column=1, sticky='we', padx=4, pady=5)
            ctk.CTkButton(paths, text="浏览…", width=60, height=30, command=browse).grid(
                row=r, column=2, padx=4, pady=5)
            ctk.CTkButton(paths, text=btn_text, width=82, height=30, command=cmd).grid(
                row=r, column=3, padx=(4, 14), pady=5)

        # 工具条（紧贴路径卡片，紧凑）
        bar = ctk.CTkFrame(self.root, corner_radius=8, height=40)
        self.top_bar = bar
        bar.pack(fill='x', padx=12, pady=(2, 4))
        bar.pack_propagate(False)
        self.card_frames.append(bar)
        ctk.CTkLabel(bar, text="wallpaper内的分组", font=ctk.CTkFont(size=12)).pack(side='left', padx=(12, 4))
        self.group_combo = ctk.CTkComboBox(bar, values=['全部', '主页'], variable=self.group_var,
                                           width=120, height=28, command=lambda *_: self._refresh())
        self.group_combo.pack(side='left', padx=4)
        ctk.CTkLabel(bar, text="搜索", font=ctk.CTkFont(size=12)).pack(side='left', padx=(10, 4))
        search = ctk.CTkEntry(bar, textvariable=self.search_var, width=160, height=28,
                              placeholder_text="标题或 ID")
        search.pack(side='left', padx=4)
        ctk.CTkButton(bar, text="搜索", width=50, height=28, command=self._do_search).pack(side='left', padx=(2, 6))
        # 搜索防抖：输入后 250ms 才刷新，避免每字符重建大量控件导致卡顿
        self._search_job = None
        self.search_var.trace_add('write', lambda *_: self._on_search_changed())
        ctk.CTkButton(bar, text="全选", width=52, height=28, command=lambda: self._select_all(True)).pack(side='left', padx=3)
        ctk.CTkButton(bar, text="全不选", width=60, height=28, command=lambda: self._select_all(False)).pack(side='left', padx=3)
        ctk.CTkButton(bar, text="添加图片…", height=28, command=self._add_manual).pack(side='left', padx=3)

        # ===== 内容区（标签栏已集成到顶部标题栏）=====
        self.tabview = ctk.CTkTabview(self.root, corner_radius=10, height=300)
        # expand=True：窗口缩小时列表区收缩，把空间让给底部栏，保证底部栏始终可见
        self.tabview.pack(fill='both', expand=True, padx=12, pady=(2, 5))
        self.tabview.add("整理前")
        self.tabview.add("整理后")
        self.tabview.add("pkg提取")
        self.tabview.add("日志")
        self.tabview.set("整理前")
        # 隐藏 CTkTabview 自带标签栏，改用标题栏里的按钮切换
        try:
            self.tabview._segmented_button.grid_forget()
            # 把内容 frame 移到 row 0 并去掉 pady，消除标签栏留下的顶部空白
            for tab_name in ("整理前", "整理后", "pkg提取", "日志"):
                self.tabview.tab(tab_name).grid(row=0, column=0, pady=0, padx=6, sticky='nesw')
        except Exception:
            pass
        self._switch_tab("整理前")

        # ---------- Tab1: 整理前 ----------
        tab_main = self.tabview.tab("整理前")
        # 列表区（滚动 + 勾选）
        list_card = ctk.CTkFrame(tab_main, corner_radius=8)
        list_card.pack(fill='both', expand=True, padx=8, pady=(0, 4))
        self.card_frames.append(list_card)
        head = ctk.CTkFrame(list_card, fg_color=("gray75", "gray25"), corner_radius=6, height=32)
        head.pack(fill='x', padx=6, pady=(2, 2))
        head.pack_propagate(False)
        # 表头用原生 tk，列宽与行完全一致，保证对齐
        _hc = self._row_colors()
        _head_bg = '#d1d5db' if self.theme == 'light' else '#404040'
        head_inner = tk.Frame(head, bg=_head_bg)
        head_inner.pack(fill='both', padx=(8, 2))
        _hf = ("Microsoft YaHei UI", 10, "bold")
        # 与行结构对齐：勾选占位 + 相同列宽/间距
        tk.Frame(head_inner, width=18, height=18, bg=_head_bg).pack(side='left', padx=(6, 2))
        for text, w, anch, pad in [("壁纸名称", 54, 'w', (4, 2)), ("wallpaper内的分组", 16, 'center', 2),
                                   ("ID", 14, 'center', 2), ("图片数", 7, 'center', 2), ("来源", 10, 'center', 2)]:
            tk.Label(head_inner, text=text, font=_hf, fg=_hc['fg'], bg=_head_bg,
                     width=w, anchor=anch).pack(side='left', padx=pad)

        # 虚拟滚动列表：只创建可见行，滚动时复用（大数据不卡）
        _lc = self._row_colors()
        self.vlist = VirtualList(list_card, self._make_row, self._update_row, _lc['bg'])
        self.row_widgets = {}   # 兼容旧代码（虚拟列表下不再逐项存控件）

        # ---------- Tab2: 整理后 ----------
        tab_done = self.tabview.tab("整理后")
        # 工具条
        dbar = ctk.CTkFrame(tab_done, corner_radius=8, height=40)
        dbar.pack(fill='x', padx=8, pady=(6, 4))
        dbar.pack_propagate(False)
        self.card_frames.append(dbar)
        ctk.CTkLabel(dbar, text="目标目录里的文件夹：", font=ctk.CTkFont(size=12)).pack(side='left', padx=(10, 4))
        ctk.CTkButton(dbar, text="刷新列表", width=80, height=28,
                      command=self._scan_done).pack(side='left', padx=4)
        ctk.CTkButton(dbar, text="全选", width=48, height=28, command=lambda: self._select_done_all(True)).pack(side='left', padx=3)
        ctk.CTkButton(dbar, text="全不选", width=56, height=28, command=lambda: self._select_done_all(False)).pack(side='left', padx=3)
        ctk.CTkButton(dbar, text="打开目录", width=70, height=28, command=self._open_dest).pack(side='left', padx=3)
        self.sort_btn = ctk.CTkButton(dbar, text="↑ 升序", width=64, height=28,
                                      command=self._toggle_done_sort)
        self.sort_btn.pack(side='left', padx=3)
        # 整理后页搜索（按文件夹名）
        self.done_search_var.trace_add('write', lambda *_: self._refresh_done())
        ctk.CTkLabel(dbar, text="搜索", font=ctk.CTkFont(size=12)).pack(side='left', padx=(12, 2))
        ctk.CTkEntry(dbar, textvariable=self.done_search_var, width=180, height=28,
                     placeholder_text="文件夹名").pack(side='left', padx=2)
        # 列表
        done_card = ctk.CTkFrame(tab_done, corner_radius=8)
        done_card.pack(fill='both', expand=True, padx=8, pady=(2, 4))
        self.card_frames.append(done_card)
        self.done_scroll = ctk.CTkScrollableFrame(done_card, corner_radius=6, label_text="")
        self.done_scroll.pack(fill='both', expand=True, padx=6, pady=6)
        self.done_items = []
        # 操作条：融合 / 重排
        obar = ctk.CTkFrame(tab_done, corner_radius=8, height=40)
        obar.pack(fill='x', padx=8, pady=(2, 6))
        obar.pack_propagate(False)
        self.card_frames.append(obar)
        ctk.CTkButton(obar, text="重命名", width=72, height=28,
                      command=self._rename_folder).pack(side='left', padx=(10, 4))
        ctk.CTkButton(obar, text="批量改名", width=80, height=28,
                      command=self._batch_rename).pack(side='left', padx=4)
        ctk.CTkButton(obar, text="融合选中", width=90, height=28,
                      command=self._fuse_selected).pack(side='left', padx=4)
        ctk.CTkButton(obar, text="序号重排", width=90, height=28,
                      command=self._renumber_selected).pack(side='left', padx=4)

        # ---------- Tab3: pkg提取 ----------
        tab_pkg = self.tabview.tab("pkg提取")
        drop_card = ctk.CTkFrame(tab_pkg, corner_radius=8, fg_color=("gray88", "gray18"))
        drop_card.pack(fill='both', expand=True, padx=8, pady=8)
        self.card_frames.append(drop_card)
        self.drop_label = ctk.CTkLabel(
            drop_card,
            text="把 .pkg 文件拖到这里（可多个）\n\n提取图片/动图/视频到  目标目录\\包名\\\n001.jpg、002.gif、003.mp4…",
            font=ctk.CTkFont(size=15), corner_radius=10, height=150,
            fg_color=("gray82", "gray22"))
        self.drop_label.pack(fill='both', expand=True, padx=12, pady=(12, 8))
        # 注册拖拽
        try:
            import pywinstyles
            self.root.update()
            pywinstyles.apply_dnd(self.drop_label, self._on_drop)
        except Exception as e:
            self._log(f"[提示] 拖拽注册失败：{e}，请用【选择 pkg】按钮")
        db = ctk.CTkFrame(drop_card, fg_color="transparent")
        db.pack(fill='x', padx=12, pady=(0, 12))
        ctk.CTkButton(db, text="选择 pkg…", width=100, height=30, command=self._pick_pkgs).pack(side='left')
        ctk.CTkButton(db, text="清空", width=60, height=30, command=self._clear_drag).pack(side='left', padx=8)
        self.drag_count = ctk.CTkLabel(db, text="拖入 pkg：0 个", font=ctk.CTkFont(size=13))
        self.drag_count.pack(side='left', padx=10)

        # ---------- Tab4: 日志 ----------
        tab_log = self.tabview.tab("日志")
        self.log_card = ctk.CTkFrame(tab_log, corner_radius=8)
        self.log_card.pack(fill='both', expand=True, padx=8, pady=8)
        self.card_frames.append(self.log_card)
        self.log_box = ctk.CTkTextbox(self.log_card, font=ctk.CTkFont(size=12, family="Consolas"), corner_radius=8)
        self.log_box.pack(fill='both', expand=True, padx=10, pady=(10, 4))
        logbar = ctk.CTkFrame(self.log_card, fg_color="transparent")
        logbar.pack(fill='x', padx=10, pady=(0, 8))
        ctk.CTkButton(logbar, text="用记事本打开日志", width=130, height=26,
                      font=ctk.CTkFont(size=12), command=self._open_log).pack(side='right')

        # 底部栏内容填充（frame 已在最前面创建并 pack）
        BOTTOM_W = self.BOTTOM_W
        self.status_label = ctk.CTkLabel(bot, textvariable=self.status_var, font=ctk.CTkFont(size=12),
                                         text_color=("#2ecc71", "#2ecc71"), anchor='w', width=700)
        self.status_label.place(x=14, y=12)
        ctk.CTkButton(bot, text="仅预览", width=84, height=32,
                      hover_color=("#144870", "#1f6aa5"),
                      command=lambda: self._run(False)).place(x=BOTTOM_W - 110, y=10)
        self.btn_run = ctk.CTkButton(bot, text="开始整理", width=116, height=32,
                                     fg_color=("#1f6aa5", "#144870"),
                                     hover_color=("#2a7fc0", "#2563a8"), command=self._run)
        self.btn_run.place(x=BOTTOM_W - 250, y=10)

    def _toggle_theme(self):
        """切换浅色(白底)/深色(当前样式)。"""
        if self.theme == "dark":
            self.theme = "light"
            ctk.set_appearance_mode("light")
            self.theme_btn.configure(text="🌙 深色")
            # 纯白背景
            try:
                self.root.configure(fg_color="#ffffff")
                for card in self.card_frames:
                    card.configure(fg_color="#ffffff")
                # 拖拽区浅色
                self.drop_label.configure(fg_color="#f0f2f5")
            except Exception:
                pass
            # 标题栏浅色
            try:
                import pywinstyles
                pywinstyles.apply_style(self.root, "normal")
            except Exception:
                pass
            self._log("已切换：浅色（白色背景）")
            try:
                self._recolor_rows()   # 只改颜色，不重建列表（避免卡顿）
            except Exception:
                pass
        else:
            self.theme = "dark"
            ctk.set_appearance_mode("dark")
            self.theme_btn.configure(text="☀ 浅色")
            try:
                self.drop_label.configure(fg_color=("gray82", "gray22"))
            except Exception:
                pass
            try:
                import pywinstyles
                pywinstyles.apply_style(self.root, "dark")
            except Exception:
                pass
            self._log("已切换：深色")
            try:
                self._recolor_rows()
            except Exception:
                pass

    def _switch_tab(self, name):
        """切换标签页并更新标题栏按钮选中态。"""
        try:
            # 整理后页隐藏全局分组/搜索工具条，让内容整体上移
            if getattr(self, 'top_bar', None) is not None:
                if name == "整理后":
                    self.top_bar.pack_forget()
                elif not self.top_bar.winfo_manager():
                    self.top_bar.pack(fill='x', padx=12, pady=(2, 4), before=self.tabview)
            self.tabview.set(name)
            for n, b in self.tab_buttons.items():
                if n == name:
                    b.configure(fg_color=("#1f6aa5", "#144870"), text_color=("white", "white"))
                else:
                    b.configure(fg_color="transparent", text_color=("gray30", "gray70"))
        except Exception:
            pass

    def _toggle_log(self):
        """切到日志标签页（兼容旧调用）。"""
        self._switch_tab("日志")
        try:
            self.log_box.see('end')
        except Exception:
            pass

    # ---------- 交互 ----------
    def _log(self, msg):
        if not hasattr(self, 'log_box'):
            return
        with self._log_lock:
            self.log_box.insert('end', msg + '\n')
            self.log_box.see('end')

    def _recolor_rows(self):
        """主题切换时只更新虚拟列表已有行的颜色，不重建控件。"""
        c = self._row_colors()
        for widgets, row_frame in getattr(self.vlist, 'rows', []):
            row, var, (l_title, l_grp, l_id, l_cnt, l_src), chk_canvas = widgets
            self._draw_check(chk_canvas, var.get(), c)
            row_frame.configure(bg=c['bg'])
            row.configure(bg=c['bg'])
            l_title.configure(bg=c['bg'], fg=c['done'] if '[已整理]' in l_title.cget('text') else c['fg'])
            l_grp.configure(bg=c['bg'])
            l_id.configure(bg=c['bg'])
            l_cnt.configure(bg=c['bg'])
            l_src.configure(bg=c['bg'])
        # 容器背景
        if hasattr(self, 'vlist'):
            try:
                self.vlist.canvas.configure(bg=c['bg'])
                self.vlist.inner.configure(bg=c['bg'])
            except Exception:
                pass

    def _progress_win(self, title, total, subtitle=''):
        """创建百分比进度弹窗，返回 (win, update(i, text), close)。
        update 会强制刷新界面，掩盖批量操作的卡顿感。"""
        win = ctk.CTkToplevel(self.root)
        win.title(title)
        win.geometry("460x120")
        win.resizable(False, False)
        win.transient(self.root)
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - 460) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - 120) // 2
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.protocol("WM_DELETE_WINDOW", lambda: None)   # 不允许中途关闭
        lbl = ctk.CTkLabel(win, text=f"0%  {subtitle}", font=ctk.CTkFont(size=15, weight="bold"))
        lbl.pack(anchor='w', padx=20, pady=(14, 6))
        pb = ctk.CTkProgressBar(win, height=18)
        pb.pack(fill='x', padx=20)
        pb.set(0)
        win.update()

        def update(i, text=''):
            pct = min(i / total, 1.0) if total else 1.0
            pb.set(pct)
            lbl.configure(text=f"{int(pct * 100)}%  {text or subtitle}")
            try:
                win.update()
            except Exception:
                pass

        def close():
            try:
                win.destroy()
            except Exception:
                pass

        return win, update, close

    # ---------- 整理后 ----------
    def _toggle_done_sort(self):
        """切换整理后页排序升降序。"""
        self.done_sort_reverse = not self.done_sort_reverse
        self.sort_btn.configure(text="↓ 降序" if self.done_sort_reverse else "↑ 升序")
        self._scan_done()

    def _scan_done(self):
        """扫描目标目录里的文件夹。"""
        dest = self.dest_dir.get().strip()
        if not os.path.isdir(dest):
            messagebox.showwarning("提示", "目标目录不存在：" + dest)
            return
        self.done_items = scan_done_folders(dest, reverse=self.done_sort_reverse)
        self._refresh_done()
        self._log(f"整理后：扫描到 {len(self.done_items)} 个含图片的文件夹")
        self.status_var.set(f"整理后：{len(self.done_items)} 个文件夹")

    def _refresh_done(self):
        for w in self.done_scroll.winfo_children():
            w.destroy()
        kw = self.done_search_var.get().strip().lower()
        shown = [it for it in self.done_items if not kw or kw in it['name'].lower()]
        for it in shown:
            row = ctk.CTkFrame(self.done_scroll, corner_radius=6, height=32, fg_color=("gray90", "gray20"))
            row.pack(fill='x', padx=2, pady=2)
            row.pack_propagate(False)
            var = tk.BooleanVar(value=it.get('selected', False))
            ctk.CTkCheckBox(row, text="", variable=var, width=28, checkbox_width=18, checkbox_height=18,
                            command=lambda i=it, v=var: i.__setitem__('selected', v.get())).pack(side='left', padx=(8, 2))
            ctk.CTkLabel(row, text=it['name'][:40], font=ctk.CTkFont(size=12), width=380, anchor='w').pack(side='left', padx=4)
            ctk.CTkLabel(row, text=f"{it['count']} 张", font=ctk.CTkFont(size=12), width=70,
                         anchor='center', text_color=("#3a7ebf", "#5da9e9")).pack(side='left', padx=4)

    def _select_done_all(self, val):
        for it in self.done_items:
            it['selected'] = val
        self._refresh_done()

    def _rename_folder(self):
        """重命名选中的单个文件夹。"""
        sel = [x for x in self.done_items if x.get('selected')]
        if len(sel) != 1:
            messagebox.showwarning("提示", "重命名请只勾选 1 个文件夹。")
            return
        it = sel[0]
        win = ctk.CTkToplevel(self.root)
        win.title("重命名文件夹")
        win.geometry("420x160")
        win.resizable(False, False)
        win.transient(self.root)
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - 420) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - 160) // 2
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        ctk.CTkLabel(win, text="新文件夹名：", font=ctk.CTkFont(size=13)).pack(anchor='w', padx=20, pady=(16, 4))
        entry = ctk.CTkEntry(win, width=340, height=30, font=ctk.CTkFont(size=13))
        entry.pack(padx=20)
        entry.insert(0, it['name'])
        entry.select_range(0, 'end')
        result = {'name': None}
        def on_ok():
            result['name'] = entry.get().strip()
            win.destroy()
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill='x', padx=20, pady=(14, 0))
        ctk.CTkButton(btns, text="确定", width=80, height=30, command=on_ok).pack(side='right', padx=6)
        ctk.CTkButton(btns, text="取消", width=70, height=30, fg_color="transparent",
                      command=win.destroy).pack(side='right')
        entry.focus_set()
        win.grab_set()
        win.wait_window()
        new_name = result['name']
        if not new_name or new_name == it['name']:
            return
        if any(c in new_name for c in '\\/:*?"<>|'):
            messagebox.showerror("错误", "文件夹名不能包含 \\ / : * ? \" < > | 这些字符。")
            return
        dest = os.path.dirname(it['path'])
        target = os.path.join(dest, new_name)
        if os.path.exists(target):
            messagebox.showerror("错误", "同名文件夹已存在：" + new_name)
            return
        try:
            _, upd, close = self._progress_win("重命名中", 1, f"正在重命名 {it['name']}")
            upd(1, "已完成")
            os.rename(it['path'], target)
            # 更新内存数据（不重新扫描，避免卡顿），列表显示需手动点"刷新列表"
            it['name'] = new_name
            it['path'] = target
            close()
            self.status_var.set(f"已重命名：→ {new_name}（点『刷新列表』更新显示）")
            self._log(f"重命名文件夹：{it['name']} → {new_name}")
        except Exception as e:
            messagebox.showerror("错误", f"重命名失败：{e}")

    def _batch_rename(self):
        """多文件夹批量改名：对页面已勾选的文件夹统一加文字或删文字/字数。"""
        sel = [x for x in self.done_items if x.get('selected')]
        if len(sel) < 2:
            messagebox.showwarning("提示", "批量改名请先在整理后页勾选至少 2 个文件夹。")
            return
        modes = ['删编号字段', '删文字', '加文字-开头', '加文字-末尾', '删字数-开头', '删字数-末尾']
        result = {'ok': False, 'mode': modes[0], 'value': '', 'keep': False}
        win = ctk.CTkToplevel(self.root)
        win.title("批量改名")
        win.geometry("560x300")
        win.resizable(False, False)
        win.transient(self.root)
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - 560) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - 300) // 2
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        ctk.CTkLabel(win, text=f"批量改名（已勾选 {len(sel)} 个文件夹）",
                     font=ctk.CTkFont(size=15, weight="bold")).pack(anchor='w', padx=20, pady=(14, 8))
        row1 = ctk.CTkFrame(win, fg_color="transparent")
        row1.pack(fill='x', padx=20)
        ctk.CTkLabel(row1, text="方式：", font=ctk.CTkFont(size=12)).pack(side='left')
        mode_var = tk.StringVar(value=modes[0])
        ctk.CTkComboBox(row1, values=modes, variable=mode_var, width=150, height=28).pack(side='left', padx=6)
        ctk.CTkLabel(row1, text="文字/字数：", font=ctk.CTkFont(size=12)).pack(side='left', padx=(10, 4))
        entry = ctk.CTkEntry(row1, width=150, height=28, placeholder_text="删编号填 No-123，其它填文字/字数")
        entry.pack(side='left')
        preview = ctk.CTkLabel(win, text="", font=ctk.CTkFont(size=12),
                               text_color=("#3a7ebf", "#5da9e9"), justify='left', wraplength=470)
        preview.pack(anchor='w', padx=20, pady=(14, 4))
        # 选项：改名后仍保持选中（默认不勾选），方便继续改名
        v_keep = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(win, text="重命名后仍保持选中（方便继续改名）", variable=v_keep,
                        font=ctk.CTkFont(size=12), checkbox_width=18, checkbox_height=18).pack(anchor='w', padx=20, pady=(6, 0))

        def calc_name(name, mode, val):
            if mode == '删编号字段':
                # 输入模板如 No-123 / no-123：把其中的数字段替换为 \d+，自动识别同模式字段并删除（忽略大小写）
                pattern = re.sub(r'\d+', r'\\d+', re.escape(val))
                try:
                    out = re.sub(pattern, '', name, flags=re.I)
                except re.error:
                    return None
                out = re.sub(r'-{2,}', '-', out).strip('-')   # 合并多余连字符
                return out
            if mode == '删文字':
                return name.replace(val, '')
            if mode == '加文字-开头':
                return val + name
            if mode == '加文字-末尾':
                return name + val
            try:
                n = int(val)
            except ValueError:
                return None
            if n < 0:
                return None
            if mode == '删字数-开头':
                return name[n:]
            if mode == '删字数-末尾':
                return name[:len(name) - n] if n <= len(name) else ''
            return None

        def on_change(*_):
            m = mode_var.get()
            v = entry.get().strip()
            sample = sel[0]['name']
            out = calc_name(sample, m, v) if v else None
            preview.configure(text=(f"预览：{sample}  →  {out}"
                                    if out is not None else "预览：（输入文字或数字）"))

        mode_var.trace_add('write', on_change)
        entry.bind('<KeyRelease>', on_change)
        on_change()
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill='x', padx=20, pady=(16, 0))
        def on_ok():
            if not entry.get().strip():
                messagebox.showwarning("提示", "请输入文字或字数。", parent=win)
                return
            result.update(ok=True, mode=mode_var.get(), value=entry.get().strip(), keep=v_keep.get())
            win.destroy()
        ctk.CTkButton(btns, text="确定改名", width=100, height=32, command=on_ok).pack(side='right', padx=6)
        ctk.CTkButton(btns, text="取消", width=76, height=32, fg_color="transparent",
                      command=win.destroy).pack(side='right')
        entry.focus_set()
        win.grab_set()
        win.wait_window()
        if not result['ok']:
            return
        mode, val = result['mode'], result['value']
        keep = result['keep']
        if '删字数' in mode and (not val.isdigit() or int(val) < 1):
            messagebox.showerror("错误", "删除字数请输入正整数。")
            return
        done = skipped = 0
        _, upd, close = self._progress_win("批量改名中", len(sel), f"共 {len(sel)} 个文件夹")
        for i, it in enumerate(sel, 1):
            upd(i, f"正在改名：{it['name'][:20]}")
            new_name = calc_name(it['name'], mode, val)
            if not new_name or new_name == it['name'] or any(c in new_name for c in '\\/:*?"<>|'):
                skipped += 1
                continue
            parent = os.path.dirname(it['path'])
            target = os.path.join(parent, new_name)
            if os.path.exists(target):
                skipped += 1
                continue
            try:
                os.rename(it['path'], target)
                # 更新内存数据（不重新扫描，避免卡顿）；selected 保持不变
                old_name = it['name']
                it['name'] = new_name
                it['path'] = target
                done += 1
            except Exception:
                skipped += 1
        close()
        # keep 选项现在天然生效（不刷新→勾选保持）；刷新显示需手动点"刷新列表"
        tip = "（点『刷新列表』更新显示）" if done else ""
        if not keep and done:
            # 未勾选保持选中：把刚改名的项取消勾选（内存状态，显示待手动刷新）
            for it in sel:
                it['selected'] = False
        self.status_var.set(f"批量改名完成：成功 {done} 个，跳过 {skipped} 个 {tip}")
        self._log(f"批量改名（{mode} {val}）：成功 {done}，跳过 {skipped}")

    def _ask_fuse_options(self, n_folders, total, default_name):
        """融合确认弹窗：重命名框 + 两个勾选框（删除默认勾选，重命名默认不勾选）。
        返回 (新文件夹名, 删除原文件夹, 重命名排序) 或 None。"""
        result = {'ok': False, 'name': None, 'del_': True, 'rename': False}
        win = ctk.CTkToplevel(self.root)
        win.title("确认融合")
        win.geometry("460x320")
        win.resizable(False, False)
        win.transient(self.root)
        win.update_idletasks()
        x = self.root.winfo_x() + (self.root.winfo_width() - 460) // 2
        y = self.root.winfo_y() + (self.root.winfo_height() - 320) // 2
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        ctk.CTkLabel(win, text="确认融合", font=ctk.CTkFont(size=17, weight="bold")).pack(anchor='w', padx=20, pady=(14, 4))
        ctk.CTkLabel(win, text=f"将 {n_folders} 个文件夹（共 {total} 张）按图片内容去重后融合。",
                     font=ctk.CTkFont(size=12)).pack(anchor='w', padx=20, pady=(0, 10))
        ctk.CTkLabel(win, text="新文件夹名：", font=ctk.CTkFont(size=12)).pack(anchor='w', padx=20, pady=(0, 3))
        entry = ctk.CTkEntry(win, width=420, height=30, font=ctk.CTkFont(size=13))
        entry.pack(padx=20)
        entry.insert(0, default_name)
        v_del = tk.BooleanVar(value=True)    # 默认勾选删除要融合的文件夹
        v_ren = tk.BooleanVar(value=False)   # 默认不勾选重命名排序
        ctk.CTkCheckBox(win, text="删除要融合的文件夹", variable=v_del,
                        font=ctk.CTkFont(size=13), checkbox_width=18, checkbox_height=18).pack(anchor='w', padx=24, pady=(12, 4))
        ctk.CTkCheckBox(win, text="图片重命名排序 001-999", variable=v_ren,
                        font=ctk.CTkFont(size=13), checkbox_width=18, checkbox_height=18).pack(anchor='w', padx=24, pady=4)
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill='x', padx=20, pady=(14, 0))
        def on_ok():
            result.update(ok=True, name=entry.get().strip(), del_=v_del.get(), rename=v_ren.get())
            win.destroy()
        ctk.CTkButton(btns, text="确定融合", width=100, height=32, command=on_ok).pack(side='right', padx=6)
        ctk.CTkButton(btns, text="取消", width=76, height=32, fg_color="transparent",
                      command=win.destroy).pack(side='right')
        entry.focus_set()
        win.grab_set()
        win.wait_window()
        if not result['ok']:
            return None
        return result['name'] or default_name, result['del_'], result['rename']

    def _fuse_selected(self):
        """融合选中的文件夹：弹窗勾选删除原文件夹 / 重命名排序。"""
        sel = [x for x in self.done_items if x.get('selected')]
        if len(sel) < 2:
            messagebox.showwarning("提示", "请至少勾选 2 个文件夹进行融合。")
            return
        base_name = sel[0]['name']   # 保留第一个文件夹名，改图片数量P
        dest = self.dest_dir.get().strip()
        if not os.path.isdir(dest):
            messagebox.showerror("错误", "目标目录不存在。")
            return
        # 先去重算出实际张数，用于默认名里的数字P（同时缓存结果避免重复哈希）
        self.status_var.set("正在统计去重张数…")
        _, stat_upd, stat_close = self._progress_win("统计中", 1, "正在按内容去重统计…")
        prepared = unique_images(sel)
        stat_upd(1, "统计完成")
        stat_close()
        all_files, unique, _ = prepared
        total = len(all_files)
        default_name = f"{base_folder_name(base_name)}-{len(unique)}P"
        opts = self._ask_fuse_options(len(sel), total, default_name)
        if opts is None:
            return
        custom_name, del_orig, do_rename = opts
        if any(c in custom_name for c in '\\/:*?"<>|'):
            messagebox.showerror("错误", "文件夹名不能包含 \\ / : * ? \" < > | 这些字符。")
            return
        self.btn_run.configure(state='disabled')
        self.status_var.set("正在融合去重…")
        _, upd, close = self._progress_win("融合中", len(unique) + 1, f"共 {len(unique)} 张图片")
        def work():
            try:
                def prog(i, n):
                    self.root.after(0, lambda i=i, n=n: (upd(i, "正在融合去重"),
                                                         self.status_var.set(f"融合中 {i}/{n}")))
                out, orig, uniq, dup, deleted = fuse_folders(sel, dest, base_name, prog, del_orig, do_rename, custom_name, prepared)
                def done():
                    upd(len(unique) + 1, "已完成")
                    close()
                    extra = f"，已删除 {len(deleted)} 个原文件夹" if deleted else ""
                    ren = "已重排 001-999" if do_rename else "保留原文件名"
                    self.status_var.set(f"融合完成：{orig} → {uniq} 张（去重 {dup}），{ren}{extra}（点『刷新列表』更新显示）")
                    self._log(f"融合完成：{os.path.basename(out)}，{orig}→{uniq} 张，去重 {dup} 张，{ren}{extra}")
                self.root.after(0, done)
            except Exception as e:
                self.root.after(0, lambda: (close(), self.status_var.set(f"融合失败：{e}"), self._log(f"融合失败：{e}")))
            finally:
                self.root.after(0, lambda: self.btn_run.configure(state='normal'))
        threading.Thread(target=work, daemon=True).start()

    def _renumber_selected(self):
        """单个文件夹图片重排为 001-999。"""
        sel = [x for x in self.done_items if x.get('selected')]
        if len(sel) != 1:
            messagebox.showwarning("提示", "重排功能请只勾选 1 个文件夹。")
            return
        it = sel[0]
        if not messagebox.askokcancel("确认重排",
                                      f"将文件夹「{it['name']}」的 {it['count']} 张图片\n"
                                      f"重新命名为 001.jpg、002.jpg…（最多 999）？\n\n此操作直接修改原文件夹。"):
            return
        self.btn_run.configure(state='disabled')
        self.status_var.set("正在重排编号…")
        _, upd, close = self._progress_win("重排编号中", it['count'] + 1, f"共 {it['count']} 张图片")
        def work():
            try:
                def prog(i, n):
                    self.root.after(0, lambda i=i, n=n: (upd(i, "正在重排编号"),
                                                         self.status_var.set(f"重排中 {i}/{n}")))
                _, n = renumber_folder(it['path'], prog)
                def done():
                    upd(it['count'] + 1, "已完成")
                    close()
                    self.status_var.set(f"重排完成：{n} 张图片已编号 001-{n:03d}（点『刷新列表』更新显示）")
                    self._log(f"重排完成：{it['name']}，{n} 张")
                self.root.after(0, done)
            except Exception as e:
                self.root.after(0, lambda: (close(), self.status_var.set(f"重排失败：{e}"), self._log(f"重排失败：{e}")))
            finally:
                self.root.after(0, lambda: self.btn_run.configure(state='normal'))
        threading.Thread(target=work, daemon=True).start()

    def _pick_wall_dir(self):
        d = filedialog.askdirectory(initialdir=self.wall_dir.get(), title="选择壁纸目录")
        if d:
            self.wall_dir.set(d)
            save_settings(self.wall_dir.get(), self.config_path.get(), self.dest_dir.get())

    def _pick_dest_dir(self):
        d = filedialog.askdirectory(initialdir=self.dest_dir.get(), title="选择目标文件夹")
        if d:
            self.dest_dir.set(d)
            save_settings(self.wall_dir.get(), self.config_path.get(), self.dest_dir.get())

    def _pick_config(self):
        f = filedialog.askopenfilename(initialdir=os.path.dirname(self.config_path.get()),
                                       title="选择 config.json", filetypes=[("JSON", "*.json")])
        if f:
            self.config_path.set(f)

    def _open_dest(self):
        d = self.dest_dir.get()
        if os.path.isdir(d):
            os.startfile(d)
        else:
            messagebox.showwarning("提示", "目标文件夹不存在：\n" + d)

    def _open_log(self):
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), LOG_NAME)
        if os.path.isfile(p):
            os.startfile(p)
        else:
            messagebox.showinfo("提示", "还没有日志，先执行一次整理。")

    def _ensure_paths(self):
        """扫描/读分组前校验路径；找不到时重新自动识别并保存。返回是否全部有效。"""
        wall = self.wall_dir.get().strip()
        cfg = self.config_path.get().strip()
        wall_ok = bool(wall) and os.path.isdir(wall)
        cfg_ok = bool(cfg) and os.path.isfile(cfg)
        if wall_ok and cfg_ok:
            return True
        # 失效 → 重新探测
        self._log("[路径] 保存的壁纸目录或配置失效，正在重新自动识别…")
        new_wall, new_cfg = auto_detect_paths()
        if not wall_ok:
            self.wall_dir.set(new_wall)
            wall_ok = os.path.isdir(new_wall)
        if not cfg_ok:
            self.config_path.set(new_cfg)
            cfg_ok = os.path.isfile(new_cfg)
        save_settings(self.wall_dir.get(), self.config_path.get(), self.dest_dir.get())
        self._log(f"[路径] 重新识别：壁纸目录={self.wall_dir.get()}  配置={self.config_path.get()}")
        return wall_ok and cfg_ok

    def _load_groups(self):
        self._ensure_paths()
        self.playlists = load_playlists(self.config_path.get())
        names = ['全部', '主页'] + [p['title'] for p in self.playlists if p['title']]
        self.group_combo.configure(values=names)
        self.group_var.set('全部')
        self._log(f"读取到 {len(self.playlists)} 个播放列表：" + '、'.join(p['title'] for p in self.playlists))
        if self.items:
            wid2pl = {}
            for pl in self.playlists:
                for wid in pl['ids']:
                    wid2pl.setdefault(str(wid), []).append(pl['title'])
            for it in self.items:
                if not it.get('manual'):
                    it['group'] = '、'.join(wid2pl.get(it['id'], [])) or '（未分组）'
            self._refresh()

    def _scan(self):
        # 扫描前校验路径，失效则重新自动识别
        if not self._ensure_paths():
            messagebox.showerror("错误", "找不到 wallpaper 壁纸目录，请手动浏览选择。")
            return
        root_dir = self.wall_dir.get().strip()
        # 扫描后自动读取分组（配置文件行已移除，内部自动定位 config.json）
        self.playlists = load_playlists(self.config_path.get())
        names = ['全部', '主页'] + [p['title'] for p in self.playlists if p['title']]
        self.group_combo.configure(values=names)
        if self.group_var.get() not in names:
            self.group_var.set('全部')
        self._log(f"自动读取分组：{len(self.playlists)} 个（" + '、'.join(p['title'] for p in self.playlists) + "）")
        self._log(f"扫描中（只读文件头，pkg 不解码）：{root_dir}")
        data = scan_wallpapers(root_dir, self.playlists)
        manual = [x for x in self.items if x.get('manual')]
        self.items = data + manual
        # 标记已整理：按壁纸 id 查记录
        for it in self.items:
            it['done'] = it['id'] in self.done_records and not it.get('manual')
        self._refresh()
        n_dir = sum(1 for x in data if x['source'] == 'directories')
        n_pkg = sum(1 for x in data if x['source'] == 'pkg')
        msg = f"扫描完成：{len(data)} 个壁纸（directories {n_dir} / pkg {n_pkg}）"
        self.status_var.set(msg)
        self._log(msg)

    def _do_search(self):
        """点搜索按钮：取消防抖，立即刷新。"""
        if self._search_job is not None:
            try:
                self.root.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = None
        self._refresh()

    def _on_search_changed(self):
        """搜索防抖：连续输入时只刷新一次，避免卡顿。"""
        if self._search_job is not None:
            try:
                self.root.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = self.root.after(250, self._refresh)

    def _visible_items(self):
        kw = self.search_var.get().strip().lower()
        grp = self.group_var.get()
        out = []
        for it in self.items:
            if kw and kw not in it['title'].lower() and kw not in it['id'].lower():
                continue
            if grp == '主页':
                # 主页 = 不在任何软件内文件夹（播放列表）中的壁纸
                if it.get('manual') or '未分组' not in it.get('group', ''):
                    continue
            elif grp and grp != '全部' and grp not in it.get('group', ''):
                continue
            out.append(it)
        return out

    def _row_colors(self):
        """当前主题下行背景/文字色（原生 tk 控件用）。"""
        if self.theme == 'light':
            return {'bg': '#ffffff', 'fg': '#1f2937', 'group': '#2563eb',
                    'id': '#6b7280', 'done': '#16a34a', 'pkg': '#d97706'}
        return {'bg': '#2b2b2b', 'fg': '#e5e7eb', 'group': '#5da9e9',
                'id': '#9ca3af', 'done': '#4ade80', 'pkg': '#fbbf24'}

    def _draw_check(self, canvas, checked, c):
        """在 Canvas 上绘制勾选框：选中蓝底白勾（同上个版本），未选中灰色空框。"""
        canvas.delete('all')
        fill = '#3a7ebf' if checked else c['bg']
        outline = '#5da9e9' if checked else c['id']
        canvas.create_rectangle(2, 2, 16, 16, fill=fill, outline=outline, width=1)
        if checked:
            canvas.create_line(5, 9, 8, 12, 13, 5, fill='#ffffff', width=2)
        canvas._checked = checked

    def _make_row(self):
        """虚拟列表行工厂：创建一行控件，返回 (widgets, row_frame)。"""
        c = self._row_colors()
        row = tk.Frame(self.vlist.inner, height=self.vlist.ROW_H, bg=c['bg'])
        row.pack_propagate(False)
        var = tk.BooleanVar(value=False)
        chk_canvas = tk.Canvas(row, width=18, height=18, bg=c['bg'], highlightthickness=0, bd=0)
        chk_canvas.pack(side='left', padx=(6, 2))
        self._draw_check(chk_canvas, False, c)
        font = ("Microsoft YaHei UI", 10)
        l_title = tk.Label(row, text="", font=font, fg=c['fg'], bg=c['bg'], anchor='w', width=54)
        l_title.pack(side='left', padx=(4, 2))
        l_grp = tk.Label(row, text="", font=font, fg=c['group'], bg=c['bg'], anchor='center', width=16)
        l_grp.pack(side='left', padx=2)
        l_id = tk.Label(row, text="", font=font, fg=c['id'], bg=c['bg'], anchor='center', width=14)
        l_id.pack(side='left', padx=2)
        l_cnt = tk.Label(row, text="", font=font, fg=c['fg'], bg=c['bg'], anchor='center', width=7)
        l_cnt.pack(side='left', padx=2)
        l_src = tk.Label(row, text="", font=font, fg=c['fg'], bg=c['bg'], anchor='center', width=10)
        l_src.pack(side='left', padx=2)
        widgets = (row, var, (l_title, l_grp, l_id, l_cnt, l_src), chk_canvas)
        return widgets, row

    def _update_row(self, it, widgets):
        """虚拟列表行更新：把 item 数据填入已有行控件（复用）。"""
        row, var, (l_title, l_grp, l_id, l_cnt, l_src), chk_canvas = widgets
        c = self._row_colors()
        var.set(it.get('selected', False))
        self._draw_check(chk_canvas, var.get(), c)
        # 点击 canvas 切换勾选：回调绑定当前 item（复用时每次更新都重绑）
        chk_canvas.configure(cursor='hand2')
        def on_click(event=None, i=it, v=var, cv=chk_canvas):
            v.set(not v.get())
            self._draw_check(cv, v.get(), self._row_colors())
            self._on_check(i, v)
        chk_canvas.bind('<Button-1>', on_click)
        done = it.get('done', False)
        src = '已整理' if done else ('手动' if it.get('manual') else it['source'])
        title_text = ('[已整理] ' + it['title'])[:40] if done else it['title'][:40]
        l_title.configure(text=title_text, fg=c['done'] if done else c['fg'], bg=c['bg'])
        l_grp.configure(text=it.get('group', '')[:14], bg=c['bg'])
        l_id.configure(text=it['id'], bg=c['bg'])
        l_cnt.configure(text=str(it['count']), bg=c['bg'])
        l_src.configure(text=src,
                        fg=c['done'] if done else (c['pkg'] if src == 'pkg' else c['fg']), bg=c['bg'])
        row.configure(bg=c['bg'])

    def _refresh(self):
        """虚拟滚动：只把可见数据交给 vlist，控件数量恒定（约20个），瞬时完成。"""
        self.vlist.set_items(self._visible_items())

    def _on_check(self, item, var=None):
        if var is not None:
            item['selected'] = var.get()

    def _select_all(self, val):
        for it in self._visible_items():
            it['selected'] = val
        self._refresh()

    def _add_manual(self):
        paths = filedialog.askopenfilenames(
            title="多选图片", filetypes=[("图片文件", "*.jpg *.jpeg *.png *.bmp *.gif *.webp"), ("所有文件", "*.*")])
        if not paths:
            folder = filedialog.askdirectory(title="或选择图片文件夹")
            if not folder:
                return
            paths = [folder]
        groups = {}
        for p in paths:
            parent = p if os.path.isdir(p) else os.path.dirname(p)
            groups.setdefault(parent, []).append(p)
        for parent, files in groups.items():
            base = os.path.basename(parent.rstrip('\\/')) or parent
            n = sum(count_images(f) if os.path.isdir(f) else 1 for f in files)
            self.items.append({
                'id': '手动', 'dir': parent, 'title': base, 'name': clean_title(base, base),
                'subs': [], 'pkg': '', 'source': '手动', 'count': n, 'group': '手动项',
                'manual': True, 'manual_files': files, 'selected': False,
            })
        self._refresh()
        self.status_var.set(f"已添加 {len(groups)} 个手动项")

    def _on_drop(self, file):
        """pywinstyles 拖拽回调：逐文件调用。"""
        if not file:
            return
        file = str(file).strip('{}')
        if not file.lower().endswith('.pkg'):
            return
        if file not in self.drag_pkgs:
            self.drag_pkgs.append(file)
        self.drag_count.configure(text=f"拖入 pkg：{len(self.drag_pkgs)} 个")
        self._log("拖入 pkg：" + os.path.basename(file))
        self.status_var.set(f"已加入 {len(self.drag_pkgs)} 个待提取 pkg，点【开始整理】执行")

    def _pick_pkgs(self):
        paths = filedialog.askopenfilenames(title="选择 scene.pkg", filetypes=[("PKG 文件", "*.pkg")])
        for p in paths:
            if p not in self.drag_pkgs:
                self.drag_pkgs.append(p)
        self.drag_count.configure(text=f"拖入 pkg：{len(self.drag_pkgs)} 个")
        if paths:
            self._log("选择 pkg：" + '、'.join(os.path.basename(p) for p in paths))

    def _clear_drag(self):
        self.drag_pkgs.clear()
        self.drag_count.configure(text="拖入 pkg：0 个")

    # ---------- 执行 ----------
    def _run(self, execute=True):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("提示", "正在执行中，请稍候。")
            return
        dest = self.dest_dir.get().strip()
        if execute and not dest:
            messagebox.showerror("错误", "请先选择目标文件夹。")
            return
        # 只整理「当前搜索/分组结果」中被勾选的壁纸
        visible = self._visible_items()
        selected = [x for x in visible if x.get('selected', False)]
        if not selected and not self.drag_pkgs:
            messagebox.showinfo("提示", "当前结果中没有勾选的壁纸，也没有拖入 pkg。")
            return
        # 执行前弹窗确认整理份数
        n_wall = len(selected)
        n_pkg = len(self.drag_pkgs)
        grp = self.group_var.get()
        kw = self.search_var.get().strip()
        scope = f"分组：{grp}" + (f"  搜索：{kw}" if kw else "")
        msg = f"确认整理？（{scope}）\n\n"
        msg += f" • 勾选壁纸：{n_wall} 份\n"
        if n_pkg:
            msg += f" • 拖入 pkg：{n_pkg} 份\n"
        msg += f" • 模式：{'执行整理' if execute else '仅预览'}\n\n"
        msg += "确定后开始，取消则返回。"
        # 仅预览无副作用，不弹确认；执行整理才确认
        if execute and not messagebox.askokcancel("确认整理", msg):
            return
        self.btn_run.configure(state='disabled')
        self.worker = threading.Thread(target=self._worker, args=(selected, list(self.drag_pkgs), dest, execute), daemon=True)
        self.worker.start()

    def _worker(self, selected, drag_pkgs, dest, execute):
        from datetime import datetime
        lines = [f"==== 壁纸整理日志 {datetime.now():%Y-%m-%d %H:%M:%S} ====",
                 f"目标目录: {dest}", f"模式: {'执行' if execute else '预览'}", ""]
        ok = fail = 0
        used = {}
        done_map = {}   # id -> 整理后的文件夹名（用于标记已整理）
        if execute:
            os.makedirs(dest, exist_ok=True)

        def uniq(base):
            n = 1
            b = base
            while b in used:
                n += 1
                b = f"{base}_{n}"
            used[b] = 1
            return b

        for it in selected:
            try:
                if it.get('manual') and it.get('manual_files'):
                    files = it['manual_files']
                    final = uniq(f"{it['name']}-{len(files)}P")
                    if execute:
                        td = os.path.join(dest, final)
                        os.makedirs(td, exist_ok=True)
                        for i, f in enumerate(files, 1):
                            ext = os.path.splitext(f)[1].lower() or '.jpg'
                            os.replace(f, os.path.join(td, f"{i:02d}{ext}"))
                    lines.append(f"[完成] {final} ({len(files)}张) ← 手动项")
                    ok += 1
                elif it['source'] in ('files', '其他') and it.get('img_files'):
                    # files 文件夹 / 其他文件夹：按图片文件列表整理，重新编号
                    files = it['img_files']
                    final = uniq(f"{it['name']}-{len(files)}P")
                    if execute:
                        td = os.path.join(dest, final)
                        n = 1
                        while os.path.exists(td):
                            n += 1
                            td = os.path.join(dest, f"{final}_{n}")
                        os.makedirs(td, exist_ok=True)
                        for i, f in enumerate(files, 1):
                            ext = os.path.splitext(f)[1].lower() or '.jpg'
                            os.replace(f, os.path.join(td, f"{i:02d}{ext}"))
                    lines.append(f"[完成] {final} ({len(files)}张) ← {it['source']}")
                    if execute:
                        done_map[it['id']] = final
                    ok += 1
                elif it['source'] == 'directories' and it['subs']:
                    total = sum(c for _, c in it['subs'])
                    final = uniq(f"{it['name']}-{total}P")
                    if execute:
                        for sp, c in it['subs']:
                            t = os.path.join(dest, final)
                            n = 1
                            while os.path.exists(t):
                                n += 1
                                t = os.path.join(dest, f"{final}_{n}")
                            os.rename(sp, t)
                    lines.append(f"[完成] {final} ({total}张) ← directories")
                    if execute:
                        done_map[it['id']] = final
                    ok += 1
                elif it['source'] == 'pkg' and it['pkg']:
                    if execute:
                        n_img = pkg_count_media(it['pkg'])
                        final = uniq(f"{it['name']}-{n_img}P")
                        td = os.path.join(dest, final)
                        saved, stats = extract_pkg_media(it['pkg'], td)
                        done_map[it['id']] = final
                        media_info = f"图{stats['image']}/动{stats['animation']}/视{stats['video']}"
                        lines.append(f"[完成] {final} ({len(saved)}份: {media_info}) ← pkg提取")
                    else:
                        final = uniq(f"{it['name']}-{it['count']}P")
                        lines.append(f"[预览] {final} (~{it['count']}张) ← pkg提取")
                    ok += 1
                else:
                    lines.append(f"[跳过] {it['title']} : 无图片")
            except Exception as e:
                lines.append(f"[失败] {it['title']}: {e}")
                fail += 1
            self.root.after(0, lambda t=it['title']: self._log('处理: ' + t[:30]))

        for p in drag_pkgs:
            try:
                base = os.path.splitext(os.path.basename(p))[0]
                final = uniq(clean_title(base, base))
                if execute:
                    td = os.path.join(dest, final)
                    saved, stats = extract_pkg_media(p, td)
                    media_info = f"图{stats['image']}/动{stats['animation']}/视{stats['video']}"
                    lines.append(f"[完成] {final}/ ({len(saved)}份: {media_info}) ← 拖拽pkg")
                else:
                    n = pkg_count_media(p)
                    lines.append(f"[预览] {final}/ (~{n}张) ← 拖拽pkg")
                ok += 1
            except Exception as e:
                lines.append(f"[失败] 拖拽pkg {os.path.basename(p)}: {e}")
                fail += 1
            self.root.after(0, lambda n=os.path.basename(p): self._log('提取pkg: ' + n))

        lines += ["", f"结果: 成功 {ok}，失败 {fail}", ""]
        try:
            lp = os.path.join(os.path.dirname(os.path.abspath(__file__)), LOG_NAME)
            with open(lp, 'w', encoding='utf-8-sig') as f:
                f.write('\n'.join(lines))
        except Exception:
            pass
        self.root.after(0, lambda: self._done(ok, fail, execute, done_map))

    def _done(self, ok, fail, execute, done_map=None):
        self.btn_run.configure(state='normal')
        self.status_var.set(f"{'完成' if execute else '预览'}：成功 {ok}，失败 {fail}")
        self._log(f"{'执行' if execute else '预览'}完成：成功 {ok}，失败 {fail}")
        # 保存已整理记录并刷新列表标记
        if execute and done_map:
            self.done_records.update(done_map)
            save_done_records(self.done_records)
            for it in self.items:
                if it['id'] in done_map:
                    it['done'] = True
            self._refresh()


def resource_path(rel):
    """兼容 PyInstaller 打包后资源路径。"""
    base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def main():
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    # 设置窗口图标（非 Python 默认羽毛）
    try:
        ico = resource_path('app_icon.ico')
        if os.path.isfile(ico):
            root.iconbitmap(ico)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
