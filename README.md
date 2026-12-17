# A股每日复盘看板

基于**同花顺官方金融数据 API**（`Hithink-Tech-Org/Financial-API`）的本地每日复盘看板。

## 功能

- **自动获取同花顺数据**：大盘指数、涨停/跌停/炸板池、连板天梯、涨停市场统计、龙虎榜（机构/游资）、热股榜、板块涨跌幅
- **热门涨停明细**：50 只涨停股完整明细（连板/板块/封单/成交额/换手率/主力净流入），可排序、可筛选
- **分时走势动画**：点开任意涨停股，复刻当日分时走势（价格线 + 底部量能柱），自动播放
- **同板块对比**：点开后右侧显示同概念板块的热门股票对比
- **短线情绪分析**：情绪定级（冰点→高潮 6 档）+ 评分 + 归因
- **题材与资金动向**：涨停题材聚合、板块领涨领跌、龙虎榜净买、游资动向
- **复盘建议**：基于情绪/题材/梯队的规则化建议文案

## 目录结构

```
fetch_data.py      数据采集层（直连同花顺 REST API）
fetch_extra.py     补充采集（AKShare：换手率 + 主力资金净流入）
fetch_intraday.py  分时数据采集（AKShare：新浪分时，分钟降采样）
analyze.py         分析引擎（情绪定级/题材聚合/板块排名/建议）
dashboard.html     看板（单文件，读取 data/analysis.json）
run_dashboard.bat  一键更新并启动（Windows）
data/              数据快照（raw_snapshot.json + analysis.json）
.env               API Key（已 gitignore）
```

## 快速开始

1. 配置 API Key：在 `fuyao.aicubes.cn/admin` 获取，写入 `.env`（已配好）
2. 一键运行（Windows 双击）：
   ```
   run_dashboard.bat
   ```
   或手动五步：
   ```
   python fetch_data.py
   python fetch_extra.py
   python fetch_intraday.py
   python analyze.py
   python -m http.server 8765 --bind 127.0.0.1
   ```
3. 打开 `http://127.0.0.1:8765/dashboard.html`

## 建议运行时机

**每个交易日收盘后（15:35 之后）**运行一次，此时涨停统计接口的封板率、晋级率等字段才会返回完整值。

## 数据源说明

- 数据源：同花顺官方 `https://fuyao.aicubes.cn`（MIT 协议开源项目）
- 涨跌停池 / 炸板池 / 连板天梯 / 龙虎榜 / 热榜：`/api/a-share/special-data/*`
- 指数 / 板块行情：`/api/a-share-index/*`
- 换手率：AKShare 新浪源 `stock_zh_a_hist_sina`
- 主力资金净流入：AKShare 同花顺源 `stock_fund_flow_individual_ths`（全市场即时榜）
- 分时走势：AKShare 新浪源 `stock_intraday_sina`（分钟降采样）
- 配色遵循 A 股惯例：红涨 🔴 绿跌 🟢

## 手机使用（PWA）

看板已支持 PWA，可在手机上「添加到主屏幕」，体验接近原生 App（Android / iOS 通用）：

1. 手机浏览器打开看板网址
2. Android（Chrome）：菜单 →「添加到主屏幕」；iOS（Safari）：分享 →「添加到主屏幕」
3. 得到全屏、带 App 图标的入口

PWA 相关文件：`manifest.webmanifest`（App 配置）、`sw.js`（离线缓存）、`icon-192.png` / `icon-512.png`（图标）。

## 云端托管与自动更新（让手机随时随地看最新数据）

本地看板依赖电脑运行 Python，手机无法直接访问。方案：**GitHub Actions 每天 15:35 自动采集 + GitHub Pages 托管**。

已配置 `.github/workflows/daily-review.yml`，只需两步：

1. **推送到 GitHub**：初始化仓库并 push 到 GitHub
2. **配置 Secret 和 Pages**：
   - 仓库 Settings → Secrets → 新增 `HITHINK_API_KEY`（同花顺 API Key）
   - 仓库 Settings → Pages → Source 选 `gh-pages` 分支
3. 之后每个交易日 15:35（UTC 07:35）自动采集分析并部署，手机访问 `https://<用户名>.github.io/<仓库名>/dashboard.html` 即可

> 注意：GitHub Actions 免费额度对公开仓库无限、私有仓库每月 2000 分钟，日常复盘足够。

## 免责声明

本看板仅供研究学习，分析结论不构成投资建议。
