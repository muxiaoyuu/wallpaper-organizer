# 壁纸整理工具（wallpaper）

一个面向 Wallpaper Engine 壁纸库的桌面 GUI 工具：**批量整理壁纸文件夹 + 从 `.pkg` 场景包提取图片**。深色现代界面，支持浅色切换、播放列表分组、路径自动识别。

> 版本：v3.2　|　平台：Windows　|　Python 3.14

---

## 功能特性

- **壁纸批量整理**：扫描 Wallpaper Engine 壁纸目录，勾选多选，按规则改名并移动到目标目录
- **播放列表分组**：读取 `config.json`，识别软件内的播放列表（如"新文件夹/新文件夹2"），按分组筛选
- **pkg 图片提取**：无 `directories` 但有 `scene.pkg` 的壁纸，从 pkg 提取图片，命名 `01.jpg/png` 起，放入 `标题-NP` 文件夹
- **拖拽提取**：把 `.pkg` 文件拖到界面标签页，单独提取图片到 `目标目录\包名\`
- **路径自动识别**：从注册表自动定位 Steam 安装目录，推导壁纸目录和配置文件，结果缓存，失效时自动重新识别
- **现代界面**：CustomTkinter 深色主题 + pywinstyles 标题栏，浅色/深色一键切换，Word 式顶部标签栏
- **安全选择**：默认全部不选；全选/全不选只作用于当前搜索结果；整理前弹窗确认份数，避免误操作
- **整理前/整理后页面**：整理前列表标记"已整理"；整理后页可扫描目标目录的文件夹
- **文件夹融合**：勾选多个文件夹，按**图片内容**去重（非文件名）；弹窗默认勾选「删除原文件夹」和「图片重命名 001-999」；新文件夹保留原基础名+实际张数P
- **单文件夹重排**：把文件夹内图片重命名为 001-999
- **多语言文件名**：UTF-8 / 中文 GB18030 / 日文 Shift-JIS / 韩文 EUC-KR 自适应解码
- **大文件友好**：扫描只读 pkg 文件头，不解码、不全读，实测 998 MB 的 pkg 也能秒扫不卡

## 快速开始

### 方式一：直接运行（推荐）

1. 下载 `dist/壁纸整理工具.exe`（或自行打包）
2. 双击运行，无需安装 Python
3. 首次打开自动扫描壁纸，勾选后点"开始整理"

### 方式二：源码运行

```bash
pip install customtkinter pywinstyles lz4 pillow texture2ddecoder
python wallpaper_organizer_gui.py
```

### 自行打包 exe

```bat
D:\28182\two\python.exe -m PyInstaller --clean --onefile --windowed --name "壁纸整理工具" ^
  --icon app_icon.ico --add-data "app_icon.ico;." ^
  --collect-all customtkinter --collect-all pywinstyles ^
  --hidden-import darkdetect --hidden-import lz4 --hidden-import PIL --hidden-import texture2ddecoder ^
  wallpaper_organizer_gui.py
copy /Y dist\壁纸整理工具.exe 壁纸整理工具.exe
```

## 界面一览

```
壁纸整理工具（wallpaper）  v2.5      [壁纸整理][pkg提取][日志]      [☀ 浅色]

壁纸目录：[D:\steam\...\431960]       [浏览] [扫描壁纸]
目标目录：[D:\ye\good]               [浏览] [打开]
wallpaper内的分组：[全部▾]  搜索：[____]  [全选][全不选][添加图片…]

选 │ 壁纸名称              │ wallpaper内的分组 │ ID          │ 图片数 │ 来源
☑ │ NinJa阿寨寨-赎罪修女   │ 新文件夹          │ 2906473041 │ 12     │ directories
☐ │ Fantasy               │ 未分组            │ 2772653062 │ 4      │ pkg

[扫描完成：88 个壁纸（directories 17 / pkg 54）]   [仅预览] [开始整理]
```

顶部四个标签切换：**整理前**（批量整理，已整理的会标记）、**整理后**（扫描目标目录文件夹，支持 2-4 个融合去重、单文件夹重排 001-999）、**pkg提取**（拖拽单独提取）、**日志**（运行日志）。

## 命名规则

- 标题来自 `project.json`，清洗掉 `[...]`、`数字P`、`MB/GB`、非法字符，**空格改为 `-`**（连续合并为一个）
- 文件夹名：`标题-<图片数>P`，例如 `NinJa阿寨寨赎罪修女-12P`
- pkg 提取的图片：按 `01.jpg`、`02.png`… 依次编号
- 重名自动加 `_1`、`_2` 后缀

## 技术栈

| 用途 | 依赖 |
| --- | --- |
| GUI 框架 | CustomTkinter（现代深色主题） |
| 窗口美化 / 拖拽 | pywinstyles |
| pkg 解析 / 图片解码 | lz4、Pillow、texture2ddecoder |
| 打包 | PyInstaller |

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `wallpaper_organizer_gui.py` | 主程序源码 |
| `app_icon.ico` / `app_icon.png` | 软件图标 |
| `使用说明.md` | 详细使用文档 |
| `壁纸整理工具.exe` | 可直接运行的 exe（31 MB） |
| `wallpaper_organizer_settings.json` | 路径自动识别结果缓存（运行时生成） |

## 版本历史

- **v3.2** — 融合弹窗两个默认勾选（删除原文件夹 / 重命名001-999）；单文件夹重排独立按钮
- **v3.1** — 融合保留原名改数量P；融合后默认删除原文件夹（可勾选）；融合按钮简化
- **v3.0** — 整理前/整理后页面；已整理标记；文件夹内容去重融合；单文件夹 001-999 重排；多语言文件名识别
- **v2.6** — 默认不选；分组加"主页"；搜索按钮；全选作用于当前结果；整理前确认弹窗
- **v2.5** — 表头上移，布局更紧凑
- **v2.4** — 底部栏真正固定，窗口缩放不消失
- **v2.3** — 命名空格改连字符；底部栏固定宽度
- **v2.2** — 工具条上移；搜索防抖；版本号规范化
- **v2.1** — CustomTkinter 深色界面；标签栏集成标题栏；盘符大写
- **v2.0** — 字体放大；播放列表分组；pkg 提取；拖拽提取

## License

MIT
