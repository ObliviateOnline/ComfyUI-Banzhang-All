"""Tela 安装、已有引擎扫描和版本选择。"""

import asyncio
import ctypes
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from http.client import HTTPException, IncompleteRead
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile

from aiohttp import web
import folder_paths
from server import PromptServer

from .._h3mc.csrf_guard import require_same_origin
from ..banzhang_ffmpeg import find_ffmpeg, find_ffprobe


BASELINE = "v0.5.18"
RELEASES = "https://github.com/sfumato-ai/tela/releases"
TAG = re.compile(r"v\d+\.\d+\.\d+")
CUSTOM_ID = re.compile(r"local-[0-9a-f]{16}")
PREFIX = "/banzhang/tela_runtime"
CHUNK = 64 * 1024
DOWNLOAD_TIMEOUT = 60
DOWNLOAD_RETRIES = 8
_lock = threading.RLock()
_job = {}
_release = {}


def _root():
    return Path(folder_paths.get_user_directory()).resolve() / "tools" / "tela"


def _roots():
    root = _root()
    old = Path(folder_paths.base_path).resolve().parent / "tools" / "tela"
    legacy = Path(folder_paths.models_dir).resolve().parent.parent / "tools" / "tela"
    return tuple(dict.fromkeys((root, old, legacy)))


def _valid_tag(tag):
    return isinstance(tag, str) and TAG.fullmatch(tag) is not None


def _read_selection():
    for root in _roots():
        try:
            state = json.loads((root / "selection.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(state, dict):
            return state
    return {}


def _custom_entries(settings):
    entries = settings.get("local")
    return entries if isinstance(entries, dict) else {}


def _exe(tag, settings=None):
    if _valid_tag(tag):
        for root in _roots():
            path = root / tag / "bin" / "tela.exe"
            if path.is_file():
                return path
    elif isinstance(tag, str) and CUSTOM_ID.fullmatch(tag):
        if settings is None:
            settings = _read_selection()
        entry = _custom_entries(settings).get(tag)
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            path = Path(entry["path"])
            if path.is_absolute() and path.name.lower() == "tela.exe" and path.is_file():
                return path
    return None


def _installed_tags():
    tags = {entry.name for root in _roots() for entry in root.glob("v*")
            if _valid_tag(entry.name) and (entry / "bin" / "tela.exe").is_file()}
    return sorted(tags, key=lambda tag: tuple(map(int, tag[1:].split("."))), reverse=True)


def _state(settings=None):
    if settings is None:
        settings = _read_selection()
    active = settings.get("active")
    previous = settings.get("previous")
    if not _exe(active, settings):
        active = next((tag for tag in (previous, BASELINE) if _exe(tag, settings)), None)
    if not active:
        active = next(iter(_installed_tags()), None)
    return active, previous if previous != active and _exe(previous, settings) else None


def resolve_executable():
    with _lock:
        exe = _exe(_state()[0])
    if not exe:
        raise ValueError("找不到 Tela。请在「Tela 三采引擎」节点安装或指定已有引擎目录。")
    return exe


def media_env():
    env = dict(os.environ, COMFYUI_MODELS=str(Path(folder_paths.models_dir).resolve()))
    directories = dict.fromkeys(str(Path(path).parent) for path in (find_ffmpeg(), find_ffprobe()) if path)
    env["PATH"] = os.pathsep.join([*directories, env.get("PATH", "")])
    return env


def _write_selection(settings):
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    target = root / "selection.json"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as file:
        temp = Path(file.name)
        json.dump(settings, file, ensure_ascii=False)
    try:
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def _select(tag, settings=None):
    if settings is None:
        settings = _read_selection()
    active, previous = _state(settings)
    settings.update(active=tag, previous=previous if tag == active else active)
    _write_selection(settings)


def _status(request):
    with _lock:
        settings = _read_selection()
        active, previous = _state(settings)
        local = {key: {"label": "自定义 " + str(entry.get("version", "Tela")),
                       "path": entry["path"] if _loopback(request) else ""}
                 for key, entry in _custom_entries(settings).items() if _exe(key, settings)}
        return {"active": active, "previous": previous, "installed": [*_installed_tags(), *local],
                "local": local, "job": dict(_job), "release": dict(_release),
                "install_dir": str(_root()) if _loopback(request) else ""}


def _run(command, *, env=None, cwd=None):
    return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=25,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _cuda_version_from_nvcuda():
    """直接向驱动 DLL 询问最高 CUDA 版本，不受 nvidia-smi 文本表头变更或 PATH 缺失影响。"""
    try:
        dll = ctypes.WinDLL("nvcuda.dll")
        version = ctypes.c_int(0)
        if dll.cuDriverGetVersion(ctypes.byref(version)) != 0 or version.value <= 0:
            return None
        return version.value // 1000, (version.value % 1000) // 10
    except (OSError, AttributeError):
        return None


def _parse_smi_cuda(text):
    # 兼容旧表头「CUDA Version:」与 621.x 新表头「CUDA UMD Version:」及后续同类变体。
    found = re.search(r"CUDA(?:\s+[A-Za-z0-9_-]+)?\s+Version:\s*(\d+)\.(\d+)", text or "")
    return (int(found[1]), int(found[2])) if found else None


def _variant():
    if platform.system() != "Windows" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise ValueError("节点安装目前支持 Windows x64。")
    smi = shutil.which("nvidia-smi") or str(Path(os.environ.get("ProgramFiles", "C:/Program Files"))
                                           / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
    version = None
    smi_missing = False
    smi_fail = None
    try:
        result = _run([smi])
    except OSError:
        smi_missing = True
    else:
        if result.returncode == 0:
            version = _parse_smi_cuda(result.stdout)
        else:
            brief = ((result.stderr or result.stdout or "").strip().splitlines() or [""])[0][:120]
            smi_fail = (result.returncode, brief)
    if version is None:
        version = _cuda_version_from_nvcuda()
    if version is None:
        if smi_missing:
            raise ValueError("未检测到 NVIDIA 驱动。请安装或更新驱动后重试。")
        if smi_fail is not None:
            code, brief = smi_fail
            detail = f"：{brief}" if brief else ""
            raise ValueError(f"无法读取 NVIDIA 驱动 CUDA 版本（nvidia-smi 退出码 {code}{detail}），请检查显卡驱动状态。")
        raise ValueError("未能从 NVIDIA 驱动识别 CUDA 版本，请检查显卡驱动或改用「使用已有引擎」。")
    if version < (12, 8):
        raise ValueError(
            f"当前 NVIDIA 驱动支持的最高 CUDA 为 {version[0]}.{version[1]}，"
            "需要支持 CUDA 12.8 或更高版本（请升级显卡驱动）。"
        )
    return "cu134" if version[0] >= 13 else "cu128"


def _official_open(url, *, timeout=20, headers=None, method="GET"):
    return urlopen(Request(url, headers={"User-Agent": "ComfyUI-Banzhang-Tela", **(headers or {})},
                           method=method), timeout=timeout)


def _asset(tag):
    """给出当前显卡对应的官方安装包地址；取不到大小时仍返回地址，供手动下载。"""
    try:
        variant = _variant()
    except ValueError:
        return None
    name = f"tela-windows-x86_64-{variant}.zip"
    url = f"{RELEASES}/download/{tag}/{name}"
    size = None
    for _ in range(3):
        try:
            with _official_open(url, timeout=30, method="HEAD") as response:
                size = int(response.headers.get("Content-Length") or 0) or None
            break
        except (OSError, HTTPException, ValueError):
            continue
    return {"name": name, "url": url, "size": size}


def _latest():
    with _official_open(f"{RELEASES}/latest") as response:
        address = urlsplit(response.geturl())
    prefix = "/sfumato-ai/tela/releases/tag/"
    tag = address.path.removeprefix(prefix)
    if address.hostname != "github.com" or not address.path.startswith(prefix) or not _valid_tag(tag):
        raise ValueError("未能识别 Tela 官方最新版本。")
    return tag


def _digest(tag, name):
    if tag == BASELINE:
        return {
            "tela-windows-x86_64-cu128.zip": "96b9c5c5c1f8bb78d15d07aadb275b71b65f72466a157b4b06fdb246732d030a",
            "tela-windows-x86_64-cu134.zip": "9a960327b4cab148c8aa9f29b33f75335f6301e6e092ef9924f7735ba2f79311",
        }[name]
    with _official_open(f"{RELEASES}/download/{tag}/SHA256SUMS.txt") as response:
        manifest = response.read(65536).decode("utf-8")
    for line in manifest.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise ValueError("官方校验文件没有这个 Windows 安装包的记录。")


def _progress(message, **values):
    with _lock:
        _job.update(message=message, **values)


def _duration(seconds):
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600} 小时 {seconds % 3600 // 60} 分"
    if seconds >= 60:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds} 秒"


def _partial_path(tag, name):
    # 半成品放在版本临时目录之外，安装失败或 ComfyUI 重启后仍可续传。
    folder = _root() / ".download"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{tag}-{name}.part"


def _net_note(exc, received):
    if isinstance(exc, TimeoutError):
        reason = "网络停顿超时"
    elif isinstance(exc, HTTPException):
        reason = "服务器提前断开连接"
    else:
        reason = "网络连接失败"
    kept = (f"已保留 {received / 1024**2:.1f} MB，再点安装会自动续传" if received
            else "再点安装会重新下载")
    return f"下载中断（{reason}）。{kept}；也可展开引擎管理，用官方地址手动下载后「使用已有引擎」。"


def _download(tag, name, archive, partial):
    digest = _digest(tag, name)
    url = f"{RELEASES}/download/{tag}/{name}"
    limit = 4 * 1024**3
    total = 0
    for attempt in range(DOWNLOAD_RETRIES):
        received = partial.stat().st_size if partial.is_file() else 0
        if received > limit:
            partial.unlink(missing_ok=True)
            received = 0
        headers = {"Range": f"bytes={received}-"} if received else {}
        try:
            with _official_open(url, timeout=DOWNLOAD_TIMEOUT, headers=headers) as response:
                resumed = bool(received) and response.status == 206
                if not resumed:
                    received = 0
                length = int(response.headers.get("Content-Length") or 0)
                span = re.search(r"/(\d+)\s*$", response.headers.get("Content-Range") or "")
                total = int(span[1]) if span else received + length
                if total > limit:
                    raise ValueError("安装包超过允许的大小。")
                _progress("正在继续下载官方安装包" if resumed else "正在下载官方安装包",
                          total=total, received=received)
                started = time.monotonic()
                base = received
                painted = started
                with partial.open("ab" if resumed else "wb") as output:
                    while True:
                        block = response.read(CHUNK)
                        if not block:
                            break
                        received += len(block)
                        if received > limit:
                            raise ValueError("安装包超过允许的大小。")
                        output.write(block)
                        now = time.monotonic()
                        if now - painted < 0.5:
                            continue
                        painted = now
                        speed = (received - base) / max(now - started, 1e-6)
                        note = ""
                        if speed > 0 and total > received:
                            note = (f" · {speed / 1024:.0f} KB/s · 剩余约 "
                                    f"{_duration((total - received) / speed)}")
                        _progress("正在下载官方安装包" + note, total=total, received=received)
                if total and received < total:
                    raise IncompleteRead(b"", total - received)
            break
        except (OSError, HTTPException) as exc:
            if isinstance(exc, HTTPError) and exc.code == 416:
                partial.unlink(missing_ok=True)
            if attempt + 1 >= DOWNLOAD_RETRIES:
                raise ValueError(_net_note(exc, received)) from exc
            _progress(f"下载中断，正在第 {attempt + 1} 次重试（{_net_note(exc, received)}）",
                      total=total, received=received)
            time.sleep(min(30, 2 ** (attempt + 1)))
    _progress("正在校验 SHA-256", total=total, received=received)
    checksum = hashlib.sha256()
    with partial.open("rb") as source:
        for block in iter(lambda: source.read(1024**2), b""):
            checksum.update(block)
    if checksum.hexdigest() != digest:
        partial.unlink(missing_ok=True)
        raise ValueError("安装包校验不通过，已删除下载文件，请重试。")
    partial.replace(archive)


def _extract(archive, dest):
    with ZipFile(archive) as package:
        infos = package.infolist()
        if sum(item.file_size for item in infos) > 8 * 1024**3:
            raise ValueError("安装包解压后的体积异常。")
        for item in infos:
            name = item.filename
            path = PurePosixPath(name)
            if ("\\" in name or ":" in name or path.is_absolute() or ".." in path.parts
                    or stat.S_ISLNK(item.external_attr >> 16)
                    or any(part.endswith((".", " ")) for part in path.parts)):
                raise ValueError("安装包包含不允许的文件路径。")
        package.extractall(dest)


def _probe(exe, tag=None):
    env = media_env()
    cwd = exe.parent.parent if exe.parent.name.lower() == "bin" else exe.parent
    version = _run([str(exe), "--version"], env=env, cwd=cwd)
    match = re.search(r"\bsfumato tela v?(\d+\.\d+\.\d+)\b", version.stdout, re.I)
    if version.returncode or not match or (tag and tag != "v" + match[1]):
        raise ValueError("Tela 未能启动或版本不符。请检查显卡驱动和 Windows 运行库。")
    version_tag = "v" + match[1]
    doctor = _run([str(exe), "doctor", "--json"], env=env, cwd=cwd)
    try:
        report = json.loads(doctor.stdout)
    except ValueError:
        # Windows 版在模型路径含本地编码字符时，JSON 输出可能失败。
        doctor = _run([str(exe), "doctor"], env=env, cwd=cwd)
        output = doctor.stdout
        if "tela doctor" not in output:
            raise ValueError("Tela 的环境检查未能完成。")
        report = {"gpu": {"ok": bool(re.search(r"\bgpu\s+[^\r\n]*\(sm_\d+\)", output))},
                  "media": {name: f"{name}=ok" in output for name in ("ffmpeg", "ffprobe")},
                  "models": {"missing_components": ["checkpoint"] if " | 0 checkpoints" in output else []}}
    gpu = report.get("gpu") or {}
    if not gpu.get("ok") or str(gpu.get("support", "")).lower() in ("unsupported", "unavailable"):
        raise ValueError("Tela 未检测到受支持的 NVIDIA 显卡。")
    media = report.get("media") or {}
    missing = [name for name in ("ffmpeg", "ffprobe") if not media.get(name)]
    components = (report.get("models") or {}).get("missing_components") or []
    if missing:
        return version_tag, "已通过引擎检查，缺少 " + "、".join(missing) + "，请先配置视频工具。"
    if components:
        names = {"checkpoint": "底模", "text_encoder": "文本编码器", "vae": "VAE"}
        return version_tag, "已通过引擎检查，未自动识别 " + "、".join(names.get(name, name) for name in components) + "。"
    return version_tag, "已通过引擎检查，可以选择底模和 LoRA。"


def _install(tag):
    try:
        variant = _variant()
        name = f"tela-windows-x86_64-{variant}.zip"
        asset = _asset(tag)
        with _lock:
            _release.update(asset=asset)
        root = _root()
        root.mkdir(parents=True, exist_ok=True)
        partial = _partial_path(tag, name)
        kept = partial.stat().st_size if partial.is_file() else 0
        if kept:
            _progress(f"继续下载（已保留 {kept / 1024**2:.1f} MB）", received=kept)
        with tempfile.TemporaryDirectory(prefix=".install-", dir=root) as temporary:
            temp = Path(temporary)
            archive = temp / "tela.zip"
            _download(tag, name, archive, partial)
            dest = temp / "engine"
            _progress("正在解压安装包")
            _extract(archive, dest)
            _progress("正在检查引擎和运行环境")
            _, message = _probe(dest / "bin" / "tela.exe", tag)
            with _lock:
                if (root / tag).exists():
                    raise ValueError("此版本的目标目录已存在。请保留现有目录并检查其中的 Tela 文件。")
                first = not _state()[0]
                dest.rename(root / tag)
                if first:
                    _select(tag)
        _progress("安装完成。" + message + ("" if first else " 可在节点选择此版本。"), status="done")
    except Exception as exc:
        _progress(f"安装失败：{exc}", status="error")


def _loopback(request):
    try:
        peer = ipaddress.ip_address(request.remote or "")
    except ValueError:
        return False
    return peer.is_loopback or bool(getattr(peer, "ipv4_mapped", None) and peer.ipv4_mapped.is_loopback)


def _scan_root(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请填写已解压的 Tela 文件夹路径。")
    folder = Path(value.strip().strip('"')).expanduser()
    if not folder.is_absolute():
        raise ValueError("请粘贴完整的文件夹路径。")
    folder = folder.resolve()
    if not folder.is_dir() or folder.parent == folder:
        raise ValueError("请选择已有的 Tela 文件夹，请勿填写磁盘根目录。")
    return folder


def _scan_folder(value):
    folder = _scan_root(value)
    results = []
    for directory, children, files in os.walk(folder, followlinks=False):
        directory = Path(directory)
        # Python 3.11 没有 Path.is_junction，仍需避开 Windows 联接目录造成的循环。
        kept = []
        for name in children:
            try:
                info = (directory / name).lstat()
            except OSError:
                continue
            linked = stat.S_ISLNK(info.st_mode) or (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            if not linked:
                kept.append(name)
        children[:] = kept
        for name in files:
            if name.lower() != "tela.exe":
                continue
            exe = directory / name
            if exe.is_file() and not exe.is_symlink():
                results.append(str(exe.relative_to(folder)))
    results.sort(key=lambda name: (len(Path(name).parts), name.casefold()))
    return {"folder": str(folder), "results": results}


def _register_custom(folder, relative):
    root = _scan_root(folder)
    if not isinstance(relative, str) or not relative:
        raise ValueError("请从扫描结果里选择一个 Tela 引擎。")
    path = Path(relative)
    exe = (root / path).resolve()
    if path.is_absolute() or ".." in path.parts or not exe.is_relative_to(root) or (
        exe.name.lower() != "tela.exe" or not exe.is_file()
    ):
        raise ValueError("找不到所选引擎，请重新扫描。")
    version, message = _probe(exe)
    key = "local-" + hashlib.sha256(os.path.normcase(str(exe)).encode("utf-8")).hexdigest()[:16]
    with _lock:
        settings = _read_selection()
        entries = _custom_entries(settings).copy()
        entries[key] = {"path": str(exe), "version": version}
        settings["local"] = entries
        _select(key, settings)
    return message


@PromptServer.instance.routes.get(PREFIX + "/status")
async def tela_status(request):
    return web.json_response(_status(request))


@PromptServer.instance.routes.post(PREFIX + "/manage")
@require_same_origin
async def tela_manage(request):
    if not _loopback(request):
        return web.json_response({"error": "请在运行 ComfyUI 的电脑上安装或切换 Tela。"}, status=403)
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Tela 请求格式无效。")
        action = data.get("action")
        if action == "check":
            tag = await asyncio.to_thread(_latest)
            asset = await asyncio.to_thread(_asset, tag)
            with _lock:
                _release.update(tag=tag, recommended=tag == BASELINE, asset=asset)
        elif action == "scan":
            result = await asyncio.to_thread(_scan_folder, data.get("folder"))
            return web.json_response(result)
        elif action == "use_custom":
            note = await asyncio.to_thread(_register_custom, data.get("folder"), data.get("relative"))
            return web.json_response({**_status(request), "note": note})
        elif action in ("install", "activate"):
            with _lock:
                tag = data.get("version")
                if action == "activate":
                    if not _exe(tag):
                        raise ValueError("这个 Tela 版本尚未安装。")
                    _select(tag)
                else:
                    if _job.get("status") == "running":
                        return web.json_response(_status(request))
                    if not _valid_tag(tag) or tag not in (BASELINE, _release.get("tag")):
                        raise ValueError("请先通过「检查更新」获取官方版本。")
                    if _exe(tag):
                        raise ValueError("此版本已安装，请直接选择。")
                    _job.clear()
                    _progress("正在检查 NVIDIA 驱动", version=tag, status="running", received=0, total=0)
                    threading.Thread(target=_install, args=(tag,), daemon=True).start()
        else:
            raise ValueError("Tela 操作无效。")
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(_status(request))
