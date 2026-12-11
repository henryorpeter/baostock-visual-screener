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

- **多维实时看盘、集合竞价与全市场龙头体系**：
  - **盘中分时 + 竞价曲线 + 1 秒极速盘口**：支持 09:15–09:25 集合竞价逐笔曲线与 09:30–15:00 连续分时联动，右侧内置五档盘口与逐笔成交明细（支持 1 秒极速刷新）。
  - **主线龙头 / 竞价选股 / 人气热榜 / 异动雷达**：内置多周期主线板块与真龙天梯、09:25 竞价抢筹扫描与复盘、同花顺/东财双榜人气热榜（含每行视口按需迷你分时图）以及盘中大资金异动雷达与 30 日胜率追踪。
- **原生 Web 交易所级终端（零前端构建 + 暗/亮双主题）**：
  - 彻底脱离重型框架刷新闪烁，基于 `Starlette + Uvicorn` 与离线打包的 `TradingView Lightweight Charts v5.0.7` 打造；打开页面默认展示清爽选股占位页，**秒开不卡顿**，点击「开始选股」或按 `/` 搜索个股后即时进入看盘终端。
  - 右上角一键切换 **暗黑模式（OKX / TradingView 风格）** 与 **浅色日间模式**，K 线画布、网格与坐标轴实时同步换肤，并自适应桌面宽屏与手机移动端。
- **完整 14 项专业 K 线技术指标 + 实时十字光标读数**：
  - **周期切换**：日线 / 周线 / 月线无缝重采样，保留长周期前置均线与指标预热。
  - **6 项主图叠加**：`MA (5/10/20/30)`、`EMA (12/26/60)`、`BOLL (20, 2)`、`BBI`、`SAR`（抛物线转向点）、`KC`（肯特纳通道）。
  - **8 项同步副图**：`VOL (MA5/10)`、`MACD (12, 26, 9)`、`KDJ (9, 3, 3)`、`RSI (6/12/24)`、`WR (10/6)`、`CCI (14)`、`OBV (MA30)`、`ATR (14)`；支持多副图自由组合、鼠标拖拽调整高度，以及十字光标悬停实时 OHLCV 与副图角标数值联动。
- **纯 NumPy 极速离线选股 + 流式实时进度条**：
  - 全市场 5,200+ 只 A 股日线落盘至本地 `stock_cache.sqlite3`，线程安全 LRU 缓存复用已加载数组与指标；热扫描避免重复加载，实际耗时取决于历史长度、策略与网络请求，以页面显示为准。收盘日线模式可离线使用。
  - 行情终端默认「最新行情分析」，交易台「按最新行情精选」先批量获取有效快照，将当日实际 OHLC、累计成交量额、换手和涨跌幅合入内存，再重算策略与画线；行情和信号使用同一快照。盘中明确标注「未收盘」，显示每股时间、整次快照时间范围和生成时间（北京时间），不外推全天量额，不将未收盘数据写回历史日线。
  - 最新模式独立确认前一交易日，核对快照时间、量额单位、OHLC、昨收和本地复权口径；缺失、过期或历史基准不足的股票跳过并显示原因。无有效快照时停止本次分析，不回退为昨日信号冒充最新。手动点击精选会重新获取快照；历史截止日期及显式「收盘日线」模式不请求今日行情，离线选股请使用收盘日线模式。页头「日线」日期仅指本地历史库截止日。
  - 选股接口采用 NDJSON 流式推送（`/api/screen/stream`），扫描期间界面居中展示实时进度弹窗与顶部进度线，同步跳动百分比、耗时、已扫描股数与命中信号数。
- **多策略共振信号榜 + 多格式导出 + 自选池**：
  - 支持 **「共振聚合 / 全部信号」** 一键切换，按多策略共振数、涨跌幅、换手率或成交额排序；内置 **20 日迷你走势折线图（Sparkline）**、排除 ST / 双创、最低涨幅与最低成交额过滤，支持键盘 `↑ / ↓` 快速翻股。
  - 支持一键导出 **选股明细（`.csv`）**、**通达信自定义板块（`.ebk`）**、**纯 6 位代码（`.txt`）** 或 **一键复制到剪贴板**。
  - 内置 SQLite 本地 `watchlist` 自选观察池，标题栏一键 `☆ / ★` 收藏与集中复盘。
- **历史胜率速验（复盘验证）**：
  - 在「区间与高级」中将截止日期调至历史某交易日并重新选股，自动统计各策略及 **★ 多策略共振（≥2 / ≥3）** 随后 **5 日 / 10 日胜率与平均涨幅**（*仅作历史统计研究，不代表未来收益*）。
- **模拟盘选股与成交依据**：
  - 持仓页按 1 秒周期独立刷新现价、今日涨幅、浮盈和账户资产，只更新变化的表格单元格。现金、持仓和交割单从同一个数据库快照读取，曲线末点与当前资产使用同一轮估值，刷新不下单、不写净值记录。隐藏或离开页面时暂停，返回立即更新；保留未保存配置及历史回放视图。逐股显示真实报价时间，超过 15 秒的盘中报价、断流保留价、日线和成本估值均明确标注，页面刷新频率不代表行情源的更新频率。
  - 价格快照取自腾讯，同花顺/东方财富提供人气热榜，分别标明实际来源。使用已有选股策略与画线设置生成候选，按规则积分、命中策略数、分析时点成交额降序及代码升序排列；同分排序固定并可查看积分明细，积分不代表胜率。自动买入使用设置的最低积分，手动申请从服务端候选中选择，客户端不能伪造候选、积分或止损参数。
  - 已移除新增的20日突破／60日趋势／ATR交易算法，包括相关性准入、65日对齐门槛、当日卖出后禁止重买、固定计划风险和盈亏比要求。手动、自动和历史回放统一按可用现金及配置的单股仓位计算买入数量，费用与滑点计入预算，以100股保守步进模拟，科创新单至少200股；工具单笔买入最多10万股，此为本工具保守上限，不代表交易所统一限制。旧持仓仍可全额卖出；保留配置的止损、移动止盈及持仓天数退出规则。
  - 选股不再隐式运行历史回放或压力检验，回放仅在用户主动运行时计算。账户风控锁、全市场趋势门槛和基本面排雷保持停用，旧配置和旧锁记录不能恢复这些限制。历史回放按收盘信号、次日开盘模拟成交，包含复权、股票池、生存者偏差及缺少历史盘口等限制；结果不代表实盘收益。
  - 已取消距实际涨停价2%以内禁止模拟买入的限制，手动、自动、选股及历史回放使用相同规则。仍校验实际涨跌停区间，滑点后的模拟买入价不超过涨停价，费用和仓位按该价格计算。历史涨跌停价格按板块和昨收估算，复权、特殊上市日规则均会影响回放精度；公开快照不含逐笔委托、排队位置与成交回报，模拟撮合不代表真实封板成交。当前没有券商连接，实盘通道保持关闭，所有成交仅为模拟。
  - 模拟成交仅限周一至周五连续竞价时段（09:30–11:30、13:00–14:57），要求当日腾讯快照包含有效交易数据和不超过 120 秒的时间戳。日线回退只用于估值，盘后、旧日/过期报价及无法确认当日交易的标的不成交。买入前重新取价、检查价格区间；成交理由保存操作来源、候选排名、积分明细、排序依据、信号日期和报价来源/时间。旧交割记录未保存这些信息，保留原样，无法补算当时的完整排名。
- **微信买卖参考卡片**：
  - PushPlus 使用 HTML 卡片，买入/卖出参考价以 32px 粗体突出显示；点击名称复制名称，点击六位代码复制代码，并提供同花顺对应股票的手机网页行情链接。买入、卖出、合并推送共用格式；推送标题不再含“模拟盘”。
  - 复制使用 HTTPS Clipboard API，并提供旧式复制和长按文本后备。第三方消息页面或微信若过滤事件/禁止剪贴板，一键复制可能不可用，以 iPhone 实际接收结果为准；Server酱和企微保持 Markdown，价格使用标题加粗，名称和代码可长按复制。行情链接仅指网页，不保证唤起同花顺 App，不向券商提交委托。参考价格和条件单计算沿用已有逻辑。
- **独立打板工作台（模拟交易内）**：
  - 主板首板／回封观察池、实际涨跌停价校验、买一卖一快照、已观察开板与回封事件、关注名单、申请审核留档、按股票和日期回放及原始记录导出。前一交易日缺少收盘及涨停价留档时，首板身份标为待核验；行业元数据不冒充题材信号。
  - 价格以分核验，拒收缺失、NaN、时间倒退、同时间戳内容冲突、累计量额倒退及价格关系异常。观察时效15秒、申请审核时效3秒；全池统计每60秒更新，关注及临板快照可在页面开启盘中自动观察，后台页和休市停止外部轮询。
  - 当前行情只有离散快照，不能确认个人排队、首次回封或真实成交；逐笔撮合及独立收益检验未就绪，所有打板申请由服务端拦截并留档，冻结资金与成交数量均为0，观察结果不会自动转成普通模拟买单。收益和胜率留空，不用零成交或日线回放假定策略有效。
- **浮动复盘工具箱**：
  - 左下角入口支持鼠标 / 触屏拖动并记住位置，`Alt + 方向键` 可移动，`Esc` 关闭。内含开盘啦题材库、异动计算器、大盘直播与龙虎榜复盘；点击股票可联动本地行情。
  - 题材库、大盘直播与龙虎榜按需读取复盘数据，显示交易日和获取时间。龙虎榜可选择历史日期，K 线截至榜单日；不同上榜原因分别展示。
  - 异动计算由本地引擎完成：按 2026-07-06 起沪深北规则，区分板块和对应基准指数，检查所有以计算日结束的 3/10/30 日内区间；使用精确分数计算累计偏离和下一交易日临界价，价格按分向外取整。只使用已收盘行情，逐日明细可核对，支持普通/严重异动公告重置和手动录入的同向事件统计。
  - 收盘价优先读取东方财富、网络失败时切换新浪原始日线与除权因子，并使用腾讯/同花顺收盘价核验。股票缺日、价格冲突、除权因子无效时拒绝相应结果。北证50历史的第二路覆盖不足时，明确标注仅完成交易日历与最新收盘核验；无法核验的历史日期拒绝计算。换手率精度不足以确定边界时不给出确定判定；事件清单完整性和交易所公告重置需人工核对，不将原始滚动测算冒充正式认定。
  - 桌面快捷方式和 `start.bat` 固定使用 `8506`。启动器核对运行进程与磁盘源码的指纹：当前版本已运行则直接打开，代码更新而旧进程尚未退出时提示重启，再从同一端口启动新版。版本检查无需载入行情与指标模块。接口不可用时展示错误，不把旧缓存标为最新；第三方公开接口的可用性与更新节奏由原站决定。
- **收盘后自动增量同步**：
  - 后台守护调度器支持交易日收盘后自动增量补齐当日行情（可在「数据缓存」页自定义开关与触发时间），日常复盘完全本地离线运行。

---

## 后台常驻与自动运行

交易总览中的「开启自动运行」同时启用自动巡检和当前用户的系统常驻任务；关闭网页或浏览器后仍会运行。点击「暂停自动运行」先停止后续自动交易，再取消自启动和自动恢复，网页仍可访问。开关操作失败会明确显示错误，不将未注册的后台任务显示为已常驻。

- **Windows 10/11**：使用当前用户的任务计划程序，通过虚拟环境的 `pythonw.exe` 隐藏运行，不需要管理员权限或保存登录密码。
- **macOS**：使用当前用户的 `LaunchAgent`，配置保存在 `~/Library/LaunchAgents/`。
- **Linux**：使用 `systemd --user` 服务与恢复定时器，配置保存在 `$XDG_CONFIG_HOME/systemd/user/` 或 `~/.config/systemd/user/`。需要系统提供可用的 systemd 用户会话；不支持的环境会提示错误。

三种平台均自动识别当前安装目录、用户和 Python 环境，支持空格及中文路径。需要先在目标电脑建立 Python 3.12/3.13 环境并安装依赖，再启动 `python launcher.py --prepare`，在同一个开关中启用常驻。移动项目后应先在原位置暂停，再在新位置重新开启；任务中的路径不会自动指向移动后的文件。

端口固定为 **8506**，交易与调度器启动前先独占监听端口，避免打开多个启动器时出现两套交易任务。系统在登录后自动启动，后台程序退出后约一分钟重试；电脑关机、休眠和断网期间不能正常运行，普通用户任务也不保证注销后运行。Windows/macOS/Linux 的运行方式为用户级常驻，不是无需登录的系统服务。已有持仓和配置保存在原本的本地数据库，不为常驻另建账户；后台异常日志在 `.runtime/resident.log`，最多保留三个约2MB日志文件。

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

### 离线行情缓存跨机迁移

本地行情与自选池保存在项目根目录的 `stock_cache.sqlite3` 中。复制前先正常停止源服务，等待 SQLite 关闭并完成 WAL 检查点；不要在服务写入时只拷贝主数据库文件。目标电脑先备份原库、停止服务，再放入数据库并启动。在线备份请使用 Python 标准库的 `sqlite3.Connection.backup()`。

## 数据口径与异常显示

- 换手率优先采用东财/腾讯的流通口径；同花顺公开日线只作明确标注的备用口径，不能保证等同于同花顺终端的默认口径。历史换手率不会用当前股本反推，来源不明的旧缓存显示为缺失；启用换手率筛选时会跳过缺失项并报告数量。
- 实时资金曲线只绘制实际取得的东财分钟点。日线、成交分布和分钟曲线分别处理；接口失败会显示原因，不以日线或最终净额伪造分时线。已成功取得的曲线保存在本地，收盘及重启后可重用并标明交易日；盘中不会把前一日当成实时。
- 日期与交易时段按 `Asia/Shanghai` 对应的中国时间解释。历史技术诊断没有当时财务快照时，只评估技术和量价，不使用当前财报/估值生成历史基本面分。
- 分时日期、盘口时间、昨收和累计成交量均独立核验，不把缺失日期补成今天。K线合入实时价格前核对昨收与历史复权口径；除权后增量历史需完整回补，避免混用两套价格。
- 外部周/月线按取得的周期快照展示，不直接叠加单日成交量；页面提示快照口径，最新逐日行情请查看日线或分时。本地日线生成的周/月线先替换当日日线，再重新聚合，避免累计量重复计算。
- 09:30分钟成交包含开盘后的成交，不能作为09:25竞价额。程序运行时，后台每30秒检查09:25–09:29采集窗口，独立保存通过校验的原始竞价快照，不依赖用户手动扫描、筛选参数或前50名。盘后优先复用这些记录；缺失时，仅对高开预筛候选并发补取带日期的原始竞价成交额，核验股票、日期、昨收、开盘价及09:30前的成交时段。金额直接使用来源字段，保留来源精度，不用价格乘整数手数估算；接口缺失或核验失败会明确显示覆盖不足。旧记录保留，来源未核验的记录不计入胜率统计。盘后评分使用扫描时的人气与板块信息，不代表09:25当时评分。
- 交割、持仓及现金在同一事务中核验后写入，拒绝重复交割及旧余额覆盖。累计收益、费用和回撤按完整历史计算，页面列表仍只传最近记录；持仓天数按已有交易日计算，不把节假日当交易日。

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
- **Q：想运行自动化回归测试怎么执行？**  
  A：先运行 `python -m pip install -r requirements-dev.txt`，再执行 `python -m pytest -q`；Node 回归为 `node tests/test_stock_flow.cjs`、`node tests/test_frontend.cjs`、`node tests/test_paper_polling.cjs`、`node tests/test_navigation.cjs`、`node tests/test_review_toolbox.cjs`、`node tests/test_intraday_quotes.cjs`、`node tests/test_board_polling.cjs`、`node tests/test_auction_loading.cjs`、`node tests/test_resident_ui.cjs`。测试使用隔离临时库；Node 检查不需要安装前端包。GitHub Actions 会对 Windows/macOS/Linux 的 Python 3.12/3.13 运行同组回归。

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
