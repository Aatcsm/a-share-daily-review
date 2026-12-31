"""短线异动因子快照采集 - 热门池逐日快照
每日收盘后采集候选池（涨停池+跌停池+炸板池+热门股100只，去重）的异动因子，
落盘 data/factor_snapshot/YYYY-MM-DD.json，供打分模型做历史分位统计与次日信号打分。

因子清单（每个候选股）：
- 基础量价：pct 涨跌幅 / turnover 成交额 / turnover_ratio 换手率 / amplitude 振幅 / volume_ratio 量比
- 资金流：main_net_inflow 主力净流入 / main_net_inflow_ratio 净流入占成交额比
- 热度：heat 热度值 / rank 热度排名 / rank_change 排名变化
- 涨停结构（涨停股）：limit_up_time 封板时间 / seal_money 封单 / continue_day_cnt 连板 / open_times 开板

用法: python fetch_factors.py [--date YYYY-MM-DD]
"""
import os
import sys
import json
import time
import argparse
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

BASE_URL = "https://fuyao.aicubes.cn"

API_KEY = os.environ.get("HITHINK_FINANCE_API_KEY", "")
if not API_KEY:
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("HITHINK_FINANCE_API_KEY="):
                    API_KEY = line.split("=", 1)[1].strip()

SH_TZ = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SNAP_DIR = os.path.join(DATA_DIR, "factor_snapshot")

try:
    import akshare as ak
    HAS_AK = True
except ImportError:
    HAS_AK = False


def _get(path, params=None):
    if not API_KEY:
        raise RuntimeError("缺少 HITHINK_FINANCE_API_KEY")
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-api-key": API_KEY})
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if body.get("code") != 0:
        raise RuntimeError(f"接口 {path} code={body.get('code')}")
    return body.get("data")


def parse_cn_money(s):
    if s is None:
        return None
    s = str(s).strip()
    if not s or s in ("--", "-", "None", "nan"):
        return None
    neg = s.startswith("-")
    s = s.lstrip("+-")
    try:
        if s.endswith("亿"):
            v = float(s[:-1]) * 1e8
        elif s.endswith("万"):
            v = float(s[:-1]) * 1e4
        else:
            v = float(s)
        return -v if neg else v
    except ValueError:
        return None


def parse_cn_pct(s):
    if s is None:
        return None
    s = str(s).strip()
    if not s or s == "--":
        return None
    s = s.replace("%", "")
    try:
        return float(s) / 100.0
    except ValueError:
        return None


def collect_candidates():
    """收集候选池：涨停+跌停+炸板+热门100，返回 {thscode: 基础信息}。"""
    candidates = {}

    # 涨停池
    try:
        lu = _get("/api/a-share/special-data/limit-up-pool",
                  {"page": 1, "size": 200, "sort_field": "continue_day_cnt", "sort_dir": "desc"})
        for it in (lu.get("item") or []):
            candidates[it["thscode"]] = {
                "name": it.get("name"), "ticker": it.get("ticker"),
                "limit_up_time": it.get("limit_up_time"),
                "seal_money": it.get("seal_money"),
                "max_seal_money": it.get("max_seal_money"),
                "open_times": it.get("open_times"),
                "continue_day_cnt": it.get("continue_day_cnt"),
                "continue_day_text": it.get("continue_day_text"),
                "limit_reason": it.get("limit_up_reason"),
                "is_limit_up": True,
            }
    except Exception as e:
        print(f"  涨停池失败: {e}")

    # 跌停池
    try:
        ld = _get("/api/a-share/special-data/limit-down-pool", {"page": 1, "size": 200})
        for it in (ld.get("item") or []):
            c = candidates.setdefault(it["thscode"], {"name": it.get("name"), "ticker": it.get("ticker")})
            c["is_limit_down"] = True
    except Exception as e:
        print(f"  跌停池失败: {e}")

    # 炸板池
    try:
        lb = _get("/api/a-share/special-data/limit-break-pool", {"page": 1, "size": 200})
        for it in (lb.get("item") or []):
            c = candidates.setdefault(it["thscode"], {"name": it.get("name"), "ticker": it.get("ticker")})
            c["is_limit_break"] = True
    except Exception as e:
        print(f"  炸板池失败: {e}")

    # 热门股100
    try:
        hs = _get("/api/a-share/special-data/hot-stock-list", {"limit": 100})
        for it in (hs.get("item") or []):
            c = candidates.setdefault(it["thscode"], {"name": it.get("name"), "ticker": it.get("ticker")})
            c["heat"] = it.get("heat")
            c["rank"] = it.get("rank")
            c["rank_change"] = it.get("rank_change")
            c["rank_trend"] = it.get("rank_trend")
    except Exception as e:
        print(f"  热门股失败: {e}")

    return candidates


def enrich_snapshot(candidates):
    """批量补全量价快照（成交额/成交量/振幅/涨跌幅）。"""
    codes = list(candidates.keys())
    for i in range(0, len(codes), 50):
        batch = codes[i:i + 50]
        try:
            data = _get("/api/a-share/prices/snapshot", {"thscodes": ",".join(batch)})
            for it in data.get("item", []):
                code = it["thscode"]
                if code not in candidates:
                    continue
                c = candidates[code]
                c["last_price"] = it.get("last_price")
                c["pct"] = it.get("price_change_ratio_pct")
                c["turnover"] = it.get("turnover")
                c["volume"] = it.get("volume")
                c["high_price"] = it.get("high_price")
                c["low_price"] = it.get("low_price")
                c["prev_price"] = it.get("prev_price")
                # 振幅 = (高-低)/昨收
                if it.get("high_price") and it.get("low_price") and it.get("prev_price"):
                    c["amplitude"] = round((it["high_price"] - it["low_price"]) / it["prev_price"], 4)
        except Exception as e:
            print(f"  快照批次失败: {e}")
        time.sleep(0.05)


def enrich_fund_flow(candidates):
    """同花顺资金流即时榜，补全主力净流入 + 换手率。"""
    if not HAS_AK:
        return
    try:
        df = ak.stock_fund_flow_individual_ths(symbol="即时")
        for _, r in df.iterrows():
            ticker = str(r.get("股票代码", "")).zfill(6)
            if not ticker or ticker == "000000":
                continue
            # 找到对应 thscode（ticker 后缀未知，遍历候选匹配）
            for code, c in candidates.items():
                if c.get("ticker") == ticker:
                    c["main_net_inflow"] = parse_cn_money(r.get("净额"))
                    c["inflow"] = parse_cn_money(r.get("流入资金"))
                    c["outflow"] = parse_cn_money(r.get("流出资金"))
                    c["turnover_ratio"] = parse_cn_pct(r.get("换手率"))
                    if c.get("turnover"):
                        c["main_net_inflow_ratio"] = round((c.get("main_net_inflow") or 0) / c["turnover"], 4)
                    break
    except Exception as e:
        print(f"  资金流失败: {e}")


def enrich_volume_ratio(candidates, target_date):
    """量比 = 当日成交量 / 过去5日均量（用历史K线算）。"""
    now_ms = int(time.time() * 1000)
    start_ms = int((time.time() - 40 * 86400) * 1000)
    codes = list(candidates.keys())
    for code in codes:
        try:
            data = _get("/api/a-share/prices/historical",
                        {"thscode": code, "interval": "1d",
                         "start": start_ms, "end": now_ms, "adjust": "forward"})
            items = data.get("item", [])
            if not items:
                continue
            # 取最近6个交易日，前5日成交量均值 vs 当日成交量
            vols = [it.get("volume") for it in items if it.get("volume") is not None]
            if len(vols) >= 6:
                today_vol = vols[-1]
                avg5 = sum(vols[-6:-1]) / 5.0
                if avg5 > 0:
                    candidates[code]["volume_ratio"] = round(today_vol / avg5, 3)
        except Exception:
            pass
        time.sleep(0.05)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=None, help="交易日 YYYY-MM-DD，默认最近交易日")
    args = parser.parse_args()

    os.makedirs(SNAP_DIR, exist_ok=True)

    print("收集候选池...")
    candidates = collect_candidates()
    print(f"  候选池 {len(candidates)} 只")

    # 确定准确交易日：
    # 优先用「涨停统计」接口的 trade_date（收盘后=当天，凌晨=下一交易日，最贴近实际数据）
    # 龙虎榜接口有 T+1 延迟，白天会停在昨天，不能作为交易日依据
    trade_date = None
    if args.date:
        trade_date = args.date
    else:
        try:
            st = _get("/api/a-share/special-data/limit-up-statistics", {})
            trade_date = st.get("trade_date")
        except Exception:
            pass
    if not trade_date:
        try:
            dt = _get("/api/a-share/special-data/dragon-tiger-list", {"board_type": "all"})
            trade_date = dt.get("trade_date")
        except Exception:
            pass
    if not trade_date:
        trade_date = datetime.now(SH_TZ).strftime("%Y-%m-%d")
    print(f"交易日: {trade_date}")

    print("补全量价快照...")
    enrich_snapshot(candidates)

    print("补全资金流 + 换手率...")
    enrich_fund_flow(candidates)

    print("计算量比...")
    enrich_volume_ratio(candidates, trade_date)

    # 转列表
    rows = []
    for code, c in candidates.items():
        rows.append({
            "thscode": code,
            "ticker": c.get("ticker"),
            "name": c.get("name"),
            "pct": c.get("pct"),
            "turnover": c.get("turnover"),
            "turnover_ratio": c.get("turnover_ratio"),
            "amplitude": c.get("amplitude"),
            "volume_ratio": c.get("volume_ratio"),
            "main_net_inflow": c.get("main_net_inflow"),
            "main_net_inflow_ratio": c.get("main_net_inflow_ratio"),
            "heat": c.get("heat"),
            "rank": c.get("rank"),
            "rank_change": c.get("rank_change"),
            "limit_up_time": c.get("limit_up_time"),
            "seal_money": c.get("seal_money"),
            "continue_day_cnt": c.get("continue_day_cnt"),
            "continue_day_text": c.get("continue_day_text"),
            "open_times": c.get("open_times"),
            "is_limit_up": c.get("is_limit_up", False),
            "is_limit_down": c.get("is_limit_down", False),
            "is_limit_break": c.get("is_limit_break", False),
            "limit_reason": c.get("limit_reason"),
        })
    # 按成交额降序
    rows.sort(key=lambda x: -(x.get("turnover") or 0))

    snapshot = {
        "trade_date": trade_date,
        "collected_at": datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(rows),
        "rows": rows,
    }
    out_path = os.path.join(SNAP_DIR, f"{trade_date}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)
    print(f"因子快照完成 -> {out_path}（{len(rows)} 只）")


if __name__ == "__main__":
    main()
