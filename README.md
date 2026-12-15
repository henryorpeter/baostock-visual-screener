# KLineRadar · A股技术形态选股与看盘终端

<p align="center">
  <a href="https://github.com/henryorpeter/baostock-visual-screener/stargazers">
    <img src="https://img.shields.io/github/stars/henryorpeter/baostock-visual-screener?style=for-the-badge&logo=star&logoColor=white&color=ffb703" alt="GitHub stars" />
  </a>
  <a href="https://github.com/henryorpeter/baostock-visual-screener/network/members">
    <img src="https://img.shields.io/github/forks/henryorpeter/baostock-visual-screener?style=for-the-badge&logo=git&logoColor=white&color=0284c7" alt="GitHub forks" />
  </a>
  <a href="https://www.python.org/">
    <img src="https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776ab?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.12 / 3.13" />
  </a>
  <a href="https://www.starlette.io/">
    <img src="https://img.shields.io/badge/Starlette%20%2B%20TradingView%20v5-Native%20Web-f6465d?style=for-the-badge" alt="Starlette + TradingView v5" />
  </a>
  <a href="./LICENSE">
    <img src="https://img.shields.io/badge/License-NonCommercial%20%7C%20%E4%B8%8D%E5%8F%AF%E5%95%86%E7%94%A8-e05263?style=for-the-badge" alt="Non-Commercial License" />
  </a>
</p>

> 🌟 **如果这个项目对你的日常复盘、技术形态选股或 Python 可视化有所启发，请动动手指在右上角点一个 Star ⭐️ 吧！**  
> 你的每一个 Star 都是作者持续优化代码、新增经典战法与维护数据接口的最大动力！欢迎点击上方按钮或仓库右上角加星关注更新 ↗️

---

基于 **Python（Starlette + Uvicorn）+ 离线 TradingView Lightweight Charts v5** 构建的本地 A 股技术形态选股与看盘终端。支持全市场历史日线本地 SQLite 缓存、20 套经典形态与指标策略极速扫描、多策略共振榜单、**暗色 / 亮色双主题一键切换**以及完整 **14 项 K 线技术指标**实时交互看盘。

> **免责声明**：本工具仅供技术形态研究与复盘学习参考，所有筛选信号与历史胜率统计均不构成任何投资建议。  
> **版权声明**：本项目**仅供个人学习研究，严禁任何形式的商业用途**；**转载、引用、二次开发或调用本项目代码时，必须 @原作者 [@henryorpeter](https://github.com/henryorpeter) 并注明原仓库出处**。

<p align="center">
  <img src="./assets/demo.gif" alt="KLineRadar 原生 Web 看盘终端与全市场极速选股演示" width="100%" /><br />
  <sub><b>演示：秒开占位引导 → 流式实时选股进度条 → 暗黑交易所风格多副图 K 线（MA / BOLL / VOL / MACD / KDJ + 实时十字光标）→ 周线切换 → 亮色日间主题 → 20 套策略矩阵与本地缓存管理</b></sub>
</p>

---

## 核心特性

- **行情终端**：支持日/周/月 K 线、分时与 09:15–09:25 集合竞价曲线、1 秒五档盘口与逐笔、14 项技术指标及三维诊断，支持暗黑 / 亮色一键切换。
- **盘面监控**：实时监听两市主力净流、行业/概念/个股资金云图与全屏「大盘星图」，支持 12 秒自动刷新。
- **主线龙头**：基于东财涨停池、同花顺涨停原因与腾讯实时报价交叉核验，识别空间龙、换手龙、中军龙、趋势大票中军、连板天梯与市场情绪周期。
- **竞价选股 & 人气热榜**：支持 09:25 真实集合竞价爆量抢筹扫描，以及同花顺 + 东方财富双榜共振人气热榜。
- **20 套策略矩阵**：纯 NumPy 离线极速扫描，支持多策略共振排行、历史胜率速验及 `.csv` / `.ebk` / `.txt` 一键导出。
- **模拟交易 & 爱坤战法**：支持普通策略全天巡检 + 爱坤战法尾盘买入/次日冲高回落卖出，支持单账户配额预留隔离与微信实时推送（PushPlus / Server酱 / 企微）。
- **复盘工具箱**：顶部栏一键打开题材库、异动计算器、大盘直播与龙虎榜复盘。
- **本地离线缓存与后台常驻**：全市场日线保存在本地 `stock_cache.sqlite3`，支持收盘后自动增量同步与跨平台后台常驻运行（固定端口 `8506`）。

---

## 项目目录结构

```text
baostock-visual-screener/
├── web_server.py            # 原生 Web 终端后端（Starlette + Uvicorn REST & 流式进度 API）
├── static/
│   ├── index.html           # 终端主页面（行情终端 / 主线龙头 / 竞价选股 / 人气热榜 / 策略矩阵 / 数据缓存）
│   ├── app.css              # 暗色 / 亮色双主题样式与移动端响应式布局
│   ├── app.js               # TradingView v5 多副图联动、十字光标与流式选股交互
│   └── lightweight-charts.standalone.production.js  # 离线 TradingView v5 图表库
├── engine.py                # 纯 NumPy 指标计算、20 套策略引擎、历史胜率速验与 .ebk 导出
├── sync.py                  # 收盘自动调度器与增量行情同步模块
├── db.py                    # SQLite 本地缓存、股票池、配置与自选观察池管理
├── charts.py                # 全套 14 项 K 线周期重采样与技术指标计算
├── tests/
│   └── test_core.py         # pytest 核心模块与 Web API 回归测试套件
├── assets/                  # README 演示动图与赞赏码素材
├── start.bat                # Windows 一键启动（复用已运行实例，不终止其他程序）
├── launcher.py              # 依赖版本检查、端口应用身份验证与安全启动
├── resident.py              # Windows/macOS/Linux 用户级常驻任务与异常恢复
├── requirements.txt         # Python 依赖清单
├── LICENSE                  # 非商业署名许可协议（严禁商用）
└── stock_cache.sqlite3      # 本地行情与自选池缓存库（首次同步后生成，已加入 .gitignore）
```

---

## 手动部署操作说明

### 环境要求

- **Python**：`3.12` 或 `3.13`；依赖已锁定版本，升级时重新安装 `requirements.txt`。本次本地验收使用 Python 3.13。
- **网络**：首次同步行情需联网拉取公开市场历史日线；缓存建立后日常选股与看盘完全离线可用。

---

### 方式一：Windows 本地部署（推荐）

1. **克隆项目并进入目录**

   ```powershell
   git clone https://github.com/henryorpeter/baostock-visual-screener.git
   cd baostock-visual-screener
   ```

2. **创建并激活 Python 虚拟环境**

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   > 若提示 PowerShell 执行策略禁止运行脚本，可先执行一次：
   > ```powershell
   > Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
   > ```

3. **安装依赖包**

   ```powershell
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```

   > 如国内下载较慢，可临时指定清华源：
   > ```powershell
   > python -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
   > ```

4. **启动终端**

   直接双击根目录的 `start.bat`（自动检查依赖、固定监听 `8506` 端口并打开浏览器）。已运行的本项目会直接打开；端口被其他程序占用时明确报错，绝不强制终止占用进程。也可在 PowerShell 运行：

   ```powershell
   python web_server.py --port 8506 --open
   ```

   打开浏览器访问 `http://localhost:8506`。默认只接受本机连接；如需受信任局域网内的手机访问，用 `python web_server.py --host 0.0.0.0 --port 8506` 启动，再访问 `http://<电脑局域网IP>:8506`。

---

### 方式二：macOS / Linux 本地部署

```bash
git clone https://github.com/henryorpeter/baostock-visual-screener.git
cd baostock-visual-screener
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python web_server.py --port 8506
```

在浏览器访问 `http://localhost:8506` 即可。

---

### 方式三：Linux 服务器长期后台部署

默认绑定回环地址。跨网络使用时，由反向代理提供 HTTPS 和身份认证，并通过 `--allowed-hosts market.example.com` 显式指定域名；仅设置允许域名不等于用户认证。

1. **准备环境与依赖**

   ```bash
   git clone https://github.com/henryorpeter/baostock-visual-screener.git /opt/baostock-visual-screener
   cd /opt/baostock-visual-screener
   python3 -m venv .venv
   ./.venv/bin/pip install --upgrade pip
   ./.venv/bin/pip install -r requirements.txt
   ```

2. **快速后台启动（`nohup`）**

   ```bash
   nohup ./.venv/bin/python web_server.py --host 127.0.0.1 --port 8506 > screener.log 2>&1 &
   tail -f screener.log
   ```

3. **生产推荐：`systemd` 守护进程托管**

   新建服务文件 `/etc/systemd/system/klineradar.service`：

   ```ini
   [Unit]
   Description=KLineRadar A-Share Stock Screener Web Terminal
   After=network.target

   [Service]
   Type=simple
   User=klineradar
   WorkingDirectory=/opt/baostock-visual-screener
   ExecStart=/opt/baostock-visual-screener/.venv/bin/python web_server.py --host 127.0.0.1 --port 8506 --allowed-hosts market.example.com
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=multi-user.target
   ```

   先创建专用 `klineradar` 系统用户并给予项目目录及数据库写入权限，替换示例域名，再启用服务：

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now klineradar
   sudo systemctl status klineradar
   ```

4. **Nginx 反向代理提示**

   配好 TLS 后，在 Nginx 中启用身份认证并关闭代理缓冲，确保 `/api/screen/stream` 实时进度推送。示例片段放在已配置证书的 HTTPS `server` 中，密码文件需由管理员先创建：

   ```nginx
   location / {
       auth_basic "KLineRadar";
       auth_basic_user_file /etc/nginx/klineradar.htpasswd;
       proxy_pass http://127.0.0.1:8506;
       proxy_http_version 1.1;
       proxy_set_header Host $http_host;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_buffering off;
       proxy_read_timeout 300;
   }
   ```

---

桌面版：Windows 源码环境双击 `start-desktop.bat`，直接打开独立交易窗口。可打包为无需安装 Python 的桌面程序，详见 [桌面启动与各系统打包说明](docs/desktop.md)。

[下载 Windows x64 桌面版](https://github.com/henryorpeter/baostock-visual-screener/releases/latest/download/KLineRadar-Windows-x64.zip)：解压完整文件夹后运行 `KLineRadar.exe`，无需安装 Python。适用于 Windows 10/11，需有 Microsoft Edge WebView2 Runtime；其他系统的构建方法见桌面说明。

---

### 离线行情缓存跨机迁移

本地行情与自选池保存在项目根目录的 `stock_cache.sqlite3` 中。复制前先正常停止源服务，等待 SQLite 关闭并完成 WAL 检查点；不要在服务写入时只拷贝主数据库文件。目标电脑先备份原库、停止服务，再放入数据库并启动。在线备份请使用 Python 标准库的 `sqlite3.Connection.backup()`。

---

## 日常使用指南

1. **同步本地行情缓存**
   - 点击顶部栏 **「同步行情」**（或进入 **「数据缓存」** 页点击 **「立即增量同步」**）。首次全量拉取约需数分钟；之后每个交易日收盘后可自动或一键秒级增量补齐。
2. **组合策略并执行选股**
   - 在顶部快捷条选择四大流派（`趋势突破` / `涨停战法` / `均线共振` / `形态反转`），或点 **「策略 ▾」** 自由勾选多套策略；按需调整 `排除ST`、`排除双创`、`涨幅≥`、`额≥` 与日期区间。
   - 点击红色 **「开始选股」**，弹出实时进度窗并迅速生成右侧共振信号榜。
3. **多指标看盘与导出**
   - 点击右侧榜单任意股票（或按 `/` 搜索任意代码/简称、按 `↑ / ↓` 键连续翻股）即可在主视口联动展示多周期 K 线；自由开关 6 主图与 8 副图指标。
   - 点击右侧 **「导出 ▾」** 支持导出 `.csv`、通达信 `.ebk`、纯 6 位代码 `.txt` 或一键复制。

---

## 内置 20 套选股策略一览

| 策略流派 | 包含策略 | 核心思路 |
| :--- | :--- | :--- |
| **趋势突破** | 海龟突破策略、阻力位突破策略、高旗形整理策略、趋势加速拐点、趋势起点策略、RPS强势突破 | 捕捉前高放量突破、高位收敛缩量蓄势、均线加速及 120 日相对强度前 10% 领涨股 |
| **涨停战法** | 涨停回马枪策略、涨停横盘策略、涨停洗盘策略、强势洗盘弱转强、上升趋势跌停反包 | 围绕近期涨停基因、缩量回踩支撑、窄幅横盘突破及强势洗盘反包机会（按板块区分 10%/20%/30% 阈值） |
| **均线共振** | 多金叉共振、2560战法、金三角策略、金叉不绿策略 | MA / 均量 / MACD / KDJ 多维度金叉共振与价托放量阳线确认 |
| **形态反转** | 底部趋势拐点、启明星策略、多方炮策略、仙人指路策略、W底策略 | 识别深跌超卖拐点、启明星、两阳夹一阴、长上影试盘与双底颈线突破 |

---

## 常见问题（FAQ）

- **Q：如何切换暗黑模式和亮色模式？**  
  A：点击右上角太阳 / 月亮图标即可一键切换，浏览器会自动记住偏好，K 线画布与网格同步换肤。
- **Q：双击 `start.bat` 启动后端口会变吗？**  
  A：不会。`start.bat` 固定 `8506`，当前版本已运行则直接打开；被其他程序或旧版本占用时，提示先关闭占用程序再启动，不会自动切换端口。
- **Q：同步行情时偶发少量标的超时或缺失怎么办？**  
  A：再次点击「同步行情」即可，程序会自动跳过已完成项、仅增量补齐缺失的标的。

---

## ⭐️ 欢迎 Star 与交流共建

开源不易，如果这个小工具对您有所帮助或带来了启发：
- 请在右上角点击一下 **Star ⭐️** 支持我们，让更多技术分析与复盘爱好者看到这个项目！
- 如果您有新的技术战法、指标思路、改进建议或交流合作，非常欢迎发送邮件至 **[1561784670@qq.com](mailto:1561784670@qq.com)**，或在 GitHub 提交 [Issues](https://github.com/henryorpeter/baostock-visual-screener/issues) 共同交流共建！

---

## 打赏支持

如果这个项目帮到了你，可以请作者喝杯咖啡 ☕

<table>
  <tr>
    <td align="center">
      <img src="./assets/wechat_pay.jpg" alt="微信赞赏码" width="220" /><br />
      <sub><b>微信赞赏</b></sub>
    </td>
    <td align="center">
      <img src="./assets/alipay.jpg" alt="支付宝收款码" width="220" /><br />
      <sub><b>支付宝打赏</b></sub>
    </td>
  </tr>
</table>

---

## 免责声明

1. **非投资建议**：本项目及内置的所有选股策略、技术指标与可视化图表仅用于编程学习、行情数据分析与技术形态研究，**不构成任何证券买卖建议、投资指导或收益承诺**。
2. **历史与信号局限性**：所有筛选信号均基于历史日线 OHLCV 数据的规则化计算，历史形态与回测表现不代表未来走势；市场存在突发风险、流动性风险及跳空缺口等不可控因素。
3. **数据免责说明**：行情数据来源于公开市场行情接口，作者不对数据的实时性、完整性、准确性或接口长期可用性作任何担保。
4. **风险自担**：股市有风险，投资需谨慎。使用本工具所做出的一切分析判断与交易决策均由使用者自行负责，项目作者不承担因使用或无法使用本工具所导致的任何直接或间接经济损失。

---

## 📄 版权与使用许可（严禁商用）

本项目采用 [非商业署名许可协议（Non-Commercial Attribution License）](./LICENSE)，使用本项目即视为您同意遵守以下条款：

1. **严禁商用**：本项目仅供个人学习、交流与技术研究使用，**禁止任何个人、团队或机构将其用于任何直接或间接的商业用途**（包括但不限于：二次打包售卖、收费部署、付费社群/知识星球/会员服务、商业培训课程、闭源商业产品集成等）。如需商业授权，请联系作者邮箱 **[1561784670@qq.com](mailto:1561784670@qq.com)**。
2. **转载与调用须 @原作者**：在任何平台（知乎、CSDN、掘金、公众号、B站、GitHub 等）**转载、分享、演示、二次开发或调用本项目代码/策略逻辑**时，**必须 @原作者 [@henryorpeter](https://github.com/henryorpeter) 并显著保留原项目仓库链接**（`https://github.com/henryorpeter/baostock-visual-screener`）。
3. **保留声明**：任何衍生作品须保留本版权与免责声明，不得移除或篡改原作者署名。
