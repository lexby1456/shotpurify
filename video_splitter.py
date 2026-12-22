#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
净镜 ShotPurify — 本地视频分镜净化工具
======================================

功能：
  1. 选择（或命令行传入）一个文件夹，自动递归找出所有视频（含子文件夹）；
  2. 对每个视频做镜头/分镜切分（基于场景变化检测，PySceneDetect）；
  3. 把每个分镜切成独立视频文件，连同分镜时间表 CSV 一起保存到本地；
     拆分镜时自动识别人脸（默认开启）：对每个镜头抽帧检测，发现人脸的分镜直接删除（不保存、不写入分镜表）。
     主窗口可取消勾选「识别人脸：…自动删除」关闭该功能；命令行可用 --keep-faces 关闭。
     全套流程（拆分镜 + 字幕模糊）同样默认启用人脸删除，窗口里也有对应勾选项。
  4. 视频特效 · 模糊字幕：主窗口点「视频特效：模糊字幕…」→ 多选视频 → 逐个在预览画面上
     框出字幕位置（可框多个区域、可拖动预览帧、可预览模糊效果）→ 选保存地址 → 批量按框选区域模糊，
     输出「<原视频名>_模糊.mp4」并生成「字幕模糊记录.csv」。
     逐个框选时自动沿用「上一个视频」的框：给 A 框好后，切到 B 会自动把 A 的框带成 B 的默认框
     （橙色虚线框）；B 可以不改直接用，也可以直接在画面上重新拖框替换成 B 自己的框。每个视频的框
     彼此独立，改 B 不会影响 A。也可点「套用上一个视频的框」手动带出、或取消勾选「自动沿用上一个视频的框」关闭。
  5. 全套流程（先拆分镜 + 再对分镜字幕模糊）：主窗口点「全套流程：分镜 + 模糊字幕…」（或运行
     `python video_splitter.py --pipeline` 直接打开）→ 选择视频文件夹（含子文件夹）→ 为每个源视频
     框选字幕位置（用户为每个源视频框好自己的字幕位置：默认沿用上一个视频的框，可逐个修改，各源视频独立）
     → 设置灵敏度（默认 85%）和保存地址 → 开始：逐个源视频先拆分镜，再把它切出来的所有分镜
     都按该源视频的字幕框做模糊（单个 ffmpeg 命令同时完成切分 + 模糊，保留音频），
     输出「<源视频名>_分镜/<源视频名>_shot_001.mp4」等已模糊分镜 + 每个视频的分镜信息 CSV + 全部分镜汇总 CSV。

用法：
  直接运行（双击或 `python video_splitter.py`）：
      打开窗口 → 先选择「视频文件夹」→ 再选择「分镜保存地址」→ 调整灵敏度（默认 85%）→ 开始分镜。
      分镜模式下点「视频特效：模糊字幕…」可打开字幕模糊窗口。

  命令行模式：
      python video_splitter.py --input "D:\\视频" --output "D:\\分镜输出" --sensitivity 85
      python video_splitter.py --input "D:\\视频" --output "D:\\分镜输出" --copy   # 无损快速切割

灵敏度（程度参数，默认 85）：
  数值越高 → 越敏感 → 分镜切得越细、段数越多；
  数值越低 → 越保守 → 只保留明显的大场景切换。
  映射到检测阈值：threshold = 50 × (1 − 灵敏度/100)，即 50% ≈ 阈值 25（接近官方默认 27.0），
  85% ≈ 阈值 7.5，100% ≈ 阈值 2。

依赖（启动时会自动检测运行环境）：
  依赖齐全 → 不弹任何提示，直接进入界面；
  缺少依赖 → 弹窗列出缺失项并询问是否自动安装；安装成功后自动进入界面，选「否」则退出。
  pip install scenedetect opencv-python imageio-ffmpeg
  - scenedetect：场景/镜头切换检测
  - opencv-python：无 ffmpeg 时的兜底切分
  - imageio-ffmpeg：自带 ffmpeg 可执行文件，用于精确切分并保留音频
"""

from __future__ import annotations

import argparse
import base64
import csv
import importlib.util
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

# --------------------------------------------------------------------------- #
# 常量与配置
# --------------------------------------------------------------------------- #

APP_TITLE = "净镜 ShotPurify"
DEFAULT_SENSITIVITY = 85.0

VIDEO_EXTS = {
    ".mp4", ".mov", ".mkv", ".avi", ".flv", ".wmv", ".m4v",
    ".webm", ".ts", ".mpg", ".mpeg", ".3gp", ".m2ts",
}

REQUIRED_PACKAGES = {
    "scenedetect": "scenedetect",
    "cv2": "opencv-python",
    "imageio_ffmpeg": "imageio-ffmpeg",
}


def apply_window_icon(win, tk_module) -> None:
    """给 Tk 窗口设置应用图标（脚本同目录 assets/icon.png；找不到就忽略）。"""
    try:
        base_dir = Path(__file__).resolve().parent
        for rel in ("assets/icon.png", "icon.png"):
            p = base_dir / rel
            if not p.exists():
                continue
            img = tk_module.PhotoImage(data=base64.b64encode(p.read_bytes()).decode("ascii"))
            win.iconphoto(True, img)
            win._app_icon_ref = img  # 保持引用，避免被垃圾回收
            return
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #

def sensitivity_to_threshold(sensitivity: float) -> float:
    """把 0–100 的灵敏度换算为 ContentDetector 阈值（阈值越小越敏感）。"""
    s = max(0.0, min(100.0, float(sensitivity)))
    return round(max(2.0, 50.0 * (1.0 - s / 100.0)), 2)


def format_timecode(seconds: float) -> str:
    """秒 → HH:MM:SS.mmm"""
    seconds = max(0.0, float(seconds))
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def find_videos(root: Path) -> list[Path]:
    """递归查找 root 下所有视频文件，按相对路径排序。"""
    found: list[Path] = []
    for p in root.rglob("*"):
        try:
            if not p.is_file():
                continue
            if p.suffix.lower() not in VIDEO_EXTS:
                continue
            # 跳过隐藏文件/隐藏目录（如 .git、.Trash）
            rel_parts = p.relative_to(root).parts
            if any(part.startswith(".") for part in rel_parts[:-1]):
                continue
            if p.name.startswith("."):
                continue
            found.append(p)
        except OSError:
            continue
    found.sort(key=lambda x: str(x.relative_to(root)).lower())
    return found


def unique_dir(base: Path) -> Path:
    """如果目标目录已存在且有内容，则自动追加 _2、_3… 避免覆盖旧分镜。"""
    if not base.exists():
        return base
    if base.is_dir() and not any(base.iterdir()):
        return base
    i = 2
    while True:
        cand = base.with_name(f"{base.name}_{i}")
        if not cand.exists():
            return cand
        i += 1


def resolve_ffmpeg() -> str | None:
    """优先用 imageio-ffmpeg 自带的 ffmpeg，其次用系统 PATH 里的 ffmpeg。"""
    try:
        import imageio_ffmpeg  # type: ignore
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


# --------------------------------------------------------------------------- #
# 依赖检查 / 自动安装
# --------------------------------------------------------------------------- #

def missing_packages() -> list[str]:
    missing = []
    for module_name, pip_name in REQUIRED_PACKAGES.items():
        if importlib.util.find_spec(module_name) is None:
            missing.append(pip_name)
    return missing


def install_packages(packages: list[str], log) -> bool:
    """用当前 Python 的 pip 安装依赖，返回是否成功。"""
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", *packages]
    log(f"正在安装依赖：{' '.join(packages)} …")
    log("命令：" + " ".join(cmd))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        log(f"安装依赖失败：{exc}")
        return False
    if proc.returncode != 0:
        log("安装依赖失败，pip 输出如下：")
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        for line in tail[-15:]:
            log("  " + line)
        return False
    importlib.invalidate_caches()
    still = missing_packages()
    if still:
        log("安装命令已执行，但仍缺少：" + ", ".join(still))
        return False
    log("依赖安装完成。")
    return True


def ensure_dependencies_gui() -> bool:
    """启动时检测运行环境（依赖是否齐全）：
    - 依赖齐全：不弹任何提示框，直接返回 True，直接进入界面；
    - 缺少依赖：弹窗列出缺失项并询问用户是否自动安装，安装成功返回 True 后进入界面；
      用户选择不装或安装失败返回 False，由调用方退出程序。
    """
    missing = missing_packages()
    if not missing:
        return True

    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.withdraw()
    try:
        desc_map = {
            "scenedetect": "scenedetect —— 镜头切换检测（拆分镜）",
            "opencv-python": "opencv-python —— 画面读取 / 无 ffmpeg 时兜底切分",
            "imageio-ffmpeg": "imageio-ffmpeg —— 自带 ffmpeg，用于精确切分并保留音频",
        }
        lines = "\n".join("  · " + desc_map.get(p, p) for p in missing)
        manual_cmd = f'"{sys.executable}" -m pip install ' + " ".join(missing)
        ok = messagebox.askyesno(
            APP_TITLE,
            "启动前检测到运行环境缺少以下依赖：\n\n"
            f"{lines}\n\n"
            "是否现在自动安装？（需要联网，使用当前 Python 的 pip）\n\n"
            "选「否」将退出程序。",
            parent=root,
        )
        if not ok:
            messagebox.showinfo(
                APP_TITLE,
                "未安装依赖，程序退出。\n\n之后可手动在命令行执行：\n  " + manual_cmd,
                parent=root,
            )
            return False

        # 安装进度窗口（安装期间界面保持响应）
        win = tk.Toplevel(root)
        win.title(APP_TITLE)
        win.geometry("580x200")
        win.resizable(False, False)
        try:
            win.transient(root)
            win.grab_set()
            win.protocol("WM_DELETE_WINDOW", lambda: None)
        except Exception:
            pass
        ttk.Label(win, text="正在安装运行依赖，请稍候…",
                  font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
        ttk.Label(
            win,
            text="需要安装：" + "、".join(missing) + "\n（需要联网；安装完成后会自动进入界面）",
            justify="left",
        ).pack(anchor="w", padx=16)
        bar = ttk.Progressbar(win, mode="indeterminate")
        bar.pack(fill="x", padx=16, pady=(10, 6))
        msg_var = tk.StringVar(value="准备安装…")
        ttk.Label(win, textvariable=msg_var, foreground="#555555", wraplength=540,
                  justify="left").pack(anchor="w", padx=16)
        bar.start(12)

        msg_q: "queue.Queue[str]" = queue.Queue()
        result = {"ok": False}

        def worker():
            try:
                result["ok"] = bool(install_packages(missing, lambda t: msg_q.put(t)))
            except Exception as exc:  # noqa: BLE001
                msg_q.put(f"安装依赖出错：{exc}")
                result["ok"] = False

        th = threading.Thread(target=worker, daemon=True)
        th.start()
        while th.is_alive():
            try:
                while True:
                    msg_var.set(msg_q.get_nowait())
            except queue.Empty:
                pass
            try:
                root.update()
            except tk.TclError:
                break
            time.sleep(0.05)
        try:
            while True:
                msg_var.set(msg_q.get_nowait())
        except queue.Empty:
            pass
        bar.stop()
        try:
            win.grab_release()
            win.destroy()
        except Exception:
            pass
        if result["ok"]:
            return True
        messagebox.showerror(
            APP_TITLE,
            "依赖安装失败，无法进入界面。\n\n可以手动在命令行执行：\n  " + manual_cmd +
            "\n\n装好后再重新运行本程序。",
            parent=root,
        )
        return False
    finally:
        try:
            root.destroy()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 分镜检测
# --------------------------------------------------------------------------- #

@dataclass
class Shot:
    index: int
    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def detect_shots(video_path: Path, threshold: float) -> tuple[list[Shot], float]:
    """检测单个视频的分镜边界，返回 (镜头列表, 视频总时长秒)。"""
    from scenedetect import ContentDetector, SceneManager, open_video  # type: ignore

    video = open_video(str(video_path))
    fps = float(video.frame_rate or 30.0)
    duration = 0.0
    try:
        if video.duration is not None:
            duration = float(video.duration.seconds)
    except Exception:
        duration = 0.0

    manager = SceneManager()
    # 最短镜头：约 0.4 秒，避免把一次闪烁切成一个分镜
    min_scene_len = max(3, int(round(fps * 0.4)))
    manager.add_detector(ContentDetector(threshold=float(threshold), min_scene_len=min_scene_len))
    manager.detect_scenes(video, show_progress=False)
    scene_list = manager.get_scene_list()

    raw: list[tuple[float, float]] = []
    for start_tc, end_tc in scene_list:
        try:
            s = float(start_tc.seconds)
        except Exception:
            s = float(start_tc.get_seconds())
        try:
            e = float(end_tc.seconds)
        except Exception:
            e = float(end_tc.get_seconds())
        raw.append((s, e))

    if not raw:
        if duration <= 0:
            duration = 0.0
        raw = [(0.0, duration)]

    # 规整：从 0 开始、首尾相接、过滤无效片段
    total = duration if duration > 0 else raw[-1][1]
    cleaned: list[tuple[float, float]] = []
    cursor = 0.0
    for i, (s, e) in enumerate(raw):
        s = 0.0 if i == 0 else max(cursor, s)
        e = total if i == len(raw) - 1 else min(total, e)
        if e - s <= 0.02:
            continue
        cleaned.append((round(s, 3), round(e, 3)))
        cursor = e
    if not cleaned:
        cleaned = [(0.0, round(total, 3))]

    shots = [Shot(i + 1, s, e) for i, (s, e) in enumerate(cleaned)]
    return shots, total


# --------------------------------------------------------------------------- #
# 分镜切割
# --------------------------------------------------------------------------- #

def cut_with_ffmpeg(ffmpeg: str, src: Path, start: float, duration: float, dst: Path, copy_mode: bool) -> None:
    """用 ffmpeg 切出一个分镜。copy_mode=True 时无损快切（关键帧对齐）。"""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if copy_mode:
        cmd += [
            "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
            "-c", "copy", "-avoid_negative_ts", "make_zero",
            "-map", "0:v:0", "-map", "0:a?",
        ]
    else:
        cmd += [
            "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
            "-map", "0:v:0", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
        ]
    cmd.append(str(dst))
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not dst.exists():
        raise RuntimeError((proc.stderr or proc.stdout or "ffmpeg 执行失败").strip()[-400:])


def cut_with_opencv(src: Path, start: float, duration: float, dst: Path) -> None:
    """无 ffmpeg 时的兜底方案：用 OpenCV 逐帧写出分镜（无音频，重新编码）。"""
    import cv2  # type: ignore

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError("OpenCV 无法打开视频")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    writer = cv2.VideoWriter(str(dst), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0)
    end_ms = (start + duration) * 1000.0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if cap.get(cv2.CAP_PROP_POS_MSEC) > end_ms + 1000.0 / max(fps, 1):
                break
            writer.write(frame)
    finally:
        writer.release()
        cap.release()
    if not dst.exists() or dst.stat().st_size == 0:
        raise RuntimeError("OpenCV 写出分镜失败")


# --------------------------------------------------------------------------- #
# 批处理主流程
# --------------------------------------------------------------------------- #

def process_all(
    input_dir: Path,
    output_dir: Path,
    sensitivity: float,
    copy_mode: bool,
    log,
    progress=None,
    cancel_event: threading.Event | None = None,
    remove_faces: bool = True,
) -> dict:
    """扫描 input_dir 下全部视频并切分，结果写入 output_dir。返回统计信息。

    remove_faces=True（默认）时，拆分镜前会先对每个镜头抽帧识别人脸，
    发现人脸的镜头直接删除（不保存为分镜视频，也不写入分镜表）。
    """
    cancel_event = cancel_event or threading.Event()
    threshold = sensitivity_to_threshold(sensitivity)

    log(f"视频文件夹：{input_dir}")
    log(f"保存地址：{output_dir}")
    log(f"分割灵敏度：{sensitivity:g}%  →  画面变化检测阈值：{threshold}（阈值越小切得越细）")
    log(f"切割方式：{'快速无损（关键帧对齐）' if copy_mode else '精确切割（重新编码，保留音频）'}")
    log("人脸识别：" + ("开启（发现人脸的分镜会被删除、不保存）" if remove_faces else "关闭（保留含人脸的分镜）"))
    log("-" * 72)

    videos = find_videos(input_dir)
    if not videos:
        log("没有在所选文件夹（含子文件夹）中找到视频文件。")
        return {"videos": 0, "shots": 0, "failed": 0, "faces_removed": 0,
                "output_dir": str(output_dir), "canceled": False}

    output_dir.mkdir(parents=True, exist_ok=True)
    total_videos = len(videos)
    log(f"共找到 {total_videos} 个视频，开始分镜检测…")

    ffmpeg = resolve_ffmpeg()
    if ffmpeg is None:
        log("提示：未找到 ffmpeg，将使用 OpenCV 兜底切割（无音频、速度较慢）。建议安装 imageio-ffmpeg。")
    if remove_faces and _get_face_cascade() is None:
        log("提示：无法加载人脸检测模型，将跳过人脸识别。")

    all_rows: list[list[str]] = []
    total_shots = 0
    faces_removed = 0
    failed = 0
    started = time.time()
    canceled = False

    # 预估进度总量：先检测、后切割，用「视频数 × 2」粗略表示阶段推进
    done_units = 0.0
    total_units = float(total_videos * 2)

    def report_progress(label: str):
        if progress:
            progress(min(1.0, done_units / total_units) if total_units else 1.0, label)

    for v_idx, video_path in enumerate(videos, start=1):
        if cancel_event.is_set():
            canceled = True
            log("已停止：用户取消。")
            break

        rel = video_path.relative_to(input_dir)
        log(f"[{v_idx}/{total_videos}] 分析：{rel}")

        try:
            shots, duration = detect_shots(video_path, threshold)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            log(f"   × 检测失败：{exc}")
            done_units += 2
            report_progress(f"已完成 {v_idx}/{total_videos}（失败：{video_path.name}）")
            continue

        done_units += 1
        report_progress(f"已检测 {v_idx}/{total_videos}：{video_path.name}")

        if len(shots) == 1 and shots[0].duration <= 0.05:
            failed += 1
            log("   × 跳过：无法读取视频时长。")
            continue

        # 输出目录：镜像输入文件夹结构，每个视频一个「<视频名>_分镜」目录
        out_sub = unique_dir(output_dir / rel.parent / f"{video_path.stem}_分镜")
        out_sub.mkdir(parents=True, exist_ok=True)

        log(f"   时长 {duration:.2f}s，检出 {len(shots)} 个分镜 → {out_sub}")

        rows: list[list[str]] = []
        shot_ok = 0
        video_faces_removed = 0
        face_scanner = FaceScanner(video_path) if remove_faces else None
        if face_scanner is not None and not face_scanner.available:
            face_scanner.close()
            face_scanner = None
        try:
            for i, shot in enumerate(shots, start=1):
                if cancel_event.is_set():
                    canceled = True
                    break
                # 人脸识别：发现人脸的分镜直接删除（不切割、不保存）
                if face_scanner is not None:
                    try:
                        has_face = face_scanner.has_face(shot.start, shot.duration)
                    except Exception as exc:  # noqa: BLE001
                        log(f"   ! 分镜 {i:03d} 人脸识别异常，已跳过该分镜的人脸检查：{exc}")
                        has_face = False
                    if has_face:
                        faces_removed += 1
                        video_faces_removed += 1
                        log(f"    - 分镜 {i:03d}（{shot.start:.1f}–{shot.end:.1f}s）检测到人脸 → 已删除（不保存）")
                        continue
                out_name = f"{video_path.stem}_shot_{i:03d}.mp4"
                out_file = out_sub / out_name
                try:
                    if ffmpeg:
                        cut_with_ffmpeg(ffmpeg, video_path, shot.start, shot.duration, out_file, copy_mode)
                    else:
                        cut_with_opencv(video_path, shot.start, shot.duration, out_file)
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    log(f"   ! 分镜 {i:03d} 切割失败（{shot.start:.1f}–{shot.end:.1f}s）：{exc}")
                    continue

                shot_ok += 1
                rows.append([
                    str(i),
                    f"{shot.start:.3f}", f"{shot.end:.3f}", f"{shot.duration:.3f}",
                    format_timecode(shot.start), format_timecode(shot.end),
                    out_name,
                ])
                done_units = max(done_units, (v_idx - 1) * 2 + 1 + (i / max(1, len(shots))))
                report_progress(f"[{v_idx}/{total_videos}] {video_path.name}  {i}/{len(shots)}")
        finally:
            if face_scanner is not None:
                face_scanner.close()

        if video_faces_removed:
            log(f"    × 该视频有 {video_faces_removed} 个镜头检测到人脸，已删除；保留 {shot_ok} 个分镜")

        # 单个视频的分镜表
        if rows:
            csv_path = out_sub / f"{video_path.stem}_分镜信息.csv"
            write_csv(csv_path, rows)
            total_shots += shot_ok
        elif shot_ok == 0 and not canceled:
            # 所有镜头都含人脸被删除：不留下空目录
            try:
                out_sub.rmdir()
            except OSError:
                pass

        # 汇总表用相对路径记录文件位置
        try:
            folder_rel = out_sub.relative_to(output_dir).as_posix()
        except ValueError:
            folder_rel = str(out_sub)
        for r in rows:
            all_rows.append([str(rel.as_posix()), *r[:6], f"{folder_rel}/{r[6]}"])

        if canceled:
            log("已停止：用户取消。")
            break

        done_units = float(v_idx * 2)
        report_progress(f"已完成 {v_idx}/{total_videos}：{video_path.name}")

    # 汇总 CSV
    if all_rows:
        summary_path = output_dir / "全部分镜汇总.csv"
        write_csv(summary_path, all_rows)
    else:
        summary_path = None

    elapsed = time.time() - started
    log("-" * 72)
    face_txt = f"，删除含人脸镜头 {faces_removed} 段" if remove_faces else ""
    log(f"完成：处理视频 {total_videos if not canceled else done_units / 2:.0f} 个，生成分镜 {total_shots} 段{face_txt}，失败 {failed} 项，用时 {elapsed:.1f} 秒。")
    if summary_path:
        log(f"汇总表：{summary_path}")
    log(f"保存位置：{output_dir}")
    if canceled:
        log("（任务被中途取消，以上为已生成的部分）")

    return {
        "videos": total_videos,
        "shots": total_shots,
        "faces_removed": faces_removed,
        "failed": failed,
        "output_dir": str(output_dir),
        "canceled": canceled,
        "summary": str(summary_path) if summary_path else "",
    }


SHOT_VIDEO_HEADER = ["分镜序号", "开始时间(秒)", "结束时间(秒)", "时长(秒)",
                     "开始时间码", "结束时间码", "分镜文件"]
SHOT_SUMMARY_HEADER = ["来源视频(相对路径)", "分镜序号", "开始时间(秒)", "结束时间(秒)", "时长(秒)",
                       "开始时间码", "结束时间码", "分镜文件(相对保存目录)"]
BLUR_RECORD_HEADER = ["原视频", "视频时长(秒)", "模糊区域(x,y,w,h)", "输出文件", "状态"]
PIPELINE_VIDEO_HEADER = ["分镜序号", "开始时间(秒)", "结束时间(秒)", "时长(秒)",
                         "开始时间码", "结束时间码", "分镜文件", "模糊区域(x,y,w,h)", "字幕处理"]
PIPELINE_SUMMARY_HEADER = ["来源视频(相对路径)", "分镜序号", "开始时间(秒)", "结束时间(秒)", "时长(秒)",
                           "开始时间码", "结束时间码", "分镜文件(相对保存目录)", "模糊区域(x,y,w,h)", "字幕处理"]


def write_csv(path: Path, rows: list[list[str]], header: list[str] | None = None) -> None:
    # utf-8-sig：Excel 直接打开不乱码
    if header is None:
        header = SHOT_SUMMARY_HEADER if path.name == "全部分镜汇总.csv" else SHOT_VIDEO_HEADER
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


# --------------------------------------------------------------------------- #
# 视频特效：按框选区域模糊字幕
# --------------------------------------------------------------------------- #

@dataclass
class VideoInfo:
    width: int
    height: int
    fps: float
    duration: float


def probe_video_info(video_path: Path) -> VideoInfo | None:
    """读取视频首帧来确定实际画面尺寸（自动考虑旋转），并估算时长。"""
    try:
        import cv2  # type: ignore
    except Exception:
        return None
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        ok, frame = cap.read()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        n = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        duration = n / fps if fps > 0.01 and n > 0 else 0.0
        return VideoInfo(int(w), int(h), fps, float(duration))
    finally:
        cap.release()


def read_video_frame(video_path: Path, seconds: float):
    """用 OpenCV 读取指定时间点的一帧（BGR ndarray）；失败返回 None。"""
    import cv2  # type: ignore
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        if seconds > 0:
            cap.set(cv2.CAP_PROP_POS_MSEC, float(seconds) * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
        return frame if ok and frame is not None else None
    finally:
        cap.release()


# --------------------------------------------------------------------------- #
# 人脸识别（拆分镜时删除含人脸的镜头）
# --------------------------------------------------------------------------- #

_FACE_CASCADE_CACHE = None


def _get_face_cascade():
    """加载 OpenCV 自带的 Haar 正脸检测器（无需额外依赖/模型下载）；失败返回 None。"""
    global _FACE_CASCADE_CACHE
    if _FACE_CASCADE_CACHE is not None:
        return _FACE_CASCADE_CACHE or None
    cascade = None
    try:
        import cv2  # type: ignore
        base = Path(cv2.data.haarcascades)
        for xml in ("haarcascade_frontalface_default.xml", "haarcascade_frontalface_alt2.xml"):
            p = base / xml
            if not p.exists():
                continue
            c = cv2.CascadeClassifier(str(p))
            if not c.empty():
                cascade = c
                break
    except Exception:
        cascade = None
    # 用 False 表示“尝试过但不可用”，避免每帧重复加载
    _FACE_CASCADE_CACHE = cascade if cascade is not None else False
    return cascade


class FaceScanner:
    """在源视频的指定时间段内抽帧识别人脸。

    同一个视频复用一次 VideoCapture（避免每个分镜、每帧反复打开文件）。
    """

    MAX_SAMPLES = 8

    def __init__(self, video_path: Path):
        import cv2  # type: ignore
        self.cv2 = cv2
        self.cap = cv2.VideoCapture(str(video_path))
        self.ok = self.cap.isOpened()
        self.cascade = _get_face_cascade() if self.ok else None
        self.available = bool(self.ok and self.cascade is not None and not self.cascade.empty())
        try:
            self.width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)) if self.ok else 0
            self.height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) if self.ok else 0
        except Exception:
            self.width, self.height = 0, 0

    def close(self) -> None:
        try:
            self.cap.release()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def has_face(self, start: float, duration: float) -> bool:
        """时间段内任意一帧检出人脸即返回 True。"""
        if not self.available:
            return False
        cv2 = self.cv2
        if duration <= 0:
            return False
        n = max(1, min(self.MAX_SAMPLES, int(duration / 0.25) + 1))
        step = duration / (n + 1)
        for k in range(1, n + 1):
            t = max(0.0, start + step * k)
            try:
                self.cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
                ok, frame = self.cap.read()
            except Exception:
                continue
            if not ok or frame is None:
                continue
            h, w = frame.shape[:2]
            if w > 640:
                scale = 640.0 / w
                small = cv2.resize(frame, (640, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
            else:
                small = frame
            sh, sw = small.shape[:2]
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            gray = cv2.equalizeHist(gray)
            min_side = max(24, int(min(sw, sh) * 0.06))
            try:
                faces = self.cascade.detectMultiScale(
                    gray, scaleFactor=1.12, minNeighbors=5, minSize=(min_side, min_side),
                )
            except Exception:
                continue
            if faces is not None and len(faces) > 0:
                return True
        return False


def normalize_region(x: float, y: float, w: float, h: float,
                     frame_w: int, frame_h: int) -> tuple[int, int, int, int] | None:
    """把框选区域规整成画面内的偶数坐标矩形（yuv420 编码要求宽高为偶数）；无效返回 None。"""
    if frame_w < 2 or frame_h < 2:
        return None
    try:
        xi = int(round(float(x)))
        yi = int(round(float(y)))
        wi = int(round(float(w)))
        hi = int(round(float(h)))
    except (TypeError, ValueError):
        return None
    if wi <= 0 or hi <= 0:
        return None
    xi = max(0, min(xi, frame_w - 2))
    yi = max(0, min(yi, frame_h - 2))
    xi -= xi % 2
    yi -= yi % 2
    wi = max(2, min(wi, frame_w - xi))
    hi = max(2, min(hi, frame_h - yi))
    wi -= wi % 2
    hi -= hi % 2
    if wi < 2 or hi < 2:
        return None
    return xi, yi, wi, hi


def blur_radius_for(w: int, h: int) -> int:
    """按模糊区域大小自动取 boxblur 半径（区域越大半径越大，模糊强度足够盖住字幕又不至于过慢）。"""
    return max(3, min(60, min(w, h) // 5))


def build_blur_filter(regions: list[tuple[int, int, int, int]]) -> str:
    """生成 ffmpeg filter_complex：对每个框选区域做 crop → boxblur → overlay 回原位置。"""
    parts: list[str] = []
    prev = "0:v"
    n = len(regions)
    for i, (x, y, w, h) in enumerate(regions):
        base, tmp, crop, out = f"b{i}", f"t{i}", f"c{i}", f"v{i}"
        r = blur_radius_for(w, h)
        parts.append(f"[{prev}]split=2[{base}][{tmp}]")
        parts.append(f"[{tmp}]crop={w}:{h}:{x}:{y},boxblur={r}:2[{crop}]")
        parts.append(f"[{base}][{crop}]overlay={x}:{y}:format=auto[{out}]")
        prev = out
    parts.append(f"[{prev}]format=yuv420p[vout]")
    return ";".join(parts)


class _BlurCanceled(Exception):
    """用户中途停止模糊任务。"""


def blur_with_ffmpeg(ffmpeg: str, src: Path, dst: Path,
                     regions: list[tuple[int, int, int, int]],
                     cancel_event: threading.Event | None = None) -> None:
    """用 ffmpeg 对指定区域做强模糊并重新编码，保留原音频。"""
    filter_complex = build_blur_filter(regions)
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src),
        "-filter_complex", filter_complex,
        "-map", "[vout]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart",
        str(dst),
    ]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    err = ""
    while True:
        try:
            _, err = proc.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                try:
                    proc.communicate(timeout=3)
                except Exception:
                    pass
                raise _BlurCanceled()
    if proc.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        tail = (err or "ffmpeg 执行失败").strip().splitlines()
        raise RuntimeError(" / ".join(tail[-3:])[-400:])


def blur_with_opencv(src: Path, dst: Path, regions: list[tuple[int, int, int, int]],
                     info: VideoInfo, cancel_event: threading.Event | None = None) -> None:
    """没有 ffmpeg 时的兜底方案：OpenCV 逐帧高斯模糊框选区域（无音频）。"""
    import cv2  # type: ignore

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError("OpenCV 无法打开视频")
    fps = info.fps if info.fps > 0.01 else 30.0
    width, height = info.width, info.height
    writer = cv2.VideoWriter(str(dst), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise _BlurCanceled()
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if frame.shape[1] != width or frame.shape[0] != height:
                frame = cv2.resize(frame, (width, height))
            for x, y, w, h in regions:
                roi = frame[y:y + h, x:x + w]
                if roi.size == 0:
                    continue
                k = int(max(15, min(121, min(w, h) * 0.5)))
                k = k if k % 2 == 1 else k + 1
                frame[y:y + h, x:x + w] = cv2.GaussianBlur(roi, (k, k), 0)
            writer.write(frame)
    finally:
        writer.release()
        cap.release()
    if not dst.exists() or dst.stat().st_size == 0:
        raise RuntimeError("OpenCV 写出模糊视频失败")


def unique_file(base: Path) -> Path:
    """文件已存在时自动追加 _2、_3… 避免覆盖。"""
    if not base.exists():
        return base
    i = 2
    while True:
        cand = base.with_name(f"{base.stem}_{i}{base.suffix}")
        if not cand.exists():
            return cand
        i += 1


def blur_videos(tasks: list[tuple[Path, list[tuple[int, int, int, int]]]], output_dir: Path,
                log, progress=None, cancel_event: threading.Event | None = None) -> dict:
    """批量给视频的字幕区域加模糊。tasks = [(视频路径, [框选区域(x,y,w,h), ...]), ...]。"""
    cancel_event = cancel_event or threading.Event()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = resolve_ffmpeg()

    total = len(tasks)
    log(f"保存地址：{output_dir}")
    log(f"处理方式：{'ffmpeg 区域模糊（保留音频）' if ffmpeg else 'OpenCV 兜底模糊（无音频，建议安装 imageio-ffmpeg）'}")
    log("-" * 72)

    rows: list[list[str]] = []
    outputs: dict[str, str] = {}
    ok_count = 0
    failed = 0
    canceled = False
    started = time.time()

    for i, (video_path, regions) in enumerate(tasks, start=1):
        video_path = Path(video_path)
        if cancel_event.is_set():
            canceled = True
            log("已停止：用户取消。")
            break
        log(f"[{i}/{total}] 模糊处理：{video_path.name}")
        info = probe_video_info(video_path)
        if info is None:
            failed += 1
            log("   × 读取视频失败，跳过")
            rows.append([str(video_path), "", "", "", "失败：无法读取视频"])
            continue

        norm: list[tuple[int, int, int, int]] = []
        for r in regions:
            nr = normalize_region(r[0], r[1], r[2], r[3], info.width, info.height)
            if nr:
                norm.append(nr)
        if not norm:
            failed += 1
            log("   × 框选区域无效，跳过")
            rows.append([str(video_path), f"{info.duration:.2f}", "", "", "失败：框选区域无效"])
            continue

        dst = unique_file(output_dir / f"{video_path.stem}_模糊.mp4")
        regions_txt = " ".join(f"({x},{y},{w},{h})" for x, y, w, h in norm)
        try:
            if ffmpeg:
                blur_with_ffmpeg(ffmpeg, video_path, dst, norm, cancel_event)
            else:
                blur_with_opencv(video_path, dst, norm, info, cancel_event)
        except _BlurCanceled:
            canceled = True
            try:
                if dst.exists():
                    dst.unlink()
            except OSError:
                pass
            log("已停止：用户取消。")
            break
        except Exception as exc:  # noqa: BLE001
            failed += 1
            log(f"   × 失败：{exc}")
            try:
                if dst.exists():
                    dst.unlink()
            except OSError:
                pass
            rows.append([str(video_path), f"{info.duration:.2f}", regions_txt, dst.name, f"失败：{exc}"])
            continue

        ok_count += 1
        outputs[str(video_path)] = str(dst)
        rows.append([str(video_path), f"{info.duration:.2f}", regions_txt, dst.name, "成功"])
        log(f"   ✓ 已生成：{dst}")
        if progress:
            progress(i / total if total else 1.0, f"已完成 {i}/{total}：{video_path.name}")

    csv_path: Path | None = None
    if rows:
        csv_path = unique_file(output_dir / "字幕模糊记录.csv")
        write_csv(csv_path, rows, header=BLUR_RECORD_HEADER)
        log(f"记录表：{csv_path}")

    elapsed = time.time() - started
    log("-" * 72)
    log(f"完成：成功 {ok_count} 个，失败 {failed} 个，用时 {elapsed:.1f} 秒。")
    if canceled:
        log("（任务被中途取消，以上为已生成的部分）")
    return {
        "total": total,
        "ok": ok_count,
        "failed": failed,
        "canceled": canceled,
        "outputs": outputs,
        "output_dir": str(output_dir),
        "csv": str(csv_path) if csv_path else "",
    }


# --------------------------------------------------------------------------- #
# 全套流程：先拆分镜，再按源视频的字幕框逐个分镜模糊
# --------------------------------------------------------------------------- #

def cut_and_blur_with_ffmpeg(ffmpeg: str, src: Path, start: float, duration: float, dst: Path,
                             regions: list[tuple[int, int, int, int]] | None = None,
                             cancel_event: threading.Event | None = None) -> None:
    """切出一个分镜；regions 非空时在同一次编码里把该分镜的字幕区域模糊掉（保留音频）。"""
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(src),
    ]
    if regions:
        cmd += ["-filter_complex", build_blur_filter(regions), "-map", "[vout]", "-map", "0:a?"]
    else:
        cmd += ["-map", "0:v:0", "-map", "0:a?"]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst),
    ]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    err = ""
    while True:
        try:
            _, err = proc.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                try:
                    proc.communicate(timeout=3)
                except Exception:
                    pass
                raise _BlurCanceled()
    if proc.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
        tail = (err or "ffmpeg 执行失败").strip().splitlines()
        raise RuntimeError(" / ".join(tail[-3:])[-400:])


def process_pipeline(
    videos: list[Path],
    rel_paths: dict[Path, str],
    output_dir: Path,
    regions_map: dict[Path, list[tuple[int, int, int, int]]],
    sensitivity: float,
    log,
    progress=None,
    cancel_event: threading.Event | None = None,
    remove_faces: bool = True,
) -> dict:
    """全套流程：对每个源视频拆分镜，并让它的全部分镜按该源视频框选的字幕位置做模糊。

    - videos：源视频列表（顺序即处理顺序）
    - rel_paths：每个源视频的显示/相对路径（用于输出目录结构和 CSV）
    - regions_map：每个源视频自己的字幕框（多个视频各用各的，互不共用）；为空则该视频只拆分镜不模糊
    - remove_faces：默认 True，拆分镜时识别人脸，发现人脸的分镜直接删除（不模糊、不保存）
    """
    cancel_event = cancel_event or threading.Event()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    threshold = sensitivity_to_threshold(sensitivity)
    ffmpeg = resolve_ffmpeg()

    total_videos = len(videos)
    log(f"保存地址：{output_dir}")
    log(f"分割灵敏度：{sensitivity:g}%  →  画面变化检测阈值：{threshold}（阈值越小切得越细）")
    log(f"处理方式：{'ffmpeg 单次编码（切分镜 + 字幕区域模糊，保留音频）' if ffmpeg else 'OpenCV 兜底（无音频，建议安装 imageio-ffmpeg）'}")
    log("人脸识别：" + ("开启（发现人脸的分镜会被删除、不保存）" if remove_faces else "关闭（保留含人脸的分镜）"))
    log("说明：每个源视频用自己的字幕框，它切出来的所有分镜都默认按这个位置模糊。")
    if remove_faces and _get_face_cascade() is None:
        log("提示：无法加载人脸检测模型，将跳过人脸识别。")
    log("-" * 72)

    all_rows: list[list[str]] = []
    outputs: dict[str, str] = {}
    processed_videos = 0
    total_shots = 0
    blurred_shots = 0
    faces_removed = 0
    failed = 0
    canceled = False
    started = time.time()

    def report(ratio: float, label: str):
        if progress:
            progress(max(0.0, min(1.0, ratio)), label)

    for v_idx, video_path in enumerate(videos, start=1):
        video_path = Path(video_path)
        rel_txt = rel_paths.get(video_path, video_path.name)
        rel = Path(rel_txt)
        if cancel_event.is_set():
            canceled = True
            log("已停止：用户取消。")
            break

        log(f"[{v_idx}/{total_videos}] 分析：{rel.as_posix()}")
        report((v_idx - 1) / total_videos, f"[{v_idx}/{total_videos}] 检测分镜：{video_path.name}")

        try:
            shots, duration = detect_shots(video_path, threshold)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            log(f"   × 分镜检测失败：{exc}")
            continue

        if len(shots) == 1 and shots[0].duration <= 0.05:
            failed += 1
            log("   × 跳过：无法读取视频时长。")
            continue

        # 该源视频自己的字幕框（按源视频实际画面尺寸规整）
        norm_regions: list[tuple[int, int, int, int]] = []
        info = probe_video_info(video_path)
        raw_regions = regions_map.get(video_path) or []
        if info is not None:
            for r in raw_regions:
                nr = normalize_region(r[0], r[1], r[2], r[3], info.width, info.height)
                if nr:
                    norm_regions.append(nr)
        elif raw_regions:
            log("   ! 无法读取源视频画面尺寸，该视频的分镜将不做模糊")
        regions_txt = " ".join(f"({x},{y},{w},{h})" for x, y, w, h in norm_regions)

        out_sub = unique_dir(output_dir / rel.parent / f"{video_path.stem}_分镜")
        out_sub.mkdir(parents=True, exist_ok=True)
        log(f"   时长 {duration:.2f}s，检出 {len(shots)} 个分镜；"
            + (f"字幕模糊区域：{regions_txt}" if norm_regions else "未框选字幕位置 → 只拆分镜、不模糊"))
        log(f"   输出目录：{out_sub}")

        rows: list[list[str]] = []
        shot_ok = 0
        video_blurred = 0
        video_faces_removed = 0
        face_scanner = FaceScanner(video_path) if remove_faces else None
        if face_scanner is not None and not face_scanner.available:
            face_scanner.close()
            face_scanner = None
        try:
            for i, shot in enumerate(shots, start=1):
                if cancel_event.is_set():
                    canceled = True
                    log("已停止：用户取消。")
                    break
                # 人脸识别：发现人脸的分镜直接删除（不切割、不模糊、不保存）
                if face_scanner is not None:
                    try:
                        has_face = face_scanner.has_face(shot.start, shot.duration)
                    except Exception as exc:  # noqa: BLE001
                        log(f"   ! 分镜 {i:03d} 人脸识别异常，已跳过该分镜的人脸检查：{exc}")
                        has_face = False
                    if has_face:
                        faces_removed += 1
                        video_faces_removed += 1
                        log(f"    - 分镜 {i:03d}（{shot.start:.1f}–{shot.end:.1f}s）检测到人脸 → 已删除（不保存）")
                        continue
                out_name = f"{video_path.stem}_shot_{i:03d}.mp4"
                out_file = out_sub / out_name
                try:
                    if ffmpeg:
                        cut_and_blur_with_ffmpeg(ffmpeg, video_path, shot.start, shot.duration, out_file,
                                                 norm_regions or None, cancel_event)
                    else:
                        tmp_file = out_sub / f".tmp_{video_path.stem}_{i:03d}.mp4"
                        try:
                            cut_with_opencv(video_path, shot.start, shot.duration, tmp_file)
                            if norm_regions and info is not None:
                                blur_with_opencv(tmp_file, out_file, norm_regions, info, cancel_event)
                            else:
                                os.replace(tmp_file, out_file)
                        finally:
                            try:
                                if tmp_file.exists():
                                    tmp_file.unlink()
                            except OSError:
                                pass
                except _BlurCanceled:
                    canceled = True
                    try:
                        if out_file.exists():
                            out_file.unlink()
                    except OSError:
                        pass
                    log("已停止：用户取消。")
                    break
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    try:
                        if out_file.exists():
                            out_file.unlink()
                    except OSError:
                        pass
                    log(f"   ! 分镜 {i:03d} 处理失败（{shot.start:.1f}–{shot.end:.1f}s）：{exc}")
                    continue

                shot_ok += 1
                total_shots += 1
                if norm_regions:
                    video_blurred += 1
                    blurred_shots += 1
                rows.append([
                    str(i),
                    f"{shot.start:.3f}", f"{shot.end:.3f}", f"{shot.duration:.3f}",
                    format_timecode(shot.start), format_timecode(shot.end),
                    out_name, regions_txt, "已模糊" if norm_regions else "未模糊",
                ])
                report((v_idx - 1 + 0.12 + 0.88 * (i / max(1, len(shots)))) / total_videos,
                       f"[{v_idx}/{total_videos}] {video_path.name}  分镜 {i}/{len(shots)}"
                       f"（{'模糊' if norm_regions else '不模糊'}）")
        finally:
            if face_scanner is not None:
                face_scanner.close()

        if video_faces_removed:
            log(f"    × 该视频有 {video_faces_removed} 个镜头检测到人脸，已删除；保留 {shot_ok} 个分镜")

        if rows:
            csv_path = out_sub / f"{video_path.stem}_分镜信息.csv"
            write_csv(csv_path, rows, header=PIPELINE_VIDEO_HEADER)
            try:
                folder_rel = out_sub.relative_to(output_dir).as_posix()
            except ValueError:
                folder_rel = str(out_sub)
            for r in rows:
                all_rows.append([rel.as_posix(), *r[:6], f"{folder_rel}/{r[6]}", r[7], r[8]])
            outputs[str(video_path)] = str(out_sub)
            processed_videos += 1
            log(f"   ✓ 完成：生成 {shot_ok} 个分镜"
                + (f"（均按该源视频的字幕框模糊）" if norm_regions else "")
                + f" → {out_sub}")
        elif shot_ok == 0 and not canceled:
            # 所有镜头都含人脸被删除：不留下空目录，但记为该源视频已处理完
            try:
                out_sub.rmdir()
            except OSError:
                pass
            outputs[str(video_path)] = str(out_sub)
            processed_videos += 1
            log("   ✓ 完成：0 个分镜（全部镜头均检测到人脸，已删除，不保存）")

        if canceled:
            break

    summary_path: Path | None = None
    if all_rows:
        summary_path = unique_file(output_dir / "全部分镜汇总.csv")
        write_csv(summary_path, all_rows, header=PIPELINE_SUMMARY_HEADER)
        log(f"汇总表：{summary_path}")

    elapsed = time.time() - started
    log("-" * 72)
    face_txt = f"，删除含人脸镜头 {faces_removed} 段" if remove_faces else ""
    log(f"完成：源视频 {processed_videos}/{total_videos} 个，生成分镜 {total_shots} 段"
        f"（其中字幕模糊 {blurred_shots} 段{face_txt}），失败 {failed} 项，用时 {elapsed:.1f} 秒。")
    log(f"保存位置：{output_dir}")
    if canceled:
        log("（任务被中途取消，以上为已生成的部分）")
    return {
        "videos": processed_videos,
        "total_videos": total_videos,
        "shots": total_shots,
        "blurred": blurred_shots,
        "faces_removed": faces_removed,
        "failed": failed,
        "canceled": canceled,
        "outputs": outputs,
        "output_dir": str(output_dir),
        "summary": str(summary_path) if summary_path else "",
    }


# --------------------------------------------------------------------------- #
# 图形界面（tkinter）
# --------------------------------------------------------------------------- #

def run_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class SplitterApp(tk.Tk):
        def __init__(self) -> None:
            super().__init__()
            self.title(APP_TITLE)
            apply_window_icon(self, tk)
            self.geometry("840x700")
            self.minsize(780, 620)

            self.input_var = tk.StringVar()
            self.output_var = tk.StringVar()
            self.sensitivity_var = tk.DoubleVar(value=float(DEFAULT_SENSITIVITY))
            self.copy_var = tk.BooleanVar(value=False)
            self.face_var = tk.BooleanVar(value=True)
            self.status_var = tk.StringVar(value="请选择视频文件夹和分镜保存地址。")
            self.progress_var = tk.DoubleVar(value=0.0)

            self.cancel_event = threading.Event()
            self.worker: threading.Thread | None = None
            self.msg_queue: "queue.Queue[tuple]" = queue.Queue()
            self.running = False

            self._build_ui()
            self.after(150, self._ask_on_startup)
            self.after(100, self._drain_queue)

        # ---------------- UI ----------------
        def _build_ui(self) -> None:
            pad = {"padx": 14, "pady": 6}

            header = ttk.Frame(self)
            header.pack(fill="x", **pad)
            ttk.Label(header, text=APP_TITLE, font=("Microsoft YaHei UI", 16, "bold")).pack(anchor="w")
            ttk.Label(
                header,
                text="递归扫描文件夹内的所有视频（含子文件夹）→ 自动检测镜头切换 → 切成独立分镜视频并保存到本地",
                foreground="#555555",
            ).pack(anchor="w", pady=(2, 0))

            # 1. 视频文件夹
            f1 = ttk.LabelFrame(self, text=" 1. 视频文件夹（包含子文件夹） ")
            f1.pack(fill="x", **pad)
            ttk.Entry(f1, textvariable=self.input_var).pack(side="left", fill="x", expand=True, padx=8, pady=8)
            ttk.Button(f1, text="选择文件夹…", command=self.choose_input).pack(side="right", padx=8, pady=8)

            # 2. 保存地址
            f2 = ttk.LabelFrame(self, text=" 2. 分镜保存地址 ")
            f2.pack(fill="x", **pad)
            ttk.Entry(f2, textvariable=self.output_var).pack(side="left", fill="x", expand=True, padx=8, pady=8)
            ttk.Button(f2, text="选择保存位置…", command=self.choose_output).pack(side="right", padx=8, pady=8)

            # 3. 灵敏度
            f3 = ttk.LabelFrame(self, text=" 3. 分割程度 / 灵敏度（默认 85%） ")
            f3.pack(fill="x", **pad)
            row = ttk.Frame(f3)
            row.pack(fill="x", padx=8, pady=(8, 2))
            self.scale = ttk.Scale(
                row, from_=0, to=100, orient="horizontal",
                variable=self.sensitivity_var, command=self._on_scale,
            )
            self.scale.pack(side="left", fill="x", expand=True)
            self.spin = ttk.Spinbox(
                row, from_=0, to=100, width=6, textvariable=self.sensitivity_var,
                command=self._on_spin, validate="focusout", validatecommand=self._validate_spin,
            )
            self.spin.pack(side="left", padx=(8, 0))
            self.spin.bind("<KeyRelease>", lambda _e: self._on_spin())
            ttk.Label(row, text="%").pack(side="left", padx=(2, 0))

            self.threshold_label = ttk.Label(f3, text="", foreground="#1f5faf")
            self.threshold_label.pack(anchor="w", padx=8)
            ttk.Label(
                f3,
                text="数值越高 → 越敏感 → 分镜切得越细、段数越多；数值越低 → 越保守，只切明显的大场景切换。\n"
                     "参考：50% ≈ 标准；70% 偏细；85% 较细（默认）；100% 最细。",
                foreground="#666666", justify="left",
            ).pack(anchor="w", padx=8, pady=(0, 8))
            self._refresh_threshold_label()

            # 选项
            opt = ttk.Frame(self)
            opt.pack(fill="x", padx=14, pady=(0, 2))
            ttk.Checkbutton(
                opt, variable=self.face_var,
                text="识别人脸：拆分镜时发现人脸的分镜自动删除（不保存）",
            ).pack(anchor="w")
            ttk.Label(opt, text="默认开启：逐个镜头抽帧识别人脸，含人脸的镜头直接丢弃；取消勾选则全部保留。",
                      foreground="#666666").pack(anchor="w")
            ttk.Checkbutton(
                opt, variable=self.copy_var,
                text="快速无损切割（不重新编码，速度快；切点按关键帧对齐，可能比检测时间点略有偏差）",
            ).pack(anchor="w")
            ttk.Label(opt, text="不勾选＝精确切割：重新编码，每一帧精确对齐分镜时间点，并保留原音频。",
                      foreground="#666666").pack(anchor="w")

            # 操作按钮
            btns = ttk.Frame(self)
            btns.pack(fill="x", padx=14, pady=8)
            self.start_btn = ttk.Button(btns, text="开始分镜", command=self.start)
            self.start_btn.pack(side="left")
            self.stop_btn = ttk.Button(btns, text="停止", command=self.stop, state="disabled")
            self.stop_btn.pack(side="left", padx=8)
            self.pipeline_btn = ttk.Button(btns, text="全套流程：分镜 + 模糊字幕…", command=self.open_pipeline)
            self.pipeline_btn.pack(side="left", padx=(16, 0))
            self.blur_btn = ttk.Button(btns, text="仅模糊字幕…", command=self.open_blur)
            self.blur_btn.pack(side="left", padx=(8, 0))
            ttk.Button(btns, text="打开保存目录", command=self.open_output).pack(side="right")

            # 进度
            prog = ttk.Frame(self)
            prog.pack(fill="x", padx=14)
            ttk.Progressbar(prog, variable=self.progress_var, maximum=100.0).pack(fill="x")
            ttk.Label(prog, textvariable=self.status_var, foreground="#333333").pack(anchor="w", pady=(4, 0))

            # 日志
            log_frame = ttk.LabelFrame(self, text=" 运行日志 ")
            log_frame.pack(fill="both", expand=True, padx=14, pady=(6, 12))
            self.log_text = tk.Text(log_frame, height=12, wrap="word", font=("Consolas", 9))
            scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
            self.log_text.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            self.log_text.pack(side="left", fill="both", expand=True)
            self.log_text.configure(state="disabled")

        # ---------------- 文件夹选择（两个地址完全独立） ----------------
        @staticmethod
        def _existing_dir(path_text: str) -> str:
            """把输入框里的文本转成一个真实存在的目录；不存在就返回空串。"""
            try:
                p = Path(path_text.strip().strip('"'))
                if path_text.strip() and p.is_dir():
                    return str(p)
            except (OSError, ValueError):
                pass
            return ""

        def _fallback_dir(self) -> str:
            """兜底起始目录（用户主目录 / 视频 / 桌面），避免对话框沿用上一次的目录。"""
            home = Path.home()
            for cand in (home / "Videos", home / "视频", home / "Desktop", home):
                try:
                    if cand.is_dir():
                        return str(cand)
                except OSError:
                    pass
            return ""

        def _ask_dir(self, title: str, initial: str) -> str:
            """弹出目录选择框。每次都显式传入起始目录，绝不让系统对话框“记住”另一个地址。"""
            init = self._existing_dir(initial) or self._fallback_dir()
            kwargs = {"parent": self, "title": title}
            if init:
                kwargs["initialdir"] = init
            try:
                return filedialog.askdirectory(**kwargs) or ""
            except Exception:  # noqa: BLE001  某些极简 Tk 环境不接受 parent 参数
                kwargs.pop("parent", None)
                return filedialog.askdirectory(**kwargs) or ""

        @staticmethod
        def _is_same_or_inside(child: str, parent: str) -> bool:
            """child 是否等于 parent，或位于 parent 里面。"""
            if not child or not parent:
                return False
            try:
                c, p = Path(child).resolve(), Path(parent).resolve()
                return c == p or c.is_relative_to(p)
            except (OSError, ValueError):
                return False

        def _conflicts_with_source(self, out_path: str) -> bool:
            """保存地址是否和视频文件夹相同 / 在其内部。"""
            return self._is_same_or_inside(out_path, self.input_var.get().strip().strip('"'))

        # ---------------- 启动时选择文件夹 ----------------
        def _ask_on_startup(self) -> None:
            # 第 1 步：视频文件夹
            if not self.input_var.get().strip():
                d = self._ask_dir("第 1 步：请选择「视频文件夹」（包含子文件夹）", self.input_var.get())
                if d:
                    self.input_var.set(str(Path(d)))
            # 第 2 步：分镜保存地址
            if not self.output_var.get().strip():
                src = self.input_var.get().strip()
                # 起始目录：优先用视频文件夹的上一级（方便在旁边新建“分镜”文件夹），
                # 绝不把视频文件夹本身当作起点，避免误点“选择文件夹”把保存地址选成源地址。
                init = ""
                if src:
                    try:
                        init = str(Path(src).parent)
                    except (OSError, ValueError):
                        init = ""
                while True:
                    d = self._ask_dir("第 2 步：请选择或新建「分镜保存地址」（不能和视频文件夹相同/在其内部）", init)
                    if not d:
                        break
                    d = str(Path(d))
                    if self._conflicts_with_source(d):
                        messagebox.showwarning(
                            APP_TITLE,
                            "分镜保存地址不能是视频文件夹本身，也不能放在视频文件夹里面。\n"
                            "请在视频文件夹的旁边另选或新建一个文件夹。",
                        )
                        init = str(Path(d).parent)
                        continue
                    self.output_var.set(d)
                    break

        # ---------------- 交互 ----------------
        def choose_input(self) -> None:
            out_before = self.output_var.get()
            init = self.input_var.get() or self.output_var.get() or ""
            d = self._ask_dir("选择「视频文件夹」", init)
            if d:
                self.input_var.set(str(Path(d)))
            # 防御：选视频文件夹时绝不连带改动保存地址
            if self.output_var.get() != out_before:
                self.output_var.set(out_before)

        def choose_output(self) -> None:
            src_before = self.input_var.get()
            out_before = self.output_var.get()
            init = self.output_var.get()
            if not self._existing_dir(init):
                src = src_before.strip()
                init = str(Path(src).parent) if src else ""
            while True:
                d = self._ask_dir("选择「分镜保存地址」（不能和视频文件夹相同/在其内部）", init)
                if not d:
                    break
                d = str(Path(d))
                if self._conflicts_with_source(d):
                    messagebox.showwarning(
                        APP_TITLE,
                        "分镜保存地址不能是视频文件夹本身，也不能放在视频文件夹里面。\n"
                        "请在视频文件夹的旁边另选或新建一个文件夹。",
                    )
                    init = str(Path(d).parent)
                    continue
                self.output_var.set(d)
                break
            # 防御：选保存地址时绝不连带改动视频源地址
            if self.input_var.get() != src_before:
                self.input_var.set(src_before)
            if self.output_var.get() != out_before and not self.output_var.get().strip():
                self.output_var.set(out_before)

        def _validate_spin(self) -> bool:
            txt = self.spin.get().strip()
            if txt == "":
                return True
            try:
                v = float(txt)
                return 0 <= v <= 100
            except ValueError:
                return False

        def _on_scale(self, _value=None) -> None:
            try:
                v = int(round(float(self.sensitivity_var.get())))
            except Exception:
                return
            v = max(0, min(100, v))
            self.sensitivity_var.set(v)
            self._refresh_threshold_label()

        def _on_spin(self) -> None:
            try:
                v = float(self.spin.get())
            except ValueError:
                return
            v = max(0.0, min(100.0, v))
            self.sensitivity_var.set(int(round(v)))
            self._refresh_threshold_label()

        def _refresh_threshold_label(self) -> None:
            try:
                s = float(self.sensitivity_var.get())
            except Exception:
                s = DEFAULT_SENSITIVITY
            self.threshold_label.configure(
                text=f"当前灵敏度：{s:g}%   →   画面变化检测阈值 ≈ {sensitivity_to_threshold(s)}（越小越容易切出新分镜）"
            )

        # ---------------- 日志 / 队列 ----------------
        def ui_log(self, text: str) -> None:
            self.msg_queue.put(("log", text))

        def _drain_queue(self) -> None:
            try:
                while True:
                    item = self.msg_queue.get_nowait()
                    kind = item[0]
                    if kind == "log":
                        self._append_log(item[1])
                    elif kind == "progress":
                        _, ratio, label = item
                        self.progress_var.set(max(0.0, min(1.0, ratio)) * 100.0)
                        self.status_var.set(label)
                    elif kind == "done":
                        self._on_done(item[1])
            except queue.Empty:
                pass
            self.after(100, self._drain_queue)

        def _append_log(self, text: str) -> None:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        # ---------------- 运行控制 ----------------
        def start(self) -> None:
            if self.running:
                return
            in_dir = Path(self.input_var.get().strip().strip('"'))
            out_dir = Path(self.output_var.get().strip().strip('"'))
            if not self.input_var.get().strip() or not in_dir.exists() or not in_dir.is_dir():
                messagebox.showwarning(APP_TITLE, "请先选择有效的「视频文件夹」。")
                return
            if not self.output_var.get().strip():
                messagebox.showwarning(APP_TITLE, "请先选择「分镜保存地址」。")
                return
            try:
                ri = in_dir.resolve()
                ro = out_dir.resolve()
                if ri == ro or ro.is_relative_to(ri):
                    messagebox.showwarning(
                        APP_TITLE,
                        "分镜保存地址不能和视频文件夹相同，也不能放在视频文件夹里面。\n"
                        "否则下次扫描会把切出来的分镜当成原视频，导致重复分割。\n请另选一个保存位置。",
                    )
                    return
            except Exception:
                pass

            try:
                sensitivity = float(self.sensitivity_var.get())
            except Exception:
                sensitivity = DEFAULT_SENSITIVITY
            sensitivity = max(0.0, min(100.0, sensitivity))
            self.sensitivity_var.set(int(round(sensitivity)))

            missing = missing_packages()
            if missing:
                ok = messagebox.askyesno(
                    APP_TITLE,
                    "检测到缺少以下依赖：\n  " + "\n  ".join(missing) +
                    "\n\n是否现在自动安装？（需要联网，使用当前 Python 的 pip）",
                )
                if not ok:
                    self._append_log("缺少依赖：" + ", ".join(missing))
                    self._append_log("请手动执行：pip install scenedetect opencv-python imageio-ffmpeg")
                    return
                self._append_log("正在安装依赖，请稍候…")
                self.update_idletasks()
                if not install_packages(missing, self._append_log):
                    messagebox.showerror(APP_TITLE, "依赖安装失败，请查看日志后手动安装。")
                    return

            try:
                out_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror(APP_TITLE, f"无法创建保存目录：\n{exc}")
                return

            self.running = True
            self.cancel_event.clear()
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
            self.progress_var.set(0.0)
            self.status_var.set("开始处理…")
            self._append_log("=" * 60)

            copy_mode = bool(self.copy_var.get())
            remove_faces = bool(self.face_var.get())

            def worker() -> None:
                try:
                    stats = process_all(
                        in_dir, out_dir, sensitivity, copy_mode,
                        log=self.ui_log,
                        progress=lambda ratio, label: self.msg_queue.put(("progress", ratio, label)),
                        cancel_event=self.cancel_event,
                        remove_faces=remove_faces,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.ui_log(f"发生错误：{exc}")
                    stats = {"videos": 0, "shots": 0, "failed": 1, "output_dir": str(out_dir), "error": str(exc)}
                self.msg_queue.put(("done", stats))

            self.worker = threading.Thread(target=worker, daemon=True)
            self.worker.start()

        def stop(self) -> None:
            if self.running:
                self.cancel_event.set()
                self.status_var.set("正在停止（等待当前分镜写完）…")
                self._append_log("已请求停止，等待当前分镜完成后退出…")

        def _on_done(self, stats: dict) -> None:
            self.running = False
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            if stats.get("error"):
                messagebox.showerror(APP_TITLE, f"处理出错：\n{stats['error']}")
                return
            self.progress_var.set(100.0)
            if stats.get("videos", 0) == 0:
                self.status_var.set("未找到视频文件")
                messagebox.showinfo(APP_TITLE, "所选文件夹（含子文件夹）里没有找到视频文件。")
                return
            if stats.get("canceled"):
                self.status_var.set("已停止（部分完成）")
                messagebox.showinfo(
                    APP_TITLE,
                    f"已停止。已生成 {stats.get('shots', 0)} 个分镜，保存在：\n{stats.get('output_dir')}",
                )
                return
            faces_removed = stats.get("faces_removed", 0)
            self.status_var.set(f"完成：{stats.get('videos')} 个视频，{stats.get('shots')} 个分镜（删除含人脸 {faces_removed} 段）")
            msg = (
                f"处理完成！\n\n视频：{stats.get('videos')} 个\n分镜：{stats.get('shots')} 段\n"
                f"删除含人脸镜头：{faces_removed} 段\n"
                f"失败：{stats.get('failed')} 项\n\n保存位置：\n{stats.get('output_dir')}"
            )
            if stats.get("summary"):
                msg += f"\n\n汇总表：\n{stats['summary']}"
            messagebox.showinfo(APP_TITLE, msg)

        def open_pipeline(self) -> None:
            """打开「全套流程」窗口：选择视频文件夹 → 为每个源视频框选字幕 → 拆分镜并逐分镜模糊。"""
            win = getattr(self, "pipeline_win", None)
            if win is not None:
                try:
                    if win.winfo_exists():
                        win.deiconify()
                        win.lift()
                        win.focus_set()
                        return
                except Exception:
                    pass
            missing = missing_packages()
            if missing:
                ok = messagebox.askyesno(
                    APP_TITLE,
                    "全套流程功能需要以下依赖：\n  " + "\n  ".join(missing) +
                    "\n\n是否现在自动安装？（需要联网，使用当前 Python 的 pip）",
                    parent=self,
                )
                if not ok:
                    return
                self._append_log("正在安装依赖，请稍候…")
                self.update_idletasks()
                if not install_packages(missing, self._append_log):
                    messagebox.showerror(APP_TITLE, "依赖安装失败，请查看日志后手动安装。", parent=self)
                    return
            self.pipeline_win = open_pipeline_window(self)
            self.pipeline_win.lift()
            self.pipeline_win.focus_set()

        def open_blur(self) -> None:
            """打开「仅模糊字幕」窗口（多选视频 → 逐个框选字幕位置 → 批量模糊）。"""
            win = getattr(self, "blur_win", None)
            if win is not None:
                try:
                    if win.winfo_exists():
                        win.deiconify()
                        win.lift()
                        win.focus_set()
                        return
                except Exception:
                    pass
            missing = missing_packages()
            if missing:
                ok = messagebox.askyesno(
                    APP_TITLE,
                    "字幕模糊功能需要以下依赖：\n  " + "\n  ".join(missing) +
                    "\n\n是否现在自动安装？（需要联网，使用当前 Python 的 pip）",
                    parent=self,
                )
                if not ok:
                    return
                self._append_log("正在安装依赖，请稍候…")
                self.update_idletasks()
                if not install_packages(missing, self._append_log):
                    messagebox.showerror(APP_TITLE, "依赖安装失败，请查看日志后手动安装。", parent=self)
                    return
            self.blur_win = open_blur_window(self)
            self.blur_win.lift()
            self.blur_win.focus_set()

        def open_output(self) -> None:
            path = self.output_var.get().strip().strip('"')
            if not path:
                return
            p = Path(path)
            if not p.exists():
                messagebox.showinfo(APP_TITLE, "保存目录还不存在，开始分镜后会自动创建。")
                return
            try:
                if sys.platform.startswith("win"):
                    import os
                    os.startfile(str(p))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(p)])
                else:
                    subprocess.Popen(["xdg-open", str(p)])
            except Exception as exc:  # noqa: BLE001
                messagebox.showinfo(APP_TITLE, f"无法打开目录：{exc}")

    app = SplitterApp()
    app.mainloop()
    return 0


# --------------------------------------------------------------------------- #
# 「视频特效：模糊字幕」窗口
# --------------------------------------------------------------------------- #

def open_blur_window(parent):
    """字幕模糊窗口：① 多选视频 → ② 逐个在预览画面框选字幕位置 → ③ 选保存地址 → ④ 批量按框选区域模糊。"""
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    def existing_dir(path_text: str) -> str:
        try:
            txt = (path_text or "").strip().strip('"')
            if txt and Path(txt).is_dir():
                return str(Path(txt))
        except (OSError, ValueError):
            pass
        return ""

    def fallback_dir() -> str:
        home = Path.home()
        for cand in (home / "Videos", home / "视频", home / "Desktop", home):
            try:
                if cand.is_dir():
                    return str(cand)
            except OSError:
                pass
        return ""

    class BlurWindow(tk.Toplevel):
        PW, PH = 620, 360

        def __init__(self, master):
            super().__init__(master)
            self.title(f"{APP_TITLE} · 视频特效：模糊字幕")
            apply_window_icon(self, tk)
            self.geometry("1120x760")
            self.minsize(1040, 700)
            try:
                self.transient(master)
            except Exception:
                pass

            self.videos: list[Path] = []
            self.infos: dict[Path, VideoInfo] = {}
            self.regions: dict[Path, list[tuple[int, int, int, int]]] = {}
            self.processed: dict[Path, str] = {}
            self.times: dict[Path, float] = {}
            # 「自动沿用上一个视频的框」相关状态：
            # auto_default = 当前区域是自动带自上一个视频、还没被手动改过的视频；
            # settled = 已经手动框选或明确清除过（不再自动套用上一个视频的框）的视频。
            self.auto_default: set[Path] = set()
            self.settled: set[Path] = set()
            self.current: Path | None = None
            self.frame = None
            self.photo = None
            self.scale = 1.0
            self.off_x = 0
            self.off_y = 0
            self.disp_w = 0
            self.disp_h = 0
            self.drag_start: tuple[int, int] | None = None
            self.drag_item = None

            self.out_var = tk.StringVar()
            self.preview_blur_var = tk.BooleanVar(value=False)
            self.inherit_var = tk.BooleanVar(value=True)
            self.time_var = tk.StringVar(value="—")
            self.info_var = tk.StringVar(value="尚未添加视频")
            self.reg_text_var = tk.StringVar(value="")
            self.status_var = tk.StringVar(
                value="① 点「添加视频…」多选视频（可按住 Ctrl / Shift）→ ② 逐个在画面上拖框选字幕位置 → ③ 选保存地址 → ④ 开始模糊处理"
            )
            self.progress_var = tk.DoubleVar(value=0.0)

            self.cancel_event = threading.Event()
            self.worker: threading.Thread | None = None
            self.msg_queue: "queue.Queue[tuple]" = queue.Queue()
            self.running = False

            self._build()
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self.after(100, self._drain)

        # ---------------- 界面 ----------------
        def _build(self):
            pad = {"padx": 10, "pady": 6}

            top = ttk.Frame(self)
            top.pack(fill="x", **pad)
            ttk.Button(top, text="① 添加视频…（可多选）", command=self.add_videos).pack(side="left")
            ttk.Button(top, text="移除所选", command=self.remove_selected).pack(side="left", padx=(6, 0))
            ttk.Button(top, text="清空列表", command=self.clear_videos).pack(side="left", padx=(6, 0))
            self.count_label = ttk.Label(top, text="共 0 个视频，已框选 0 个", foreground="#555555")
            self.count_label.pack(side="right")

            body = ttk.Frame(self)
            body.pack(fill="both", expand=True, padx=10, pady=(0, 4))

            left = ttk.LabelFrame(body, text=" 视频列表（逐个框选） ")
            left.pack(side="left", fill="y", padx=(0, 8))
            lb_wrap = ttk.Frame(left)
            lb_wrap.pack(fill="both", expand=True, padx=6, pady=6)
            self.listbox = tk.Listbox(lb_wrap, width=30, height=20, activestyle="dotbox", exportselection=False)
            lb_scroll = ttk.Scrollbar(lb_wrap, orient="vertical", command=self.listbox.yview)
            self.listbox.configure(yscrollcommand=lb_scroll.set)
            lb_scroll.pack(side="right", fill="y")
            self.listbox.pack(side="left", fill="both", expand=True)
            self.listbox.bind("<<ListboxSelect>>", self._on_select)
            ttk.Label(left, text="○ 未框选   ◉ 已框选   ✔ 已模糊", foreground="#666666").pack(anchor="w", padx=8, pady=(0, 2))
            ttk.Label(left, text="橙色虚线框 = 自动沿用上一个视频的框\n（A 框好后切到 B 自动带出 A 的框；\n 每个视频各自独立，改 B 不会影响 A）", foreground="#c77700", justify="left").pack(anchor="w", padx=8, pady=(0, 4))
            ttk.Label(left, text="点列表里的视频，\n在右侧画面拖框选出字幕位置。", foreground="#666666", justify="left").pack(anchor="w", padx=8, pady=(0, 8))

            right = ttk.LabelFrame(body, text=" ② 在画面上按住鼠标左键拖动，框出字幕位置（可框多个） ")
            right.pack(side="left", fill="both", expand=True)
            ttk.Label(right, textvariable=self.info_var, foreground="#333333", wraplength=720, justify="left").pack(anchor="w", padx=8, pady=(6, 2))
            self.canvas = tk.Canvas(right, width=self.PW, height=self.PH, bg="#111111", highlightthickness=0, cursor="crosshair")
            self.canvas.pack(padx=8, pady=2)
            self.canvas.bind("<ButtonPress-1>", self._on_press)
            self.canvas.bind("<B1-Motion>", self._on_drag)
            self.canvas.bind("<ButtonRelease-1>", self._on_release)

            trow = ttk.Frame(right)
            trow.pack(fill="x", padx=8, pady=(4, 0))
            ttk.Label(trow, text="预览帧：").pack(side="left")
            self.time_scale = ttk.Scale(trow, from_=0, to=1000, orient="horizontal", command=self._on_time_scale)
            self.time_scale.pack(side="left", fill="x", expand=True, padx=(4, 8))
            self.time_scale.bind("<ButtonRelease-1>", self._on_time_release)
            self.time_scale.bind("<KeyRelease>", self._on_time_release)
            ttk.Label(trow, textvariable=self.time_var, width=18).pack(side="left")
            ttk.Button(trow, text="刷新画面", command=self._on_time_release).pack(side="left", padx=(6, 0))

            rrow = ttk.Frame(right)
            rrow.pack(fill="x", padx=8, pady=(6, 2))
            ttk.Button(rrow, text="撤销上一框", command=self.undo_region).pack(side="left")
            ttk.Button(rrow, text="清除本视频选区", command=self.clear_regions).pack(side="left", padx=(6, 0))
            ttk.Button(rrow, text="套用上一个视频的框", command=self.apply_prev_regions).pack(side="left", padx=(6, 0))
            ttk.Checkbutton(rrow, text="模糊预览（近似）", variable=self.preview_blur_var, command=self._render).pack(side="left", padx=(10, 0))
            ttk.Checkbutton(rrow, text="自动沿用上一个视频的框", variable=self.inherit_var, command=self._on_inherit_toggle).pack(side="left", padx=(10, 0))
            ttk.Label(right, textvariable=self.reg_text_var, foreground="#1f5faf", wraplength=720, justify="left").pack(anchor="w", padx=8, pady=(2, 6))

            bottom = ttk.Frame(self)
            bottom.pack(fill="x", padx=10, pady=(0, 8))
            orow = ttk.Frame(bottom)
            orow.pack(fill="x", pady=(0, 6))
            ttk.Label(orow, text="③ 保存地址：").pack(side="left")
            ttk.Entry(orow, textvariable=self.out_var).pack(side="left", fill="x", expand=True, padx=6)
            ttk.Button(orow, text="选择保存位置…", command=self.choose_output).pack(side="left")

            brow = ttk.Frame(bottom)
            brow.pack(fill="x", pady=(0, 4))
            self.start_btn = ttk.Button(brow, text="④ 开始模糊处理", command=self.start)
            self.start_btn.pack(side="left")
            self.stop_btn = ttk.Button(brow, text="停止", command=self.stop, state="disabled")
            self.stop_btn.pack(side="left", padx=8)
            ttk.Button(brow, text="打开保存目录", command=self.open_output).pack(side="right")

            ttk.Progressbar(bottom, variable=self.progress_var, maximum=100.0).pack(fill="x", pady=(2, 2))
            ttk.Label(bottom, textvariable=self.status_var, foreground="#333333", wraplength=1060, justify="left").pack(anchor="w", pady=(0, 4))

            log_frame = ttk.LabelFrame(bottom, text=" 运行日志 ")
            log_frame.pack(fill="x")
            self.log_text = tk.Text(log_frame, height=4, wrap="word", font=("Consolas", 9))
            lscroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
            self.log_text.configure(yscrollcommand=lscroll.set)
            lscroll.pack(side="right", fill="y")
            self.log_text.pack(side="left", fill="both", expand=True)
            self.log_text.configure(state="disabled")

        # ---------------- 默认框：自动沿用「上一个视频」的框 ----------------
        def _scale_regions(self, regs, src_info, dst_info):
            """把源视频的框按比例换算到目标视频分辨率（尺寸相同则原样规整）。"""
            if not regs or dst_info is None:
                return []
            if src_info is None:
                src_info = dst_info
            sx = dst_info.width / max(1, src_info.width)
            sy = dst_info.height / max(1, src_info.height)
            out: list[tuple[int, int, int, int]] = []
            for (x, y, w, h) in regs:
                nr = normalize_region(x * sx, y * sy, w * sx, h * sy, dst_info.width, dst_info.height)
                if nr:
                    out.append(nr)
            return out

        def _apply_prev_default(self, v: Path) -> str | None:
            """把列表中「v 前面最近一个已框选视频」的框，复制成 v 自己的默认框（独立副本）。
            成功返回来源视频名；前面没有任何已框选的视频则返回 None。"""
            info = self.infos.get(v)
            if info is None or v not in self.videos:
                return None
            idx = self.videos.index(v)
            for j in range(idx - 1, -1, -1):
                pv = self.videos[j]
                regs = self.regions.get(pv) or []
                if not regs:
                    continue
                copied = self._scale_regions(regs, self.infos.get(pv), info)
                if not copied:
                    continue
                self.regions[v] = copied      # 复制一份：之后改 v 不会动到上一个视频
                self.auto_default.add(v)
                return pv.name
            return None

        def apply_prev_regions(self):
            """按钮：手动把上一个视频的框套用到当前视频（成为当前视频自己的默认框）。"""
            if self.current is None or self.running:
                return
            v = self.current
            src = self._apply_prev_default(v)
            if src is None:
                self.status_var.set("当前视频前面还没有已框选的视频，无法套用；请先框上前面的视频，或直接在当前画面拖框。")
                return
            self.settled.discard(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            self.status_var.set(
                f"已套用上一个视频「{src}」的框作为「{v.name}」的默认位置（橙色虚线框）；"
                f"可直接用，也可在画面上重新拖框替换成 {v.name} 自己的框。"
            )

        def _on_inherit_toggle(self):
            """勾选/取消「自动沿用上一个视频的框」。"""
            if self.running:
                self.inherit_var.set(not self.inherit_var.get())   # 运行中不改
                return
            if self.inherit_var.get():
                applied = 0
                for v in self.videos:
                    if self.regions.get(v) or v in self.settled:
                        continue
                    if self._apply_prev_default(v):
                        applied += 1
                self._refresh_list()
                self._render()
                self._update_reg_label()
                if applied:
                    self.status_var.set(f"已自动沿用上一个视频的框：{applied} 个视频带出了默认框（橙色虚线框），可逐个调整。")
                return
            removed = [v for v in self.auto_default if v not in self.processed]
            for v in list(self.auto_default):
                if v not in self.processed:
                    self.regions[v] = []
                self.auto_default.discard(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            if removed:
                self.status_var.set("已取消自动沿用：移除了自动带出的默认框（手动框选的保留，可继续在画面上拖框）。")

        # ---------------- 视频列表 ----------------
        def _refresh_list(self, keep_selection: bool = True):
            cur = self.current
            self.listbox.delete(0, "end")
            framed = 0
            for v in self.videos:
                regs = self.regions.get(v) or []
                if v in self.processed:
                    mark = "✔"
                elif regs:
                    mark = "◉"
                else:
                    mark = "○"
                if regs:
                    framed += 1
                if regs and v in self.auto_default and v not in self.processed:
                    suffix = f"  [{len(regs)}区·默认]"
                else:
                    suffix = f"  [{len(regs)}区]" if regs else ""
                self.listbox.insert("end", f" {mark} {v.name}{suffix}")
            if keep_selection and cur is not None and cur in self.videos:
                i = self.videos.index(cur)
                self.listbox.selection_clear(0, "end")
                self.listbox.selection_set(i)
                self.listbox.activate(i)
                self.listbox.see(i)
            self.count_label.configure(text=f"共 {len(self.videos)} 个视频，已框选 {framed} 个")

        def add_videos(self):
            if self.running:
                return
            paths = filedialog.askopenfilenames(
                parent=self,
                title="多选视频（按住 Ctrl 或 Shift 可多选）",
                filetypes=[
                    ("视频文件", "*.mp4 *.mov *.mkv *.avi *.flv *.wmv *.m4v *.webm *.ts *.mpg *.mpeg *.3gp *.m2ts"),
                    ("所有文件", "*.*"),
                ],
            )
            if not paths:
                return
            if isinstance(paths, str):
                paths = (paths,)
            added: list[Path] = []
            bad: list[str] = []
            for p in paths:
                vp = Path(p)
                if vp in self.videos:
                    continue
                info = probe_video_info(vp)
                if info is None:
                    bad.append(vp.name)
                    continue
                self.videos.append(vp)
                self.infos[vp] = info
                # 新加入的视频先空着；轮到它框选时会自动带出「上一个视频」的框作为默认框
                self.regions[vp] = []
                self.auto_default.discard(vp)
                self.settled.discard(vp)
                added.append(vp)
            if bad:
                messagebox.showwarning(
                    APP_TITLE,
                    "以下文件无法作为视频打开，已跳过：\n" + "\n".join(bad[:10]) + ("\n…" if len(bad) > 10 else ""),
                    parent=self,
                )
            self._refresh_list()
            if added:
                self.status_var.set(
                    f"已添加 {len(added)} 个视频。先框好第 1 个视频；之后切到下一个视频时会自动沿用上一个视频的框作为默认框（可逐个调整）。"
                )
                if self.current is None:
                    self.listbox.selection_clear(0, "end")
                    self.listbox.selection_set(0)
                    self.listbox.activate(0)
                    self._select_video(self.videos[0])

        def remove_selected(self):
            if self.running:
                return
            sel = self.listbox.curselection()
            if not sel or not self.videos:
                return
            idx = sel[0]
            if idx >= len(self.videos):
                return
            v = self.videos.pop(idx)
            self.regions.pop(v, None)
            self.infos.pop(v, None)
            self.processed.pop(v, None)
            self.times.pop(v, None)
            self.auto_default.discard(v)
            self.settled.discard(v)
            if self.current is v:
                self.current = None
                self.frame = None
                self.photo = None
                self.canvas.delete("all")
                self.info_var.set("尚未添加视频")
                self.reg_text_var.set("")
                self.time_var.set("—")
                if self.videos:
                    self._select_video(self.videos[min(idx, len(self.videos) - 1)])
            self._refresh_list()
            if not self.videos:
                self.status_var.set("列表已清空。点「① 添加视频…」多选视频。")

        def clear_videos(self):
            if self.running or not self.videos:
                return
            if any(self.regions.get(v) for v in self.videos):
                if not messagebox.askyesno(APP_TITLE, "确定清空视频列表和已框选的区域吗？", parent=self):
                    return
            self.videos.clear()
            self.infos.clear()
            self.regions.clear()
            self.processed.clear()
            self.times.clear()
            self.auto_default.clear()
            self.settled.clear()
            self.current = None
            self.frame = None
            self.photo = None
            self.canvas.delete("all")
            self.info_var.set("尚未添加视频")
            self.reg_text_var.set("")
            self.time_var.set("—")
            self.time_scale.set(0)
            self._refresh_list()
            self.status_var.set("列表已清空。点「① 添加视频…」多选视频。")

        def _on_select(self, _event=None):
            sel = self.listbox.curselection()
            if not sel:
                return
            idx = sel[0]
            if idx < len(self.videos):
                self._select_video(self.videos[idx])

        # ---------------- 画面预览 / 框选 ----------------
        def _select_video(self, v: Path):
            if self.current is v:
                self._update_reg_label()
                return
            if self.current is not None:
                self.times[self.current] = self._current_seconds()
            self.current = v
            info = self.infos.get(v) or probe_video_info(v)
            if info is None:
                self.frame = None
                self._render()
                self.info_var.set(f"{v.name}（无法读取视频）")
                return
            self.infos[v] = info
            dur = info.duration
            t = self.times.get(v)
            if t is None:
                t = max(0.0, min(dur * 0.3, max(0.0, dur - 0.05))) if dur > 0 else 0.0
            self.times[v] = t
            self.time_scale.set(0 if dur <= 0 else max(0.0, min(1000.0, t / dur * 1000.0)))
            self._update_time_label()
            self.info_var.set(
                f"{v}   ·   {info.width}×{info.height}   ·   {dur:.1f}s" if dur > 0
                else f"{v}   ·   {info.width}×{info.height}"
            )
            # 自动沿用上一个视频的框：
            #  - 还没框选、也没被明确清除过的视频 → 带出上一个视频的框作为默认框；
            #  - 之前只是默认框（没手动改过）的视频 → 跟随上一个视频的最新框刷新。
            inherited_src: str | None = None
            if self.inherit_var.get() and not self.running:
                cur_regs = list(self.regions.get(v) or [])
                if v in self.auto_default:
                    self.regions[v] = []
                    self.auto_default.discard(v)
                    inherited_src = self._apply_prev_default(v)
                elif not cur_regs and v not in self.settled:
                    inherited_src = self._apply_prev_default(v)
                if list(self.regions.get(v) or []) != cur_regs:
                    self._refresh_list()
            self._load_and_render()
            self._update_reg_label()
            if inherited_src:
                self.status_var.set(
                    f"「{v.name}」已自动沿用上一个视频「{inherited_src}」的框作为默认位置（橙色虚线框）。"
                    f"可以直接用，也可以直接在画面上拖框替换成 {v.name} 自己的框（不会影响上一个视频）。"
                )

        def _current_seconds(self) -> float:
            if self.current is None:
                return 0.0
            info = self.infos.get(self.current)
            if not info or info.duration <= 0:
                return 0.0
            return info.duration * float(self.time_scale.get()) / 1000.0

        def _on_time_scale(self, _value=None):
            self._update_time_label()

        def _update_time_label(self):
            if self.current is None:
                self.time_var.set("—")
                return
            info = self.infos.get(self.current)
            if not info or info.duration <= 0:
                self.time_var.set("—")
                return
            t = info.duration * float(self.time_scale.get()) / 1000.0
            self.time_var.set(f"{t:.1f}s / {info.duration:.1f}s")

        def _on_time_release(self, _event=None):
            if self.current is None:
                return
            self.times[self.current] = self._current_seconds()
            self._load_and_render()

        def _load_and_render(self):
            if self.current is None:
                self.frame = None
                self._render()
                return
            t = self.times.get(self.current, 0.0)
            frame = read_video_frame(self.current, t)
            if frame is None:
                self.frame = None
                self.status_var.set(f"无法读取画面：{self.current.name}")
            else:
                self.frame = frame
            self._render()

        def _render(self, _event=None):
            self.canvas.delete("all")
            self.drag_item = None
            frame = self.frame
            if frame is None:
                self.photo = None
                return
            import cv2  # type: ignore
            fh, fw = frame.shape[:2]
            if fw <= 0 or fh <= 0:
                return
            self.scale = min(self.PW / fw, self.PH / fh)
            dw = max(1, int(round(fw * self.scale)))
            dh = max(1, int(round(fh * self.scale)))
            self.disp_w, self.disp_h = dw, dh
            self.off_x = (self.PW - dw) // 2
            self.off_y = (self.PH - dh) // 2
            disp = cv2.resize(frame, (dw, dh), interpolation=cv2.INTER_AREA if self.scale < 1 else cv2.INTER_LINEAR)
            regs = (self.regions.get(self.current) or []) if self.current is not None else []
            if self.preview_blur_var.get():
                for (x, y, w, h) in regs:
                    rx0 = max(0, min(dw, int(round(self.off_x + x * self.scale))))
                    ry0 = max(0, min(dh, int(round(self.off_y + y * self.scale))))
                    rx1 = max(0, min(dw, int(round(self.off_x + (x + w) * self.scale))))
                    ry1 = max(0, min(dh, int(round(self.off_y + (y + h) * self.scale))))
                    if rx1 - rx0 < 2 or ry1 - ry0 < 2:
                        continue
                    roi = disp[ry0:ry1, rx0:rx1]
                    k = int(max(15, min(101, min(rx1 - rx0, ry1 - ry0) * 0.5)))
                    k = k if k % 2 == 1 else k + 1
                    disp[ry0:ry1, rx0:rx1] = cv2.GaussianBlur(roi, (k, k), 0)
            ok, buf = cv2.imencode(".png", disp)
            if ok:
                self.photo = tk.PhotoImage(data=base64.b64encode(buf.tobytes()).decode("ascii"))
                self.canvas.create_image(self.off_x, self.off_y, anchor="nw", image=self.photo)
            is_default = self.current in self.auto_default
            edge = "#FFA726" if is_default else "#00E5FF"
            for i, (x, y, w, h) in enumerate(regs, start=1):
                x0 = self.off_x + x * self.scale
                y0 = self.off_y + y * self.scale
                x1 = x0 + w * self.scale
                y1 = y0 + h * self.scale
                if is_default:
                    self.canvas.create_rectangle(x0, y0, x1, y1, outline=edge, width=2, dash=(6, 4))
                else:
                    self.canvas.create_rectangle(x0, y0, x1, y1, outline=edge, width=2)
                self.canvas.create_text(x0 + 4, y0 + 2, anchor="nw",
                                        text=(f"默认框 {i}" if is_default else f"字幕区 {i}"), fill=edge,
                                        font=("Microsoft YaHei UI", 9, "bold"))

        def _clamp_to_frame(self, x, y):
            x0, y0 = self.off_x, self.off_y
            x1, y1 = x0 + self.disp_w, y0 + self.disp_h
            return max(x0, min(int(x), x1)), max(y0, min(int(y), y1))

        def _on_press(self, event):
            if self.current is None or self.frame is None or self.running:
                if self.current is None:
                    self.status_var.set("请先在左侧列表选择一个视频。")
                return
            if not (self.off_x <= event.x <= self.off_x + self.disp_w and self.off_y <= event.y <= self.off_y + self.disp_h):
                return
            self.drag_start = (int(event.x), int(event.y))
            if self.drag_item is not None:
                self.canvas.delete(self.drag_item)
            self.drag_item = self.canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                          outline="#FFD400", width=2, dash=(5, 3))

        def _on_drag(self, event):
            if self.drag_start is None or self.drag_item is None:
                return
            x0, y0 = self.drag_start
            x1, y1 = self._clamp_to_frame(event.x, event.y)
            self.canvas.coords(self.drag_item, min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

        def _on_release(self, event):
            if self.drag_start is None or self.current is None:
                return
            x0, y0 = self.drag_start
            x1, y1 = self._clamp_to_frame(event.x, event.y)
            self.drag_start = None
            if self.drag_item is not None:
                self.canvas.delete(self.drag_item)
                self.drag_item = None
            dx0, dx1 = sorted((x0 - self.off_x, x1 - self.off_x))
            dy0, dy1 = sorted((y0 - self.off_y, y1 - self.off_y))
            if dx1 - dx0 < 6 or dy1 - dy0 < 6:
                self.status_var.set("框选范围太小，请按住鼠标左键拖出一个能盖住字幕的矩形。")
                self._render()
                return
            info = self.infos.get(self.current)
            if info is None:
                return
            rect = normalize_region(
                dx0 / self.scale, dy0 / self.scale,
                (dx1 - dx0) / self.scale, (dy1 - dy0) / self.scale,
                info.width, info.height,
            )
            if rect is None:
                self._render()
                return
            v = self.current
            replaced_default = v in self.auto_default
            if replaced_default:
                # 当前是自动沿用上一个视频的默认框：新画的框直接替换掉默认框，变成这个视频自己的框
                self.regions[v] = [rect]
                self.auto_default.discard(v)
            else:
                self.regions.setdefault(v, []).append(rect)
            self.settled.add(v)      # 手动框过：以后不再自动套用上一个视频的框
            self._refresh_list()
            self._render()
            self._update_reg_label()
            if replaced_default:
                self.status_var.set(
                    f"已为「{v.name}」重新框选并替换掉沿用自上一个视频的默认框（现在是 {v.name} 自己的框，不影响上一个视频）。"
                    "可继续拖框添加，或在左侧选择下一个视频。"
                )
            else:
                self.status_var.set(
                    f"已为「{v.name}」框选 {len(self.regions[v])} 个模糊区域。可继续拖框，或在左侧选择下一个视频（下一个视频会默认沿用这个框）。"
                )

        def undo_region(self):
            if self.current is None or self.running:
                return
            v = self.current
            regs = self.regions.get(v) or []
            if not regs:
                return
            was_default = v in self.auto_default
            regs.pop()
            self.regions[v] = regs
            self.auto_default.discard(v)
            self.settled.add(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            if was_default:
                self.status_var.set(
                    f"已撤销「{v.name}」沿用的默认框。可直接在画面上拖框为它框选自己的位置，或点「套用上一个视频的框」重新带出。"
                )

        def clear_regions(self):
            if self.current is None or self.running:
                return
            v = self.current
            if not self.regions.get(v) and v not in self.auto_default:
                return
            self.regions[v] = []
            self.auto_default.discard(v)
            self.settled.add(v)      # 明确清空：不再自动套用上一个视频的框
            self._refresh_list()
            self._render()
            self._update_reg_label()
            self.status_var.set(f"已清除「{v.name}」的选区（不会再自动套用上一个视频的框）；可直接在画面上拖框为它框选。")

        def _update_reg_label(self):
            if self.current is None:
                self.reg_text_var.set("")
                return
            regs = self.regions.get(self.current) or []
            if not regs:
                self.reg_text_var.set("该视频尚未框选字幕区域：在画面上按住鼠标左键拖动即可。")
                return
            txt = "; ".join(f"x={x}, y={y}, 宽={w}, 高={h}" for x, y, w, h in regs)
            prefix = "（橙色虚线框：自动沿用上一个视频的框，可直接用或重新拖框替换）" if self.current in self.auto_default else ""
            self.reg_text_var.set(f"{prefix}已框选 {len(regs)} 个模糊区域：{txt}")

        # ---------------- 保存地址 / 开始处理 ----------------
        def choose_output(self):
            init = existing_dir(self.out_var.get()) or fallback_dir()
            kwargs = {"parent": self, "title": "选择模糊后视频的保存地址"}
            if init:
                kwargs["initialdir"] = init
            try:
                d = filedialog.askdirectory(**kwargs) or ""
            except Exception:
                kwargs.pop("parent", None)
                d = filedialog.askdirectory(**kwargs) or ""
            if d:
                self.out_var.set(str(Path(d)))

        def _valid_regions(self, v: Path) -> list[tuple[int, int, int, int]]:
            info = self.infos.get(v)
            if info is None:
                return []
            out: list[tuple[int, int, int, int]] = []
            for r in self.regions.get(v) or []:
                nr = normalize_region(r[0], r[1], r[2], r[3], info.width, info.height)
                if nr:
                    out.append(nr)
            return out

        def start(self):
            if self.running:
                return
            if not self.videos:
                messagebox.showwarning(APP_TITLE, "请先点「① 添加视频…」多选要处理的视频。", parent=self)
                return
            tasks: list[tuple[Path, list[tuple[int, int, int, int]]]] = []
            for v in self.videos:
                regs = self._valid_regions(v)
                if regs:
                    tasks.append((v, regs))
            if not tasks:
                messagebox.showwarning(
                    APP_TITLE,
                    "还没有为任何视频框选字幕位置。\n请先在左侧选中视频，然后在右侧画面上按住鼠标左键拖动，框出字幕区域。",
                    parent=self,
                )
                return
            out_txt = self.out_var.get().strip().strip('"')
            if not out_txt:
                messagebox.showwarning(APP_TITLE, "请先选择「③ 保存地址」。", parent=self)
                return
            missing = missing_packages()
            if missing:
                ok = messagebox.askyesno(
                    APP_TITLE,
                    "检测到缺少以下依赖：\n  " + "\n  ".join(missing) +
                    "\n\n是否现在自动安装？（需要联网，使用当前 Python 的 pip）",
                    parent=self,
                )
                if not ok:
                    self._append_log("缺少依赖：" + ", ".join(missing))
                    return
                self._append_log("正在安装依赖，请稍候…")
                self.update_idletasks()
                if not install_packages(missing, self._append_log):
                    messagebox.showerror(APP_TITLE, "依赖安装失败，请查看日志后手动安装。", parent=self)
                    return
            out_dir = Path(out_txt)
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror(APP_TITLE, f"无法创建保存目录：\n{exc}", parent=self)
                return

            skipped = len(self.videos) - len(tasks)
            self.running = True
            self.cancel_event.clear()
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
            self.progress_var.set(0.0)
            self.status_var.set("开始模糊处理…")
            self._append_log("=" * 60)
            if skipped:
                self._append_log(f"提示：有 {skipped} 个视频未框选字幕区域，将跳过不处理。")

            def worker():
                try:
                    stats = blur_videos(
                        tasks, out_dir,
                        log=lambda t: self.msg_queue.put(("log", t)),
                        progress=lambda r, l: self.msg_queue.put(("progress", r, l)),
                        cancel_event=self.cancel_event,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.msg_queue.put(("log", f"发生错误：{exc}"))
                    stats = {"error": str(exc)}
                self.msg_queue.put(("done", stats))

            self.worker = threading.Thread(target=worker, daemon=True)
            self.worker.start()

        def stop(self):
            if self.running:
                self.cancel_event.set()
                self.status_var.set("正在停止（等待当前视频写完）…")
                self._append_log("已请求停止，等待当前视频处理结束…")

        def _append_log(self, text: str):
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        def _drain(self):
            try:
                while True:
                    item = self.msg_queue.get_nowait()
                    kind = item[0]
                    if kind == "log":
                        self._append_log(item[1])
                    elif kind == "progress":
                        _, ratio, label = item
                        self.progress_var.set(max(0.0, min(1.0, ratio)) * 100.0)
                        self.status_var.set(label)
                    elif kind == "done":
                        self._on_done(item[1])
            except queue.Empty:
                pass
            try:
                self.drain_id = self.after(100, self._drain)
            except tk.TclError:
                self.drain_id = None

        def _on_done(self, stats: dict):
            self.running = False
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            if stats.get("error"):
                messagebox.showerror(APP_TITLE, f"处理出错：\n{stats['error']}", parent=self)
                self.status_var.set("处理出错")
                return
            for src, dst in (stats.get("outputs") or {}).items():
                self.processed[Path(src)] = dst
                self.auto_default.discard(Path(src))   # 已处理：框选区定稿，不再算“临时默认框”
            self._refresh_list()
            if stats.get("canceled"):
                self.status_var.set(f"已停止（成功 {stats.get('ok', 0)} 个）")
                messagebox.showinfo(
                    APP_TITLE,
                    f"已停止。\n\n已成功处理 {stats.get('ok', 0)} 个视频。\n保存在：\n{stats.get('output_dir')}",
                    parent=self,
                )
                return
            self.progress_var.set(100.0)
            self.status_var.set(f"完成：成功 {stats.get('ok', 0)} 个，失败 {stats.get('failed', 0)} 个")
            msg = (
                f"模糊处理完成！\n\n成功：{stats.get('ok', 0)} 个\n失败：{stats.get('failed', 0)} 个\n\n"
                f"保存位置：\n{stats.get('output_dir')}"
            )
            if stats.get("csv"):
                msg += f"\n\n记录表：\n{stats['csv']}"
            messagebox.showinfo(APP_TITLE, msg, parent=self)

        def open_output(self):
            path = self.out_var.get().strip().strip('"')
            if not path:
                return
            p = Path(path)
            if not p.exists():
                messagebox.showinfo(APP_TITLE, "保存目录还不存在，开始处理后会自动创建。", parent=self)
                return
            try:
                if sys.platform.startswith("win"):
                    os.startfile(str(p))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(p)])
                else:
                    subprocess.Popen(["xdg-open", str(p)])
            except Exception as exc:  # noqa: BLE001
                messagebox.showinfo(APP_TITLE, f"无法打开目录：{exc}", parent=self)

        def _on_close(self):
            if self.running:
                if not messagebox.askyesno(APP_TITLE, "正在模糊处理中，确定停止并关闭窗口吗？", parent=self):
                    return
                self.cancel_event.set()
            try:
                self.destroy()
            except Exception:
                pass

    return BlurWindow(parent)


# --------------------------------------------------------------------------- #
# 「全套流程：先拆分镜，再按源视频字幕框逐个分镜模糊」窗口
# --------------------------------------------------------------------------- #

def open_pipeline_window(parent):
    """全套流程窗口：
    ① 选择视频文件夹（含子文件夹）或多选视频文件 → ② 为每个源视频框选字幕位置
    （默认沿用上一个视频的框，可逐个调整，每个源视频用自己的框）
    → ③ 分割灵敏度（默认 85%）→ ④ 保存地址 → ⑤ 开始：先拆分镜，再把该源视频切出来的
    所有分镜按这个源视频的字幕框逐个模糊，保存到本地。
    """
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    def existing_dir(path_text: str) -> str:
        try:
            txt = (path_text or "").strip().strip('"')
            if txt and Path(txt).is_dir():
                return str(Path(txt))
        except (OSError, ValueError):
            pass
        return ""

    def fallback_dir() -> str:
        home = Path.home()
        for cand in (home / "Videos", home / "视频", home / "Desktop", home):
            try:
                if cand.is_dir():
                    return str(cand)
            except OSError:
                pass
        return ""

    class PipelineWindow(tk.Toplevel):
        PW, PH = 620, 350

        def __init__(self, master):
            super().__init__(master)
            self.title(f"{APP_TITLE} · 全套流程：拆分镜 + 按源视频字幕位置模糊")
            apply_window_icon(self, tk)
            self.geometry("1180x860")
            self.minsize(1100, 790)
            try:
                if master.state() != "withdrawn":
                    self.transient(master)
            except Exception:
                pass

            self.videos: list[Path] = []
            self.labels: dict[Path, str] = {}
            self.infos: dict[Path, VideoInfo] = {}
            self.regions: dict[Path, list[tuple[int, int, int, int]]] = {}
            self.processed: dict[Path, str] = {}
            self.times: dict[Path, float] = {}
            # 「自动沿用上一个视频的框」相关状态：
            # auto_default = 当前区域是自动带自上一个视频、还没被手动改过的视频；
            # settled = 已经手动框选或明确清除过（不再自动套用上一个视频的框）的视频。
            self.auto_default: set[Path] = set()
            self.settled: set[Path] = set()
            self.base_dir: Path | None = None
            self.current: Path | None = None
            self.frame = None
            self.photo = None
            self.scale = 1.0
            self.off_x = 0
            self.off_y = 0
            self.disp_w = 0
            self.disp_h = 0
            self.drag_start: tuple[int, int] | None = None
            self.drag_item = None

            self.out_var = tk.StringVar()
            self.sensitivity_var = tk.DoubleVar(value=float(DEFAULT_SENSITIVITY))
            self.threshold_var = tk.StringVar(value="")
            self.preview_blur_var = tk.BooleanVar(value=False)
            self.inherit_var = tk.BooleanVar(value=True)
            self.face_var = tk.BooleanVar(value=True)
            self.time_var = tk.StringVar(value="—")
            self.info_var = tk.StringVar(value="尚未添加视频")
            self.reg_text_var = tk.StringVar(value="")
            self.status_var = tk.StringVar(
                value="① 点「选择视频文件夹…」扫描全部源视频（含子文件夹）→ ② 逐个为源视频框选字幕位置 → ③ 灵敏度 → ④ 保存地址 → ⑤ 开始全套处理"
            )
            self.progress_var = tk.DoubleVar(value=0.0)

            self.cancel_event = threading.Event()
            self.worker: threading.Thread | None = None
            self.msg_queue: "queue.Queue[tuple]" = queue.Queue()
            self.running = False
            self.drain_id = None

            self._build()
            self._refresh_threshold_label()
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self.bind("<Destroy>", self._on_destroy, add="+")
            self.drain_id = self.after(100, self._drain)

        def _on_destroy(self, event):
            if event.widget is self and self.drain_id is not None:
                try:
                    self.after_cancel(self.drain_id)
                except Exception:
                    pass
                self.drain_id = None

        # ---------------- 界面 ----------------
        def _build(self):
            pad = {"padx": 10, "pady": 6}

            top = ttk.Frame(self)
            top.pack(fill="x", **pad)
            ttk.Button(top, text="① 选择视频文件夹…（含子文件夹）", command=self.choose_folder).pack(side="left")
            ttk.Button(top, text="添加视频文件…（可多选）", command=self.add_files).pack(side="left", padx=(6, 0))
            ttk.Button(top, text="移除所选", command=self.remove_selected).pack(side="left", padx=(6, 0))
            ttk.Button(top, text="清空列表", command=self.clear_videos).pack(side="left", padx=(6, 0))
            self.count_label = ttk.Label(top, text="共 0 个源视频，已框选 0 个", foreground="#555555")
            self.count_label.pack(side="right")

            body = ttk.Frame(self)
            body.pack(fill="both", expand=True, padx=10, pady=(0, 4))

            left = ttk.LabelFrame(body, text=" 源视频列表（逐个框选字幕位置） ")
            left.pack(side="left", fill="y", padx=(0, 8))
            lb_wrap = ttk.Frame(left)
            lb_wrap.pack(fill="both", expand=True, padx=6, pady=6)
            self.listbox = tk.Listbox(lb_wrap, width=32, height=19, activestyle="dotbox", exportselection=False)
            lb_scroll = ttk.Scrollbar(lb_wrap, orient="vertical", command=self.listbox.yview)
            self.listbox.configure(yscrollcommand=lb_scroll.set)
            lb_scroll.pack(side="right", fill="y")
            self.listbox.pack(side="left", fill="both", expand=True)
            self.listbox.bind("<<ListboxSelect>>", self._on_select)
            ttk.Label(left, text="○ 未框选   ◉ 已框选   ✔ 已处理", foreground="#666666").pack(anchor="w", padx=8, pady=(0, 2))
            ttk.Label(
                left,
                text="橙色虚线框 = 自动沿用上一个视频的框\n"
                     "（A 框好后切到 B 自动带出 A 的框；\n"
                     " 每个源视频各自独立，改 B 不影响 A；\n"
                     " 该源视频切出的所有分镜都按这个框模糊）",
                foreground="#c77700", justify="left",
            ).pack(anchor="w", padx=8, pady=(0, 4))
            ttk.Label(left, text="点列表里的源视频，在右侧画面拖框选出字幕位置。", foreground="#666666", justify="left",
                      wraplength=250).pack(anchor="w", padx=8, pady=(0, 8))

            right = ttk.LabelFrame(body, text=" ② 为当前源视频框选字幕位置（它的所有分镜都会按这个位置模糊；可框多个） ")
            right.pack(side="left", fill="both", expand=True)
            ttk.Label(right, textvariable=self.info_var, foreground="#333333", wraplength=760, justify="left").pack(anchor="w", padx=8, pady=(6, 2))
            self.canvas = tk.Canvas(right, width=self.PW, height=self.PH, bg="#111111", highlightthickness=0, cursor="crosshair")
            self.canvas.pack(padx=8, pady=2)
            self.canvas.bind("<ButtonPress-1>", self._on_press)
            self.canvas.bind("<B1-Motion>", self._on_drag)
            self.canvas.bind("<ButtonRelease-1>", self._on_release)

            trow = ttk.Frame(right)
            trow.pack(fill="x", padx=8, pady=(4, 0))
            ttk.Label(trow, text="预览帧：").pack(side="left")
            self.time_scale = ttk.Scale(trow, from_=0, to=1000, orient="horizontal", command=self._on_time_scale)
            self.time_scale.pack(side="left", fill="x", expand=True, padx=(4, 8))
            self.time_scale.bind("<ButtonRelease-1>", self._on_time_release)
            self.time_scale.bind("<KeyRelease>", self._on_time_release)
            ttk.Label(trow, textvariable=self.time_var, width=18).pack(side="left")
            ttk.Button(trow, text="刷新画面", command=self._on_time_release).pack(side="left", padx=(6, 0))

            rrow = ttk.Frame(right)
            rrow.pack(fill="x", padx=8, pady=(6, 2))
            ttk.Button(rrow, text="撤销上一框", command=self.undo_region).pack(side="left")
            ttk.Button(rrow, text="清除本视频选区", command=self.clear_regions).pack(side="left", padx=(6, 0))
            ttk.Button(rrow, text="套用上一个视频的框", command=self.apply_prev_regions).pack(side="left", padx=(6, 0))
            ttk.Checkbutton(rrow, text="模糊预览（近似）", variable=self.preview_blur_var, command=self._render).pack(side="left", padx=(10, 0))
            ttk.Checkbutton(rrow, text="自动沿用上一个视频的框", variable=self.inherit_var, command=self._on_inherit_toggle).pack(side="left", padx=(10, 0))
            ttk.Label(right, textvariable=self.reg_text_var, foreground="#1f5faf", wraplength=760, justify="left").pack(anchor="w", padx=8, pady=(2, 6))

            bottom = ttk.Frame(self)
            bottom.pack(fill="x", padx=10, pady=(0, 8))

            srow = ttk.Frame(bottom)
            srow.pack(fill="x", pady=(0, 4))
            ttk.Label(srow, text="③ 分割灵敏度：").pack(side="left")
            self.scale = ttk.Scale(srow, from_=0, to=100, orient="horizontal",
                                   variable=self.sensitivity_var, command=self._on_scale)
            self.scale.pack(side="left", fill="x", expand=True, padx=(4, 8))
            self.spin = ttk.Spinbox(srow, from_=0, to=100, width=6, textvariable=self.sensitivity_var,
                                    command=self._on_spin, validate="focusout", validatecommand=self._validate_spin)
            self.spin.pack(side="left")
            self.spin.bind("<KeyRelease>", lambda _e: self._on_spin())
            ttk.Label(srow, text="%").pack(side="left", padx=(2, 0))
            ttk.Label(srow, textvariable=self.threshold_var, foreground="#1f5faf").pack(side="left", padx=(10, 0))

            frow = ttk.Frame(bottom)
            frow.pack(fill="x", pady=(0, 4))
            ttk.Checkbutton(
                frow, variable=self.face_var,
                text="识别人脸：拆分镜时发现人脸的分镜自动删除（不保存、不模糊）",
            ).pack(side="left")
            ttk.Label(frow, text="默认开启；取消勾选则保留含人脸的分镜",
                      foreground="#666666").pack(side="left", padx=(8, 0))

            orow = ttk.Frame(bottom)
            orow.pack(fill="x", pady=(0, 6))
            ttk.Label(orow, text="④ 保存地址：").pack(side="left")
            ttk.Entry(orow, textvariable=self.out_var).pack(side="left", fill="x", expand=True, padx=6)
            ttk.Button(orow, text="选择保存位置…", command=self.choose_output).pack(side="left")

            brow = ttk.Frame(bottom)
            brow.pack(fill="x", pady=(0, 4))
            self.start_btn = ttk.Button(brow, text="⑤ 开始全套处理（拆分镜 + 字幕模糊）", command=self.start)
            self.start_btn.pack(side="left")
            self.stop_btn = ttk.Button(brow, text="停止", command=self.stop, state="disabled")
            self.stop_btn.pack(side="left", padx=8)
            ttk.Button(brow, text="打开保存目录", command=self.open_output).pack(side="right")

            ttk.Progressbar(bottom, variable=self.progress_var, maximum=100.0).pack(fill="x", pady=(2, 2))
            ttk.Label(bottom, textvariable=self.status_var, foreground="#333333", wraplength=1120, justify="left").pack(anchor="w", pady=(0, 4))

            log_frame = ttk.LabelFrame(bottom, text=" 运行日志 ")
            log_frame.pack(fill="x")
            self.log_text = tk.Text(log_frame, height=4, wrap="word", font=("Consolas", 9))
            lscroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
            self.log_text.configure(yscrollcommand=lscroll.set)
            lscroll.pack(side="right", fill="y")
            self.log_text.pack(side="left", fill="both", expand=True)
            self.log_text.configure(state="disabled")

        # ---------------- 灵敏度 ----------------
        def _validate_spin(self):
            txt = self.spin.get().strip()
            if txt == "":
                return True
            try:
                v = float(txt)
                return 0 <= v <= 100
            except ValueError:
                return False

        def _on_scale(self, _value=None):
            try:
                v = int(round(float(self.sensitivity_var.get())))
            except Exception:
                return
            v = max(0, min(100, v))
            self.sensitivity_var.set(v)
            self._refresh_threshold_label()

        def _on_spin(self):
            try:
                v = float(self.spin.get())
            except ValueError:
                return
            v = max(0.0, min(100.0, v))
            self.sensitivity_var.set(int(round(v)))
            self._refresh_threshold_label()

        def _refresh_threshold_label(self):
            try:
                s = float(self.sensitivity_var.get())
            except Exception:
                s = DEFAULT_SENSITIVITY
            self.threshold_var.set(f"检测阈值 ≈ {sensitivity_to_threshold(s):g}（越高切得越细）")

        # ---------------- 默认框：自动沿用「上一个视频」的框 ----------------
        def _scale_regions(self, regs, src_info, dst_info):
            if not regs or dst_info is None:
                return []
            if src_info is None:
                src_info = dst_info
            sx = dst_info.width / max(1, src_info.width)
            sy = dst_info.height / max(1, src_info.height)
            out: list[tuple[int, int, int, int]] = []
            for (x, y, w, h) in regs:
                nr = normalize_region(x * sx, y * sy, w * sx, h * sy, dst_info.width, dst_info.height)
                if nr:
                    out.append(nr)
            return out

        def _apply_prev_default(self, v: Path) -> str | None:
            """把列表中「v 前面最近一个已框选视频」的框，复制成 v 自己的默认框（独立副本）。"""
            info = self.infos.get(v)
            if info is None or v not in self.videos:
                return None
            idx = self.videos.index(v)
            for j in range(idx - 1, -1, -1):
                pv = self.videos[j]
                regs = self.regions.get(pv) or []
                if not regs:
                    continue
                copied = self._scale_regions(regs, self.infos.get(pv), info)
                if not copied:
                    continue
                self.regions[v] = copied
                self.auto_default.add(v)
                return pv.name
            return None

        def apply_prev_regions(self):
            if self.current is None or self.running:
                return
            v = self.current
            src = self._apply_prev_default(v)
            if src is None:
                self.status_var.set("当前视频前面还没有已框选的视频，无法套用；请先框上前面的视频，或直接在当前画面拖框。")
                return
            self.settled.discard(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            self.status_var.set(
                f"已套用上一个视频「{src}」的框作为「{self._display_name(v)}」的默认位置（橙色虚线框）；"
                f"可直接用，也可在画面上重新拖框替换成它自己的框。"
            )

        def _on_inherit_toggle(self):
            if self.running:
                self.inherit_var.set(not self.inherit_var.get())
                return
            if self.inherit_var.get():
                applied = 0
                for v in self.videos:
                    if self.regions.get(v) or v in self.settled:
                        continue
                    if self._apply_prev_default(v):
                        applied += 1
                self._refresh_list()
                self._render()
                self._update_reg_label()
                if applied:
                    self.status_var.set(f"已自动沿用上一个视频的框：{applied} 个视频带出了默认框（橙色虚线框），可逐个调整。")
                return
            removed = [v for v in self.auto_default if v not in self.processed]
            for v in list(self.auto_default):
                if v not in self.processed:
                    self.regions[v] = []
                self.auto_default.discard(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            if removed:
                self.status_var.set("已取消自动沿用：移除了自动带出的默认框（手动框选的保留，可继续在画面上拖框）。")

        # ---------------- 视频列表 ----------------
        def _display_name(self, v: Path) -> str:
            return self.labels.get(v, v.name)

        def _refresh_list(self, keep_selection: bool = True):
            cur = self.current
            self.listbox.delete(0, "end")
            framed = 0
            for v in self.videos:
                regs = self.regions.get(v) or []
                if regs:
                    framed += 1
                if v in self.processed:
                    mark = "✔"
                    suffix = f"  [{len(regs)}区]" if regs else "  [未模糊]"
                elif regs:
                    mark = "◉"
                    suffix = f"  [{len(regs)}区·默认]" if v in self.auto_default else f"  [{len(regs)}区]"
                else:
                    mark = "○"
                    suffix = ""
                self.listbox.insert("end", f" {mark} {self._display_name(v)}{suffix}")
            if keep_selection and cur is not None and cur in self.videos:
                i = self.videos.index(cur)
                self.listbox.selection_clear(0, "end")
                self.listbox.selection_set(i)
                self.listbox.activate(i)
                self.listbox.see(i)
            self.count_label.configure(text=f"共 {len(self.videos)} 个源视频，已框选 {framed} 个")

        def _select_first_if_needed(self):
            if self.current is None and self.videos:
                self.listbox.selection_clear(0, "end")
                self.listbox.selection_set(0)
                self.listbox.activate(0)
                self.listbox.see(0)
                self._select_video(self.videos[0])

        def choose_folder(self):
            if self.running:
                return
            init = existing_dir(str(self.base_dir)) if self.base_dir else fallback_dir()
            kwargs = {"parent": self, "title": "选择视频文件夹（自动包含子文件夹里的全部视频）"}
            if init:
                kwargs["initialdir"] = init
            try:
                d = filedialog.askdirectory(**kwargs) or ""
            except Exception:
                kwargs.pop("parent", None)
                d = filedialog.askdirectory(**kwargs) or ""
            if not d:
                return
            folder = Path(d)
            found = find_videos(folder)
            if not found:
                messagebox.showinfo(APP_TITLE, "所选文件夹（含子文件夹）里没有找到视频文件。", parent=self)
                return
            if self.base_dir is None or not self.videos:
                self.base_dir = folder
            added = 0
            bad = 0
            for vp in found:
                if vp in self.videos:
                    continue
                info = probe_video_info(vp)
                if info is None:
                    bad += 1
                    continue
                try:
                    rel = vp.relative_to(folder).as_posix()
                except ValueError:
                    rel = vp.name
                self.videos.append(vp)
                self.labels[vp] = rel
                self.infos[vp] = info
                self.regions[vp] = []
                self.auto_default.discard(vp)
                self.settled.discard(vp)
                added += 1
            self._refresh_list()
            if added:
                extra = f"（其中 {bad} 个文件无法读取已跳过）" if bad else ""
                self.status_var.set(
                    f"已从文件夹「{folder}」找到并添加 {added} 个源视频（含子文件夹）{extra}。"
                    "先为第 1 个源视频框选字幕位置；之后切到下一个会自动沿用上一个视频的框（可逐个调整）。"
                )
                self._select_first_if_needed()
            else:
                self.status_var.set("没有新增视频（找到的视频都已添加过或无法读取）。")

        def add_files(self):
            if self.running:
                return
            paths = filedialog.askopenfilenames(
                parent=self,
                title="多选视频（按住 Ctrl 或 Shift 可多选）",
                filetypes=[
                    ("视频文件", "*.mp4 *.mov *.mkv *.avi *.flv *.wmv *.m4v *.webm *.ts *.mpg *.mpeg *.3gp *.m2ts"),
                    ("所有文件", "*.*"),
                ],
            )
            if not paths:
                return
            if isinstance(paths, str):
                paths = (paths,)
            added: list[Path] = []
            bad: list[str] = []
            for p in paths:
                vp = Path(p)
                if vp in self.videos:
                    continue
                info = probe_video_info(vp)
                if info is None:
                    bad.append(vp.name)
                    continue
                label = vp.name
                if self.base_dir is not None:
                    try:
                        label = vp.relative_to(self.base_dir).as_posix()
                    except ValueError:
                        label = vp.name
                self.videos.append(vp)
                self.labels[vp] = label
                self.infos[vp] = info
                self.regions[vp] = []
                self.auto_default.discard(vp)
                self.settled.discard(vp)
                added.append(vp)
            if bad:
                messagebox.showwarning(
                    APP_TITLE,
                    "以下文件无法作为视频打开，已跳过：\n" + "\n".join(bad[:10]) + ("\n…" if len(bad) > 10 else ""),
                    parent=self,
                )
            self._refresh_list()
            if added:
                self.status_var.set(
                    f"已添加 {len(added)} 个源视频。先为第 1 个源视频框选字幕位置；之后切到下一个会自动沿用上一个视频的框。"
                )
                self._select_first_if_needed()

        def remove_selected(self):
            if self.running:
                return
            sel = self.listbox.curselection()
            if not sel or not self.videos:
                return
            idx = sel[0]
            if idx >= len(self.videos):
                return
            v = self.videos.pop(idx)
            self.labels.pop(v, None)
            self.regions.pop(v, None)
            self.infos.pop(v, None)
            self.processed.pop(v, None)
            self.times.pop(v, None)
            self.auto_default.discard(v)
            self.settled.discard(v)
            if self.current is v:
                self.current = None
                self.frame = None
                self.photo = None
                self.canvas.delete("all")
                self.info_var.set("尚未添加视频")
                self.reg_text_var.set("")
                self.time_var.set("—")
                if self.videos:
                    self._select_video(self.videos[min(idx, len(self.videos) - 1)])
            self._refresh_list()
            if not self.videos:
                self.base_dir = None
                self.status_var.set("列表已清空。点「① 选择视频文件夹…」重新选择。")

        def clear_videos(self):
            if self.running or not self.videos:
                return
            if any(self.regions.get(v) for v in self.videos):
                if not messagebox.askyesno(APP_TITLE, "确定清空视频列表和已框选的区域吗？", parent=self):
                    return
            self.videos.clear()
            self.labels.clear()
            self.infos.clear()
            self.regions.clear()
            self.processed.clear()
            self.times.clear()
            self.auto_default.clear()
            self.settled.clear()
            self.base_dir = None
            self.current = None
            self.frame = None
            self.photo = None
            self.canvas.delete("all")
            self.info_var.set("尚未添加视频")
            self.reg_text_var.set("")
            self.time_var.set("—")
            self.time_scale.set(0)
            self._refresh_list()
            self.status_var.set("列表已清空。点「① 选择视频文件夹…」重新选择。")

        def _on_select(self, _event=None):
            sel = self.listbox.curselection()
            if not sel:
                return
            idx = sel[0]
            if idx < len(self.videos):
                self._select_video(self.videos[idx])

        # ---------------- 画面预览 / 框选 ----------------
        def _select_video(self, v: Path):
            if self.current is v:
                self._update_reg_label()
                return
            if self.current is not None:
                self.times[self.current] = self._current_seconds()
            self.current = v
            info = self.infos.get(v) or probe_video_info(v)
            if info is None:
                self.frame = None
                self._render()
                self.info_var.set(f"{self._display_name(v)}（无法读取视频）")
                return
            self.infos[v] = info
            dur = info.duration
            t = self.times.get(v)
            if t is None:
                t = max(0.0, min(dur * 0.3, max(0.0, dur - 0.05))) if dur > 0 else 0.0
            self.times[v] = t
            self.time_scale.set(0 if dur <= 0 else max(0.0, min(1000.0, t / dur * 1000.0)))
            self._update_time_label()
            self.info_var.set(
                f"{self._display_name(v)}   ·   {info.width}×{info.height}   ·   {dur:.1f}s" if dur > 0
                else f"{self._display_name(v)}   ·   {info.width}×{info.height}"
            )
            # 自动沿用上一个视频的框（逻辑同「仅模糊字幕」窗口）
            inherited_src: str | None = None
            if self.inherit_var.get() and not self.running:
                cur_regs = list(self.regions.get(v) or [])
                if v in self.auto_default:
                    self.regions[v] = []
                    self.auto_default.discard(v)
                    inherited_src = self._apply_prev_default(v)
                elif not cur_regs and v not in self.settled:
                    inherited_src = self._apply_prev_default(v)
                if list(self.regions.get(v) or []) != cur_regs:
                    self._refresh_list()
            self._load_and_render()
            self._update_reg_label()
            if inherited_src:
                self.status_var.set(
                    f"「{self._display_name(v)}」已自动沿用上一个视频「{inherited_src}」的框作为默认位置（橙色虚线框）。"
                    f"可以直接用，也可以直接在画面上拖框替换成它自己的框（不会影响上一个视频）。"
                )

        def _current_seconds(self) -> float:
            if self.current is None:
                return 0.0
            info = self.infos.get(self.current)
            if not info or info.duration <= 0:
                return 0.0
            return info.duration * float(self.time_scale.get()) / 1000.0

        def _on_time_scale(self, _value=None):
            self._update_time_label()

        def _update_time_label(self):
            if self.current is None:
                self.time_var.set("—")
                return
            info = self.infos.get(self.current)
            if not info or info.duration <= 0:
                self.time_var.set("—")
                return
            t = info.duration * float(self.time_scale.get()) / 1000.0
            self.time_var.set(f"{t:.1f}s / {info.duration:.1f}s")

        def _on_time_release(self, _event=None):
            if self.current is None:
                return
            self.times[self.current] = self._current_seconds()
            self._load_and_render()

        def _load_and_render(self):
            if self.current is None:
                self.frame = None
                self._render()
                return
            t = self.times.get(self.current, 0.0)
            frame = read_video_frame(self.current, t)
            if frame is None:
                self.frame = None
                self.status_var.set(f"无法读取画面：{self._display_name(self.current)}")
            else:
                self.frame = frame
            self._render()

        def _render(self, _event=None):
            self.canvas.delete("all")
            self.drag_item = None
            frame = self.frame
            if frame is None:
                self.photo = None
                return
            import cv2  # type: ignore
            fh, fw = frame.shape[:2]
            if fw <= 0 or fh <= 0:
                return
            self.scale = min(self.PW / fw, self.PH / fh)
            dw = max(1, int(round(fw * self.scale)))
            dh = max(1, int(round(fh * self.scale)))
            self.disp_w, self.disp_h = dw, dh
            self.off_x = (self.PW - dw) // 2
            self.off_y = (self.PH - dh) // 2
            disp = cv2.resize(frame, (dw, dh), interpolation=cv2.INTER_AREA if self.scale < 1 else cv2.INTER_LINEAR)
            regs = (self.regions.get(self.current) or []) if self.current is not None else []
            if self.preview_blur_var.get():
                for (x, y, w, h) in regs:
                    rx0 = max(0, min(dw, int(round(self.off_x + x * self.scale))))
                    ry0 = max(0, min(dh, int(round(self.off_y + y * self.scale))))
                    rx1 = max(0, min(dw, int(round(self.off_x + (x + w) * self.scale))))
                    ry1 = max(0, min(dh, int(round(self.off_y + (y + h) * self.scale))))
                    if rx1 - rx0 < 2 or ry1 - ry0 < 2:
                        continue
                    roi = disp[ry0:ry1, rx0:rx1]
                    k = int(max(15, min(101, min(rx1 - rx0, ry1 - ry0) * 0.5)))
                    k = k if k % 2 == 1 else k + 1
                    disp[ry0:ry1, rx0:rx1] = cv2.GaussianBlur(roi, (k, k), 0)
            ok, buf = cv2.imencode(".png", disp)
            if ok:
                self.photo = tk.PhotoImage(data=base64.b64encode(buf.tobytes()).decode("ascii"))
                self.canvas.create_image(self.off_x, self.off_y, anchor="nw", image=self.photo)
            is_default = self.current in self.auto_default
            edge = "#FFA726" if is_default else "#00E5FF"
            for i, (x, y, w, h) in enumerate(regs, start=1):
                x0 = self.off_x + x * self.scale
                y0 = self.off_y + y * self.scale
                x1 = x0 + w * self.scale
                y1 = y0 + h * self.scale
                if is_default:
                    self.canvas.create_rectangle(x0, y0, x1, y1, outline=edge, width=2, dash=(6, 4))
                else:
                    self.canvas.create_rectangle(x0, y0, x1, y1, outline=edge, width=2)
                self.canvas.create_text(x0 + 4, y0 + 2, anchor="nw",
                                        text=(f"默认框 {i}" if is_default else f"字幕区 {i}"), fill=edge,
                                        font=("Microsoft YaHei UI", 9, "bold"))

        def _clamp_to_frame(self, x, y):
            x0, y0 = self.off_x, self.off_y
            x1, y1 = x0 + self.disp_w, y0 + self.disp_h
            return max(x0, min(int(x), x1)), max(y0, min(int(y), y1))

        def _on_press(self, event):
            if self.current is None or self.frame is None or self.running:
                if self.current is None:
                    self.status_var.set("请先在左侧列表选择一个视频。")
                return
            if not (self.off_x <= event.x <= self.off_x + self.disp_w and self.off_y <= event.y <= self.off_y + self.disp_h):
                return
            self.drag_start = (int(event.x), int(event.y))
            if self.drag_item is not None:
                self.canvas.delete(self.drag_item)
            self.drag_item = self.canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                          outline="#FFD400", width=2, dash=(5, 3))

        def _on_drag(self, event):
            if self.drag_start is None or self.drag_item is None:
                return
            x0, y0 = self.drag_start
            x1, y1 = self._clamp_to_frame(event.x, event.y)
            self.canvas.coords(self.drag_item, min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

        def _on_release(self, event):
            if self.drag_start is None or self.current is None:
                return
            x0, y0 = self.drag_start
            x1, y1 = self._clamp_to_frame(event.x, event.y)
            self.drag_start = None
            if self.drag_item is not None:
                self.canvas.delete(self.drag_item)
                self.drag_item = None
            dx0, dx1 = sorted((x0 - self.off_x, x1 - self.off_x))
            dy0, dy1 = sorted((y0 - self.off_y, y1 - self.off_y))
            if dx1 - dx0 < 6 or dy1 - dy0 < 6:
                self.status_var.set("框选范围太小，请按住鼠标左键拖出一个能盖住字幕的矩形。")
                self._render()
                return
            info = self.infos.get(self.current)
            if info is None:
                return
            rect = normalize_region(
                dx0 / self.scale, dy0 / self.scale,
                (dx1 - dx0) / self.scale, (dy1 - dy0) / self.scale,
                info.width, info.height,
            )
            if rect is None:
                self._render()
                return
            v = self.current
            replaced_default = v in self.auto_default
            if replaced_default:
                self.regions[v] = [rect]
                self.auto_default.discard(v)
            else:
                self.regions.setdefault(v, []).append(rect)
            self.settled.add(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            if replaced_default:
                self.status_var.set(
                    f"已为「{self._display_name(v)}」重新框选并替换掉沿用自上一个视频的默认框（现在是它自己的框，不影响上一个视频）。"
                    "可继续拖框添加，或在左侧选择下一个视频。"
                )
            else:
                self.status_var.set(
                    f"已为「{self._display_name(v)}」框选 {len(self.regions[v])} 个模糊区域；它的所有分镜都会按这个位置模糊。"
                    "可继续拖框，或在左侧选择下一个视频（下一个视频会默认沿用这个框）。"
                )

        def undo_region(self):
            if self.current is None or self.running:
                return
            v = self.current
            regs = self.regions.get(v) or []
            if not regs:
                return
            was_default = v in self.auto_default
            regs.pop()
            self.regions[v] = regs
            self.auto_default.discard(v)
            self.settled.add(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            if was_default:
                self.status_var.set(
                    f"已撤销「{self._display_name(v)}」沿用的默认框。可直接在画面上拖框为它框选自己的位置，或点「套用上一个视频的框」重新带出。"
                )

        def clear_regions(self):
            if self.current is None or self.running:
                return
            v = self.current
            if not self.regions.get(v) and v not in self.auto_default:
                return
            self.regions[v] = []
            self.auto_default.discard(v)
            self.settled.add(v)
            self._refresh_list()
            self._render()
            self._update_reg_label()
            self.status_var.set(f"已清除「{self._display_name(v)}」的选区（不会再自动套用上一个视频的框）；可直接在画面上拖框为它框选。")

        def _update_reg_label(self):
            if self.current is None:
                self.reg_text_var.set("")
                return
            regs = self.regions.get(self.current) or []
            if not regs:
                self.reg_text_var.set("该源视频尚未框选字幕区域：在画面上按住鼠标左键拖动即可（不框选则该视频的分镜不模糊）。")
                return
            txt = "; ".join(f"x={x}, y={y}, 宽={w}, 高={h}" for x, y, w, h in regs)
            prefix = "（橙色虚线框：自动沿用上一个视频的框，可直接用或重新拖框替换）" if self.current in self.auto_default else ""
            self.reg_text_var.set(f"{prefix}已框选 {len(regs)} 个模糊区域：{txt}（该视频的所有分镜都按此模糊）")

        # ---------------- 保存地址 / 开始全套处理 ----------------
        def choose_output(self):
            init = existing_dir(self.out_var.get()) or existing_dir(str(self.base_dir)) or fallback_dir()
            kwargs = {"parent": self, "title": "选择保存地址（模糊后的分镜将保存到这里）"}
            if init:
                kwargs["initialdir"] = init
            try:
                d = filedialog.askdirectory(**kwargs) or ""
            except Exception:
                kwargs.pop("parent", None)
                d = filedialog.askdirectory(**kwargs) or ""
            if d:
                self.out_var.set(str(Path(d)))

        def _valid_regions(self, v: Path) -> list[tuple[int, int, int, int]]:
            info = self.infos.get(v)
            if info is None:
                return []
            out: list[tuple[int, int, int, int]] = []
            for r in self.regions.get(v) or []:
                nr = normalize_region(r[0], r[1], r[2], r[3], info.width, info.height)
                if nr:
                    out.append(nr)
            return out

        def start(self):
            if self.running:
                return
            if not self.videos:
                messagebox.showwarning(APP_TITLE, "请先点「① 选择视频文件夹…」或「添加视频文件…」添加源视频。", parent=self)
                return
            framed = [v for v in self.videos if self._valid_regions(v)]
            if not framed:
                messagebox.showwarning(
                    APP_TITLE,
                    "还没有为任何视频框选字幕位置。\n请先在左侧选中源视频，然后在右侧画面上按住鼠标左键拖动，框出字幕区域。",
                    parent=self,
                )
                return
            out_txt = self.out_var.get().strip().strip('"')
            if not out_txt:
                messagebox.showwarning(APP_TITLE, "请先选择「④ 保存地址」。", parent=self)
                return
            out_dir = Path(out_txt)
            if self.base_dir is not None:
                try:
                    ro = out_dir.resolve()
                    rb = self.base_dir.resolve()
                    if ro == rb or ro.is_relative_to(rb):
                        messagebox.showwarning(
                            APP_TITLE,
                            "保存地址不能和视频文件夹相同，也不能放在视频文件夹里面。\n"
                            "否则下次扫描会把切出来的分镜当成源视频。\n请另选一个保存位置。",
                            parent=self,
                        )
                        return
                except Exception:
                    pass
            unframed = [v for v in self.videos if not self._valid_regions(v)]
            if unframed:
                names = "\n".join("  · " + self._display_name(v) for v in unframed[:8])
                if len(unframed) > 8:
                    names += "\n  …"
                if not messagebox.askyesno(
                    APP_TITLE,
                    f"以下 {len(unframed)} 个源视频还没有框选字幕位置：\n{names}\n\n"
                    "它们仍会拆分镜，但分镜不做字幕模糊。\n\n是否继续？（选「否」返回继续框选）",
                    parent=self,
                ):
                    return
            missing = missing_packages()
            if missing:
                ok = messagebox.askyesno(
                    APP_TITLE,
                    "检测到缺少以下依赖：\n  " + "\n  ".join(missing) +
                    "\n\n是否现在自动安装？（需要联网，使用当前 Python 的 pip）",
                    parent=self,
                )
                if not ok:
                    self._append_log("缺少依赖：" + ", ".join(missing))
                    return
                self._append_log("正在安装依赖，请稍候…")
                self.update_idletasks()
                if not install_packages(missing, self._append_log):
                    messagebox.showerror(APP_TITLE, "依赖安装失败，请查看日志后手动安装。", parent=self)
                    return
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror(APP_TITLE, f"无法创建保存目录：\n{exc}", parent=self)
                return

            try:
                sensitivity = float(self.sensitivity_var.get())
            except Exception:
                sensitivity = DEFAULT_SENSITIVITY
            sensitivity = max(0.0, min(100.0, sensitivity))
            self.sensitivity_var.set(int(round(sensitivity)))

            videos = list(self.videos)
            regions_map = {v: self._valid_regions(v) for v in videos}
            rel_paths = {v: self._display_name(v) for v in videos}
            skipped = len(unframed)
            remove_faces = bool(self.face_var.get())

            self.running = True
            self.cancel_event.clear()
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
            self.progress_var.set(0.0)
            self.status_var.set("开始全套处理：先拆分镜，再按源视频字幕位置逐个分镜模糊…")
            self._append_log("=" * 60)
            if skipped:
                self._append_log(f"提示：有 {skipped} 个源视频未框选字幕位置，它们的分镜将只拆分不模糊。")

            def worker():
                try:
                    stats = process_pipeline(
                        videos, rel_paths, out_dir, regions_map, sensitivity,
                        log=lambda t: self.msg_queue.put(("log", t)),
                        progress=lambda r, l: self.msg_queue.put(("progress", r, l)),
                        cancel_event=self.cancel_event,
                        remove_faces=remove_faces,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.msg_queue.put(("log", f"发生错误：{exc}"))
                    stats = {"error": str(exc)}
                self.msg_queue.put(("done", stats))

            self.worker = threading.Thread(target=worker, daemon=True)
            self.worker.start()

        def stop(self):
            if self.running:
                self.cancel_event.set()
                self.status_var.set("正在停止（等待当前分镜写完）…")
                self._append_log("已请求停止，等待当前分镜处理结束…")

        def _append_log(self, text: str):
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        def _drain(self):
            try:
                while True:
                    item = self.msg_queue.get_nowait()
                    kind = item[0]
                    if kind == "log":
                        self._append_log(item[1])
                    elif kind == "progress":
                        _, ratio, label = item
                        self.progress_var.set(max(0.0, min(1.0, ratio)) * 100.0)
                        self.status_var.set(label)
                    elif kind == "done":
                        self._on_done(item[1])
            except queue.Empty:
                pass
            try:
                self.drain_id = self.after(100, self._drain)
            except tk.TclError:
                self.drain_id = None

        def _on_done(self, stats: dict):
            self.running = False
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            if stats.get("error"):
                messagebox.showerror(APP_TITLE, f"处理出错：\n{stats['error']}", parent=self)
                self.status_var.set("处理出错")
                return
            for src, out in (stats.get("outputs") or {}).items():
                self.processed[Path(src)] = out
                self.auto_default.discard(Path(src))
            self._refresh_list()
            if stats.get("canceled"):
                self.status_var.set(f"已停止（已生成 {stats.get('shots', 0)} 段分镜）")
                messagebox.showinfo(
                    APP_TITLE,
                    f"已停止。\n\n已生成 {stats.get('shots', 0)} 段分镜（其中模糊 {stats.get('blurred', 0)} 段）。\n"
                    f"保存在：\n{stats.get('output_dir')}",
                    parent=self,
                )
                return
            self.progress_var.set(100.0)
            faces_removed = stats.get("faces_removed", 0)
            self.status_var.set(
                f"完成：源视频 {stats.get('videos', 0)} 个，分镜 {stats.get('shots', 0)} 段"
                f"（字幕模糊 {stats.get('blurred', 0)} 段，删除含人脸 {faces_removed} 段），失败 {stats.get('failed', 0)} 项"
            )
            msg = (
                f"全套流程完成！\n\n源视频：{stats.get('videos', 0)} 个\n"
                f"分镜：{stats.get('shots', 0)} 段（其中字幕模糊 {stats.get('blurred', 0)} 段）\n"
                f"删除含人脸镜头：{faces_removed} 段\n"
                f"失败：{stats.get('failed', 0)} 项\n\n保存位置：\n{stats.get('output_dir')}"
            )
            if stats.get("summary"):
                msg += f"\n\n汇总表：\n{stats['summary']}"
            messagebox.showinfo(APP_TITLE, msg, parent=self)

        def open_output(self):
            path = self.out_var.get().strip().strip('"')
            if not path:
                return
            p = Path(path)
            if not p.exists():
                messagebox.showinfo(APP_TITLE, "保存目录还不存在，开始处理后会自动创建。", parent=self)
                return
            try:
                if sys.platform.startswith("win"):
                    os.startfile(str(p))  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(p)])
                else:
                    subprocess.Popen(["xdg-open", str(p)])
            except Exception as exc:  # noqa: BLE001
                messagebox.showinfo(APP_TITLE, f"无法打开目录：{exc}", parent=self)

        def _on_close(self):
            if self.running:
                if not messagebox.askyesno(APP_TITLE, "正在全套处理中，确定停止并关闭窗口吗？", parent=self):
                    return
                self.cancel_event.set()
            try:
                self.destroy()
            except Exception:
                pass

    return PipelineWindow(parent)


def run_pipeline_gui_only() -> int:
    """直接打开全套流程窗口（命令行参数 --pipeline 使用）。"""
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    win = open_pipeline_window(root)

    def _close():
        try:
            win.destroy()
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    win.protocol("WM_DELETE_WINDOW", _close)
    root.mainloop()
    return 0


# --------------------------------------------------------------------------- #
# 命令行模式
# --------------------------------------------------------------------------- #

def prompt_line(label: str, default: str = "") -> str:
    suffix = f"（回车使用 {default}）" if default else ""
    try:
        val = input(f"{label}{suffix}: ").strip().strip('"').strip("'")
    except EOFError:
        val = ""
    return val or default


def relaunch_with_gui_python() -> bool:
    """当前 Python 的 tkinter 不可用时（缺 Tcl/Tk 数据文件等），尝试换一个带可用 tkinter 的本机 Python 重新打开自己。"""
    if not sys.platform.startswith("win"):
        return False
    candidates: list[str] = []
    try:
        py_launcher = shutil.which("py")
        if py_launcher:
            proc = subprocess.run(
                [py_launcher, "-c", "import sys; print(sys.executable)"],
                capture_output=True, text=True, timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                candidates.append(proc.stdout.strip())
    except Exception:
        pass
    try:
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"
        candidates += [str(p) for p in sorted(local.glob("Python3*/python.exe"))]
    except Exception:
        pass
    try:
        candidates += [str(p) for p in sorted(Path("C:/").glob("Python3*/python.exe"))]
    except Exception:
        pass

    seen: set[str] = set()
    current = str(Path(sys.executable).resolve()).lower()
    for cand in candidates:
        try:
            key = str(Path(cand).resolve()).lower()
        except Exception:
            key = cand.lower()
        if key == current or key in seen or not Path(cand).exists():
            continue
        seen.add(key)
        try:
            probe = subprocess.run(
                [cand, "-c", "import tkinter; r = tkinter.Tk(); r.withdraw(); r.destroy()"],
                capture_output=True, timeout=20,
            )
        except Exception:
            continue
        if probe.returncode != 0:
            continue
        try:
            subprocess.Popen([cand, str(Path(__file__).resolve()), *sys.argv[1:]])
            return True
        except Exception:
            continue
    return False


def run_console_prompts() -> int:
    """终端交互模式：依次询问视频文件夹、保存地址、灵敏度后开始处理。"""
    print("== 视频自动分镜分割（终端模式）==")
    in_txt = prompt_line("请选择视频文件夹（可把文件夹拖进窗口后回车）")
    out_txt = prompt_line("请选择分镜保存地址（可把文件夹拖进窗口后回车）")
    if not in_txt or not out_txt:
        print("缺少视频文件夹或保存地址。")
        return 2
    s_txt = prompt_line("分割灵敏度 0–100（越高切得越细）", str(int(DEFAULT_SENSITIVITY)))
    try:
        sensitivity = max(0.0, min(100.0, float(s_txt)))
    except ValueError:
        sensitivity = DEFAULT_SENSITIVITY
    return run_cli(Path(in_txt), Path(out_txt), sensitivity, False)


def run_cli(input_dir: Path, output_dir: Path, sensitivity: float, copy_mode: bool,
            keep_faces: bool = False) -> int:
    print(f"== {APP_TITLE} ==")
    missing = missing_packages()
    if missing:
        print("缺少依赖：" + ", ".join(missing) + "，正在尝试自动安装…")
        if not install_packages(missing, print):
            print("请手动执行：pip install scenedetect opencv-python imageio-ffmpeg")
            return 2
    if not input_dir.exists() or not input_dir.is_dir():
        print(f"视频文件夹不存在：{input_dir}")
        return 2
    try:
        ri, ro = input_dir.resolve(), output_dir.resolve()
        if ri == ro or ro.is_relative_to(ri):
            print("分镜保存地址不能和视频文件夹相同，也不能放在视频文件夹内部。")
            return 2
    except Exception:
        pass
    output_dir.mkdir(parents=True, exist_ok=True)

    last_line = {"text": ""}

    def cli_log(text: str) -> None:
        print(text, flush=True)

    def cli_progress(ratio: float, label: str) -> None:
        if label != last_line["text"]:
            last_line["text"] = label
            print(f"  进度 {ratio * 100:5.1f}%  {label}", flush=True)

    stats = process_all(
        input_dir, output_dir, sensitivity, copy_mode,
        log=cli_log, progress=cli_progress,
        cancel_event=threading.Event(),
        remove_faces=not keep_faces,
    )
    return 0 if stats.get("failed", 0) == 0 else 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="video_splitter.py",
        description="自动扫描文件夹（含子文件夹）内全部视频，按镜头切换切分为独立分镜并保存到本地。不带参数运行会打开图形界面。",
    )
    parser.add_argument("--input", "-i", help="视频文件夹（递归扫描子文件夹）")
    parser.add_argument("--output", "-o", help="分镜保存地址")
    parser.add_argument("--sensitivity", "-s", type=float, default=DEFAULT_SENSITIVITY,
                        help="分割灵敏度 0–100，默认 85；越高切得越细")
    parser.add_argument("--copy", action="store_true",
                        help="快速无损切割（不重新编码，切点按关键帧对齐；默认精确重新编码）")
    parser.add_argument("--keep-faces", action="store_true",
                        help="不删除含人脸的镜头（默认会识别人脸，发现人脸的镜头直接删除、不保存）")
    parser.add_argument("--no-gui", action="store_true", help="不打开图形界面，在终端里交互运行")
    parser.add_argument("--pipeline", action="store_true",
                        help="直接打开「全套流程」窗口：先拆分镜，再按每个源视频框选的字幕位置把它的所有分镜模糊")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # 命令行模式：给了 --input / --output 或 --no-gui
    if args.input or args.output or args.no_gui:
        input_dir = Path(args.input.strip().strip('"')) if args.input else Path(
            prompt_line("请选择视频文件夹（拖入文件夹后回车）")
        )
        output_dir = Path(args.output.strip().strip('"')) if args.output else Path(
            prompt_line("请选择分镜保存地址（拖入文件夹后回车）")
        )
        if not str(input_dir) or not str(output_dir) or str(input_dir) == "." or str(output_dir) == ".":
            print("缺少视频文件夹或保存地址。")
            return 2
        try:
            sensitivity = float(args.sensitivity)
        except (TypeError, ValueError):
            sensitivity = DEFAULT_SENSITIVITY
        sensitivity = max(0.0, min(100.0, sensitivity))
        return run_cli(input_dir, output_dir, sensitivity, args.copy, keep_faces=args.keep_faces)

    # 图形界面模式（默认）
    try:
        import tkinter
        probe = tkinter.Tk()
        probe.withdraw()
        probe.destroy()
    except Exception:
        # 当前 Python 缺少可用的 tkinter（如 Tcl/Tk 数据文件缺失）：换一个本机可用的 Python 重新打开
        if relaunch_with_gui_python():
            return 0
        print("当前 Python 的图形界面不可用，改用终端交互模式。")
        return run_console_prompts()
    # 启动时检测运行环境：依赖齐全直接进入界面；缺少依赖先询问是否自动安装
    if not ensure_dependencies_gui():
        return 2
    if args.pipeline:
        try:
            return run_pipeline_gui_only()
        except Exception as exc:  # noqa: BLE001
            print(f"全套流程窗口启动失败：{exc}")
            return 1
    try:
        return run_gui()
    except Exception as exc:  # noqa: BLE001
        print(f"图形界面启动失败：{exc}\n改用终端交互模式。")
        return run_console_prompts()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(130)