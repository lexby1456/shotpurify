# 净镜 · ShotPurify

<p align="center">
  <img src="assets/icon.png" width="140" alt="ShotPurify icon">
</p>

<p align="center"><b>本地视频分镜净化工具：拆分镜 · 字幕模糊 · 人脸镜头过滤</b></p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white">
  <img alt="License" src="https://img.shields.io/badge/License-MIT-green.svg">
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey">
  <img alt="Local" src="https://img.shields.io/badge/Processing-100%25%20Local-0E8F8F">
</p>

---

## 这是什么

**净镜 ShotPurify** 是一个纯本地的视频分镜处理桌面工具（Python + Tkinter + OpenCV + PySceneDetect + FFmpeg）：

- 自动扫描文件夹里的全部视频（含子文件夹），按画面变化切分为独立分镜；
- 在预览画面上框选字幕位置，批量对视频/分镜的字幕区域做模糊；
- 拆分镜时识别人脸，**发现人脸的分镜直接删除**；
- 一条龙「全套流程」：先拆分镜，再按每个源视频自己的字幕框，把它切出来的所有分镜逐个模糊；
- 所有视频都在本机处理，不上传任何文件。

## 功能亮点

| 功能 | 说明 |
| --- | --- |
| 批量拆分镜 | 递归扫描文件夹，灵敏度 0–100 可调（默认 **85%**），支持精确重编码（保留音频）或快速无损切割 |
| 人脸镜头过滤 | 拆分镜时抽帧做人脸检测，**含人脸的镜头直接删除**（不保存、不写入分镜表）；可在界面取消勾选或命令行 `--keep-faces` 关闭 |
| 字幕模糊 | 多选视频 → 逐个在预览画面上拖动框选字幕区域（可框多个）→ 批量 `crop + boxblur + overlay` 模糊 |
| 智能默认框 | 给 A 框好后，切到 B 自动沿用 A 的框作为默认框（橙色虚线框）；B 可重新拖框替换成自己的框，各视频的框彼此独立、互不影响 |
| 全套流程 | 选文件夹 → 为每个源视频框选字幕位置 → 设置灵敏度与保存地址 → 一键完成「拆分镜 + 每个分镜按该源视频字幕框模糊」 |
| 启动环境自检 | 启动时自动检查依赖：齐全直接进入界面；缺失时弹窗询问是否自动安装，装好自动进入 |
| 明细可追溯 | 每个视频生成 `_分镜信息.csv`，根目录生成 `全部分镜汇总.csv` |

## 快速开始

环境要求：**Python 3.9+**（Windows 推荐使用带 Tkinter 的 Python 官方安装包）。

```bash
# 1. 安装依赖（也可以直接运行脚本，首次启动会检测并询问是否自动安装）
pip install -r requirements.txt

# 2. 启动图形界面
python video_splitter.py

# 3. 直接打开「全套流程」窗口
python video_splitter.py --pipeline
```

### 三种工作方式

1. **开始分镜**（主窗口）
   选择视频文件夹与分镜保存地址 → 调整灵敏度（默认 85%）→ 勾选/取消人脸识别 → 点击「开始分镜」。
2. **仅模糊字幕**（主窗口 →「仅模糊字幕…」）
   多选视频 → 逐个在预览画面上拖框选字幕位置（自动沿用上一个视频的框）→ 选保存地址 → 开始。
3. **全套流程：分镜 + 模糊字幕**（主窗口 →「全套流程：分镜 + 模糊字幕…」）
   选择视频文件夹（含子文件夹）→ 为每个源视频框选字幕位置（该源视频的所有分镜默认按这个位置模糊）→ 设置灵敏度 / 保存地址 → 一键完成。

## 命令行用法

```bash
python video_splitter.py --input "D:\视频" --output "D:\分镜输出" --sensitivity 85
python video_splitter.py --input "D:\视频" --output "D:\分镜输出" --copy        # 快速无损切割
python video_splitter.py --pipeline                                           # 打开全套流程窗口
python video_splitter.py --input "D:\视频" --output "D:\分镜输出" --keep-faces # 保留含人脸镜头
python video_splitter.py --no-gui                                             # 终端交互模式
```

| 参数 | 说明 |
| --- | --- |
| `--input`, `-i` | 视频文件夹（递归扫描子文件夹） |
| `--output`, `-o` | 分镜保存地址（不能与视频文件夹相同或在其内部） |
| `--sensitivity`, `-s` | 分割灵敏度 0–100，默认 85；越高切得越细 |
| `--copy` | 快速无损切割（关键帧对齐）；默认精确重编码并保留音频 |
| `--keep-faces` | 不删除含人脸的镜头（默认会识别人脸并删除含人脸的分镜） |
| `--pipeline` | 直接打开全套流程窗口 |
| `--no-gui` | 不打开图形界面，在终端里交互运行 |

## 输出结构

```
保存地址/
├─ 源视频名_分镜/
│  ├─ 源视频名_shot_001.mp4
│  ├─ 源视频名_shot_002.mp4
│  └─ 源视频名_分镜信息.csv
├─ 子目录/源视频名_分镜/…          # 镜像源文件夹结构
└─ 全部分镜汇总.csv
```

- 分镜文件序号沿用检测序号；被删除的含人脸镜头不保存、不写入分镜表，也不会留下空目录。
- 「仅模糊字幕」输出 `<原视频名>_模糊.mp4` 与 `字幕模糊记录.csv`。

## 灵敏度说明

`threshold = 50 × (1 − 灵敏度 / 100)`

- 85%（默认）≈ 阈值 7.5，切得较细；50% ≈ 阈值 25；100% ≈ 阈值 2（最细）。
- 数值越高越敏感、分镜段数越多；数值越低越保守，只保留明显的大场景切换。

## 依赖

- [scenedetect](https://github.com/Breakthrough/PySceneDetect) —— 镜头切换检测
- [opencv-python](https://pypi.org/project/opencv-python/) —— 画面读取、框选预览、人脸检测（Haar 正脸模型）、无 FFmpeg 时兜底
- [imageio-ffmpeg](https://pypi.org/project/imageio-ffmpeg/) —— 自带 FFmpeg，用于精确切分/模糊并保留音频

## 说明与限制

- 人脸检测使用 OpenCV 自带的 Haar 正脸模型，无需下载额外模型；对侧脸、遮挡、过小的人脸可能漏检，重要用途请人工复核。
- 纯本地处理，不联网（仅首次自动安装依赖时需要网络）。
- 命令行下默认删除含人脸镜头，如不想删除请加 `--keep-faces`；图形界面中可取消勾选「识别人脸」。

## 开源协议

[MIT License](LICENSE)