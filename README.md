# 拾光相册助手（Photo Picker）

> **把想留下的，选出来。**  
> 一款全流程本机离线运行的桌面选片工具——支持从电脑目录、iPhone 或安卓手机读取相册，基于原始图片元信息自动完成**多维度筛选**与**连拍聚合推荐**，勾选后 **3 秒自动同步原图**到本地精选目录或百度网盘。

![拾光相册助手 · 核心特色能力](./shiguang-features.png)

---

## 核心特色

1. **多维度离线筛选（无需大模型、照片不出本机）**
   - **图片类型自动识别**：根据原始 EXIF（相机品牌型号、光圈、快门、ISO、焦距等）、分辨率与目录特征，自动归类为「相机实拍」「截图」「网络图片」「其他图片」。
   - **离线省市地域筛选 + GPS 漂移自动纠偏**：解析 EXIF / XMP 经纬度，内置完整中国地级市与港澳台坐标表及全球 GeoNames 离线库，自动归并到标准省市（如 `北京市`、`广东省 · 深圳市`），并通过时空速度检测自动修正手机基站/Wi-Fi 定位漂移。
   - **拍摄时间联动筛选**：按年份、月份与状态联动计数，快速定位目标照片。

2. **连拍自动聚合并推荐最佳照片**
   - 融合 **64 位感知哈希（dHash）+ 64 维 RGB 色彩直方图** 与拍摄时间戳，即使拍照时轻微变焦、平移或有路人经过，也能准确将同一场景的连拍自动折叠为一张堆叠卡片（大幅减少翻页量）。
   - 使用 **4×4 分块 Laplacian 清晰度评分**（防背景虚化误判），点开连拍挑片弹窗自动标注 **`★ 推荐 · 更清晰`**，支持一键选推荐图、自由单选/多选或放大 100% 原图对比。

3. **勾选后实时自动同步原图（本地目录 / 百度网盘）**
   - 勾选后 3 秒自动进入三路并行同步队列，保留原始画质、EXIF 与拍摄位置，绝不覆盖同名文件。
   - 排队和传输中支持随时单张取消或「取消全部同步」；点击绿勾可安全撤回目标副本，原始照片始终留在原处。
   - 百度网盘授权凭证存入系统凭据库（macOS Keychain / Windows 凭据管理器），**连接一次后自动续期，下次自动显示已连接**。

4. **高速扫描与断点续拷进度条**
   - **安卓 USB 直读**：6 路并发流式读取 32 KB 文件头与 EXIF 内嵌缩略图，实测可达 **200~300 张/秒**，扫描进度条实时展示进度、定位数、速度与剩余时间。
   - **iPhone USB 直读（macOS）**：基于 Apple 原生 `ImageCaptureCore` 元数据接口，无需下载整张原图即可提前获取时间、地理位置与类目。
   - **手机原图先复制模式**：支持**断点续拷与增量导入**（秒级跳过已有照片、仅复制新增照片），带实时进度条、传输速度与预计剩余时间；拷完即可拔线慢慢选片。

---

## 下载与安装

### macOS（Apple Silicon）

1. 下载安装包：[releases/ShiguangAlbum-macOS-arm64.dmg](./releases/ShiguangAlbum-macOS-arm64.dmg)（也可在右侧 **Releases** 页面下载）。
2. 双击 `.dmg` 挂载后，将 **「拾光相册助手.app」** 拖入 **Applications（应用程序）** 文件夹。
3. 首次打开若 macOS 提示“无法验证开发者”或“来自身份不明的开发者”，请在应用程序中**右键点击应用 → 打开**，或在终端执行一次：
   ```bash
   xattr -cr /Applications/拾光相册助手.app
   ```
4. 双击启动后会自动在浏览器打开 `http://127.0.0.1:18746/`。安装包已内置 Python 运行时、Pillow、HEIC 解码、离线地名库及预编译的 iPhone 读取组件，**无需安装任何额外依赖**。

### Windows（10 / 11）

- **方式一：免 Python 独立安装版（推荐）**
  1. 前往 [GitHub Releases](https://github.com/happypaul2139-svg/photo-picker/releases) 下载 `ShiguangAlbum-Windows-x64.zip`。
  2. 解压到任意英文或中文目录（建议路径不含特殊符号），双击 **`ShiguangAlbum.exe`** 即可直接使用。
- **方式二：绿色便携版（内置一键引导）**
  1. 下载仓库内 [releases/ShiguangAlbum-Windows-Portable.zip](./releases/ShiguangAlbum-Windows-Portable.zip) 并解压。
  2. 双击 **`安装并启动.bat`**（若本机尚未安装 Python，脚本会尝试通过 Windows 自带 `winget` 自动安装 Python 3.12，随后在独立虚拟环境安装依赖并启动）。
  3. 可双击 **`创建桌面快捷方式.vbs`** 在桌面生成带图标的快捷方式。

### 从源码运行（macOS / Windows / Linux）

需要 Python 3.9+（建议 3.11 以上且带 Tk）：

```bash
git clone https://github.com/happypaul2139-svg/photo-picker.git
cd photo-picker
python3 launch.py
```

- macOS 也可直接双击 `拾光相册助手.command`；Windows 可双击 `start.bat`。
- 首次启动若缺少依赖，`launch.py` 会自动在 `~/.shiguang-album/runtime` 创建隔离虚拟环境并安装 `Pillow`、`pillow-heif` 与 `geonamescache`。

---

## 百度网盘连接指南

如需将选中的照片自动同步到百度网盘，请按以下 4 步完成一次个人开发者配置（免费、仅访问 `/我的应用数据/<应用名称>/` 专属目录，不碰网盘中其他文件）：

![4 步申请百度网盘开发者并获取 AK / SK](./baidu-pan-guide.png)

1. 打开 [百度网盘开放平台](https://pan.baidu.com/union/)，登录自己的百度账号并完成**个人开发者**认证。
2. 在控制台创建**软件应用**（如命名 `拾光相册`），申请权限：必选 **上传、建目录、列表、文件信息**；如需在助手内撤回删除已同步副本，可一并申请 **管理文件**。
3. 在「应用详情 / 授权设置」中填写并保存授权回调地址 `http://127.0.0.1:8787/oauth/callback`（若端口冲突，以助手弹窗内显示地址为准），并复制 **AppKey (AK)** 与 **SecretKey (SK)**。
4. 在拾光相册助手中选择保存到「百度网盘」→ 点击「连接百度网盘」→ 填入信息并在浏览器授权页**仅勾选应用专属目录**即可。之后会自动显示 `✓ 已连接百度网盘` 并自动续期，无需重复连接。

---

## 支持的照片来源与格式

| 来源模式 | 支持格式与说明 |
| :--- | :--- |
| **电脑照片目录** | 递归扫描 `JPG / JPEG / MPO / PNG / GIF / WebP / BMP / TIF / TIFF / HEIC / HEIF`（跳过隐藏目录、RAW 与视频）。 |
| **安卓手机 · USB 直读 / 先复制原图** | 需安装 Android Platform Tools（命令行可执行 `adb`），连接一台手机并开启 USB 调试。直读支持 6 路并发快速扫元信息；先复制模式支持断点续拷与增量导入。 |
| **iPhone · USB 直读 / 先复制原图** | 用可传数据的 USB 线连接 iPhone，解锁并信任电脑。建议在手机「照片」传输设置中选「保留原片」，并提前将 iCloud 原片下载到本机。Live Photo 仅导入静态图。Windows 分支通过系统便携设备接口读取，建议先测试少量照片。 |

---

## 隐私与本地数据说明

- 程序仅监听本机回环地址 **`http://127.0.0.1:18746/`**，不向外网上传任何照片，不包含任何大模型 API 调用。
- 预览缩略图缓存、本地元信息缓存（`meta.sqlite`）、拷贝断点记录（`copy-*.sqlite`）及同步回执均保存在当前用户目录 **`~/.shiguang-album/`** 下，请勿将该目录分发给他人。
- 百度网盘 AK/SK 与刷新令牌仅保存在系统原生凭据库中（macOS Keychain / Windows Credential Manager / Linux Secret Service），不写入明文配置文件。

---

## 开发者：测试与自行打包

### 运行自动化测试

```bash
python3 test_save.py      # 百度网盘分片上传、路径与防覆盖安全测试
python3 test_iphone.py    # iPhone HEIC 与前置元数据解析测试（需 pillow-heif）
python3 test_app.py       # Playwright 浏览器端到端全流程测试（需 playwright）
```

### 本地构建安装包

- **macOS（生成 `.app` 与 `.dmg`）**：
  ```bash
  ./packaging/build_macos.sh
  ```
- **Windows（PowerShell 生成独立 `.exe` 压缩包）**：
  ```powershell
  ./packaging/build_windows.ps1
  ```
- 推送 `v*` 标签（如 `git tag v1.0.0 && git push origin v1.0.0`）时，[GitHub Actions](./.github/workflows/release.yml) 会自动在 `macos-latest` 与 `windows-latest` 上构建双平台独立包并发布到 GitHub Releases。

---

## 开源许可与致谢

- 本项目遵循 [LICENSE](./LICENSE) 开源许可。
- 百度网盘接口模块复用自 `baidu-pan-helper`，许可见 [pan/LICENSE](./pan/LICENSE)。
- 离线地名数据部分来源于 [GeoNames](https://www.geonames.org/)（CC BY 4.0），经 `geonamescache` 提供。
