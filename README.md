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

> 🌟 **如果这个项目对你的日常复盘或技术形态选股有帮助，欢迎在右上角点一个 Star ⭐️ 支持！**

基于 **Python（Starlette + Uvicorn）+ 离线 TradingView Lightweight Charts v5** 构建的本地沪深 A 股选股与看盘终端。

> **免责声明**：本工具仅供技术形态研究与复盘学习参考，所有筛选信号与模拟回测结果均不构成任何投资建议。  
> **版权声明**：本项目**仅供个人学习研究，严禁任何形式的商业用途**；**转载、引用或二次开发请 @原作者 [@henryorpeter](https://github.com/henryorpeter) 并注明出处**。

<p align="center">
  <img src="./assets/demo.gif" alt="KLineRadar 原生 Web 看盘终端与全市场极速选股演示" width="100%" />
</p>

---

## 核心特性（一句话速览）

- **行情终端**：支持日/周/月 K 线、分时与 09:15–09:25 集合竞价曲线、1 秒五档盘口与逐笔、14 项技术指标及三维诊断，支持暗黑 / 亮色一键切换。
- **盘面监控**：实时监听两市主力净流、行业/概念/个股资金云图与全屏「大盘星图」，支持 12 秒自动刷新。
- **主线龙头**：基于东财涨停池、同花顺涨停原因与腾讯实时报价交叉核验，识别空间龙、换手龙、中军龙、趋势大票中军、连板天梯与市场情绪周期。
- **竞价选股 & 人气热榜**：支持 09:25 真实集合竞价爆量抢筹扫描，以及同花顺 + 东方财富双榜共振人气热榜。
- **20 套策略矩阵**：纯 NumPy 离线极速扫描，支持多策略共振排行、历史胜率速验及 `.csv` / `.ebk` / `.txt` 一键导出。
- **模拟交易 & 爱坤战法**：支持普通策略全天巡检 + 爱坤战法尾盘买入/次日冲高回落卖出，支持单账户配额预留隔离与微信实时推送（PushPlus / Server酱 / 企微）。
- **复盘工具箱**：顶部栏一键打开题材库、异动计算器、大盘直播与龙虎榜复盘。
- **本地离线缓存与后台常驻**：全市场日线保存在本地 `stock_cache.sqlite3`，支持收盘后自动增量同步与跨平台后台常驻运行（固定端口 `8506`）。

---

## 快速启动

1. **安装依赖**

   ```bash
   pip install -r requirements.txt
   ```

2. **启动程序**（Windows 可直接双击 `start.bat`）

   ```bash
   python web_server.py --port 8506
   ```

   打开浏览器访问 `http://127.0.0.1:8506`（首次使用可先在「数据缓存」页完成一次全市场同步）。

---

## 项目结构

```text
.
├── web_server.py      # Starlette 服务端与 API 路由
├── sync.py            # 行情同步、龙头/热榜/盘面资金数据聚合
├── engine.py          # 20 套量化选股策略与评分引擎
├── patterns.py        # K 线画线与结构支撑/阻力识别
├── paper_trader.py    # 模拟交易、配额预留、回测与微信推送
├── charts.py          # K 线重采样与技术指标计算
├── review.py          # 复盘工具箱（题材库/大盘直播/龙虎榜）
├── abnormal.py        # 沪深北异动偏离计算器
├── db.py              # SQLite 本地缓存与账本持久化
├── launcher.py        # 单实例端口检测与跨平台启动器
├── resident.py        # 后台常驻任务管理（Win/macOS/Linux）
└── static/            # 原生 HTML / CSS / JS 前端
```
