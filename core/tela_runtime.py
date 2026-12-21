"""Tela 引擎安装与自动更新管理（始终使用最新已安装版本）。"""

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


def _exe(tag):
    if _valid_tag(tag):
        for root in _roots():
            path = root / tag / "bin" / "tela.exe"
            if path.is_file():
                return path
    return None


def _installed_tags():
    tags = {entry.name for root in _roots() for entry in root.glob("v*")
            if _valid_tag(entry.name) and (entry / "bin" / "tela.exe").is_file()}
    return sorted(tags, key=lambda tag: tuple(map(int, tag[1:].split("."))), reverse=True)


def _active_tag():
    return next(iter(_installed_tags()), None)


def resolve_executable():
    with _lock:
        exe = _exe(_active_tag())
    if not exe:
        raise ValueError("找不到 Tela。请在「Tela 三采引擎」节点点击安装。")
    return exe


def media_env():
    env = dict(os.environ, COMFYUI_MODELS=str(Path(folder_paths.models_dir).resolve()))
    directories = dict.fromkeys(str(Path(path).parent) for path in (find_ffmpeg(), find_ffprobe()) if path)
    env["PATH"] = os.pathsep.join([*directories, env.get("PATH", "")])
    return env


def _cleanup_old_versions(keep_tag):
    """安装新版成功后自动清理旧版 v* 目录与历史 selection.json，忽略短暂占用锁。"""
    for root in _roots():
        if not root.is_dir():
            continue
        for entry in root.glob("v*"):
            if entry.name == keep_tag or not _valid_tag(entry.name):
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
        try:
            (root / "selection.json").unlink(missing_ok=True)
        except OSError:
            pass


def _status(request):
    with _lock:
        installed = _installed_tags()
        active = installed[0] if installed else None
        return {"active": active, "installed": installed, "job": dict(_job), "release": dict(_release),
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
    return f"下载中断（{reason}）。{kept}；也可展开引擎管理，用官方地址手动下载后解压到安装位置目录。"


def _sha256_file(path):
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024**2), b""):
            checksum.update(block)
    return checksum.hexdigest()


def _download(tag, name, partial):
    digest = _digest(tag, name)
    url = f"{RELEASES}/download/{tag}/{name}"
    limit = 4 * 1024**3
    if partial.is_file():
        size = partial.stat().st_size
        if 0 < size <= limit:
            _progress("正在校验本地已下载的安装包", total=size, received=size)
            if _sha256_file(partial) == digest:
                return partial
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
    if _sha256_file(partial) != digest:
        partial.unlink(missing_ok=True)
        raise ValueError("安装包校验不通过，已删除下载文件，请重试。")
    return partial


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


def _move_dir(src, target):
    """Windows 杀软/索引短时占用会导致目录 rename 报 WinError 5，退避重试并在必要时复制兜底。"""
    delays = (0.3, 0.5, 0.8, 1.2, 1.8, 2.4)
    last_exc = None
    for delay in delays:
        try:
            src.rename(target)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(delay)
    try:
        src.rename(target)
        return
    except PermissionError as exc:
        last_exc = exc
    # 杀软通常以读共享打开新解压的 exe/dll（禁改名但允许读取），复制兜底可确保安装落地。
    try:
        shutil.copytree(src, target)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise last_exc


def _install(tag):
    try:
        variant = _variant()
        name = f"tela-windows-x86_64-{variant}.zip"
        asset = _asset(tag)
        with _lock:
            _release.update(asset=asset)
        root = _root()
        root.mkdir(parents=True, exist_ok=True)
        target = root / tag
        if target.exists():
            raise ValueError("此版本的目标目录已存在。请保留现有目录并检查其中的 Tela 文件。")
        partial = _partial_path(tag, name)
        kept = partial.stat().st_size if partial.is_file() else 0
        if kept:
            _progress(f"继续下载（已保留 {kept / 1024**2:.1f} MB）", received=kept)
        with tempfile.TemporaryDirectory(prefix=".install-", dir=root,
                                         ignore_cleanup_errors=True) as temporary:
            temp = Path(temporary)
            archive = _download(tag, name, partial)
            dest = temp / "engine"
            _progress("正在解压安装包")
            _extract(archive, dest)
            if not (dest / "bin" / "tela.exe").is_file():
                raise ValueError("安装包缺少 bin/tela.exe，安装已中止。")
            _progress("正在写入引擎目录")
            with _lock:
                if target.exists():
                    raise ValueError("此版本的目标目录已存在。请保留现有目录并检查其中的 Tela 文件。")
                _move_dir(dest, target)
        try:
            _progress("正在检查引擎和运行环境")
            _, message = _probe(target / "bin" / "tela.exe", tag)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        with _lock:
            _cleanup_old_versions(tag)
        partial.unlink(missing_ok=True)
        _progress(f"已更新并启用 {tag}（旧版已清理）。{message}", status="done")
    except Exception as exc:
        _progress(f"安装失败：{exc}", status="error")


def _loopback(request):
    try:
        peer = ipaddress.ip_address(request.remote or "")
    except ValueError:
        return False
    return peer.is_loopback or bool(getattr(peer, "ipv4_mapped", None) and peer.ipv4_mapped.is_loopback)


@PromptServer.instance.routes.get(PREFIX + "/status")
async def tela_status(request):
    return web.json_response(_status(request))


@PromptServer.instance.routes.post(PREFIX + "/manage")
@require_same_origin
async def tela_manage(request):
    if not _loopback(request):
        return web.json_response({"error": "请在运行 ComfyUI 的电脑上安装或更新 Tela。"}, status=403)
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
        elif action == "install":
            with _lock:
                tag = data.get("version")
                if _job.get("status") == "running":
                    return web.json_response(_status(request))
                if not _valid_tag(tag) or tag not in (BASELINE, _release.get("tag")):
                    raise ValueError("请先通过「检查更新」获取官方版本。")
                if _exe(tag):
                    _cleanup_old_versions(tag)
                    return web.json_response(_status(request))
                _job.clear()
                _progress("正在检查 NVIDIA 驱动", version=tag, status="running", received=0, total=0)
                threading.Thread(target=_install, args=(tag,), daemon=True).start()
        else:
            raise ValueError("Tela 操作无效。")
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(_status(request))
