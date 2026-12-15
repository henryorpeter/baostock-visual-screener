# 桌面交易终端

双击 `KLineRadar.exe`（macOS 为 KLineRadar.app，Linux 为 KLineRadar）打开独立系统窗口，无浏览器标签页和地址栏。页面、行情接口和交易引擎沿用现有实现。

## Windows 源码启动

安装 Python 3.12 或 3.13 后，双击 `start-desktop.bat`。首次会安装桌面依赖，后续也可直接运行 `.venv\Scripts\pythonw.exe desktop.py`。源码模式沿用仓库里的数据库。

## 构建可分发版本

在对应系统安装 Python 3.13，运行：

```sh
python -m pip install -r requirements-desktop.txt
python build_desktop.py
```

完整分发 `dist/desktop/KLineRadar` 文件夹，不能只复制其中一个 exe。接收者不需要安装 Python。macOS 分发 `dist/desktop/KLineRadar.app`。GitHub Actions 的 Desktop packages 工作流可手动构建各系统产物；未执行的系统构建不代表已经验收通过。

Windows 10/11 使用 Microsoft Edge WebView2 Runtime；macOS 使用系统 WKWebView；Linux 构建前额外安装 `pywebview[qt]==6.2.1` 和 Qt 所需系统库（Ubuntu 常见为 libegl1、libopengl0）。Windows x64、Windows ARM64、Intel Mac、Apple Silicon 和 Linux 需要在各自系统/架构分别构建。32 位及旧版系统未承诺支持。公开分发的签名、公证另行配置。

## 检查软件更新

“设置 → 软件更新”显示当前软件版本，可手动检查，也可开启“启动时自动检查更新”。只查询此仓库 GitHub Releases 的最新正式版本；预发布版本、格式异常和非本仓库下载链接不会作为升级包。请求失败会显示检查失败，不会误报最新。

有更新且提供匹配系统和架构的桌面 ZIP 时，显示“下载新版本”；只有源码或没有匹配附件时，仅显示发布页。此功能检查和下载，不会自动停止后台交易或覆盖正在运行的程序。关闭自动检查仍可手动检查。

发布新版时更新 `software_update.py` 中 VERSION，按系统分别构建，将生成的 `dist/KLineRadar-Windows-x64.zip` 等附件上传到对应 `v主.次.补丁` 正式 Release，并附上 `SHA256SUMS.txt` 校验文件；仅 push 源码不会发布桌面更新。桌面下载入口始终指向最新正式 Release 的匹配附件。

也可先创建指向当前完整提交哈希的草稿 Release，再手动运行 Desktop packages 工作流并填写同版本 `release_tag`；工作流只构建 Windows 包，验证启动和资源一致性后上传 ZIP 与校验文件。它只更新版本及提交完全匹配的草稿附件，正式发布仍需在检查完成后进行。不填 `release_tag` 时继续构建各系统产物，不上传 Release。

## 数据与后台

默认端口仍为 8506，已有 KLineRadar 服务时复用，不会重启、强停或重复启动交易引擎。复用时显示运行中服务的版本；替换程序文件不会自动更新旧服务。

关闭窗口后后台继续运行，自动巡检仍由原有开关控制；需要停止策略时先关闭相应开关。桌面启动本身不启用开机启动，也不改变策略配置。

独立打包版新建数据位置：Windows `%LOCALAPPDATA%\KLineRadar`，macOS `~/Library/Application Support/KLineRadar`，Linux `${XDG_DATA_HOME:-~/.local/share}/KLineRadar`。程序文件与数据库分开，升级程序保留数据。安装包不包含开发电脑的缓存、持仓、账号或远程登录凭据。首次独立运行是空账户，需要同步行情；不会自动复制开发电脑的持仓。

窗口依据屏幕逻辑分辨率设置初始大小，可调整大小、最大化并缩放内容；沿用窄屏布局，低高度窗口允许滚动。实际硬件兼容性需按系统与缩放比例验收。
