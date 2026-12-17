"""补充数据采集 - AKShare 换手率 + 主力资金净流入
同花顺公开 API 没有换手率和资金流向字段，用 AKShare 补齐：
- 换手率：新浪源 stock_zh_a_hist_sina（含 turnover、outstanding_share）
- 资金净流入：同花顺源 stock_fund_flow_individual_ths('即时')（全市场一次拉取，字段：净额/换手率）

用法: python fetch_extra.py
输出: 更新 data/raw_snapshot.json 里每只涨停股的 turnover_ratio / main_net_inflow
"""
import os
import json
import time
import re
from datetime import datetime, timezone, timedelta

SH_TZ = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

try:
    import akshare as ak
    HAS_AK = True
except ImportError:
    HAS_AK = False
    print("警告: 未安装 akshare，请运行 python -m pip install akshare")


def code_to_sina(thscode):
    """600376.SH -> sh600376"""
    ticker, suffix = thscode.split(".")
    return ("sh" if suffix == "SH" else "sz" if suffix == "SZ" else "bj") + ticker


def parse_cn_money(s):
    """把 '7189.24万' / '2.83亿' / '1.48亿' 转成元(float)。"""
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
    """把 '5.12%' 转成小数 0.0512。"""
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


def get_turnover_sina(thscode, target_date):
    """新浪日线取换手率，返回 (换手率小数, 流通股本)。"""
    symbol = code_to_sina(thscode)
    start = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=10)).strftime("%Y%m%d")
    end = (datetime.strptime(target_date, "%Y-%m-%d") + timedelta(days=2)).strftime("%Y%m%d")
    try:
        df = ak.stock_zh_a_hist_sina(symbol=symbol, start_date=start, end_date=end, adjust="")
        if df is None or df.empty:
            return None, None
        target = target_date.replace("-", "")
        row = df[df["date"].astype(str).str.replace("-", "") == target]
        if row.empty:
            row = df.tail(1)
        r = row.iloc[-1]
        return float(r.get("turnover")), float(r.get("outstanding_share"))
    except Exception:
        return None, None


def get_fund_flow_ths_all():
    """同花顺个股资金流即时榜，返回 {ticker: {net_inflow, turnover_ratio}}。"""
    try:
        df = ak.stock_fund_flow_individual_ths(symbol="即时")
        if df is None or df.empty:
            return {}
        result = {}
        for _, r in df.iterrows():
            ticker = str(r.get("股票代码", "")).zfill(6)
            if not ticker or ticker == "000000":
                continue
            result[ticker] = {
                "net_inflow": parse_cn_money(r.get("净额")),
                "turnover_ratio": parse_cn_pct(r.get("换手率")),
            }
        return result
    except Exception:
        return {}


def main():
    raw_path = os.path.join(DATA_DIR, "raw_snapshot.json")
    with open(raw_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    if not HAS_AK:
        print("未安装 akshare，退出")
        return

    lu = raw.get("limit_up_pool")
    if not lu or not lu.get("item"):
        print("无涨停池数据，退出")
        return

    st = raw.get("limit_up_statistics") or {}
    target_date = st.get("trade_date") or raw.get("target_date")
    if not target_date:
        target_date = datetime.now(SH_TZ).strftime("%Y-%m-%d")
    print(f"目标交易日: {target_date}")

    items = lu["item"]

    # 1. 资金流向 + 换手率（同花顺即时榜，全市场一次拉取）
    flow_map = get_fund_flow_ths_all()
    print(f"同花顺资金流即时榜: 覆盖 {len(flow_map)} 只")

    ok_turnover = 0
    ok_flow = 0

    for it in items:
        code = it["thscode"]
        ticker = code.split(".")[0]

        # 换手率：优先新浪（日频精确），资金流里的换手率作兜底
        tr, oshare = get_turnover_sina(code, target_date)
        if tr is not None:
            it["turnover_ratio"] = tr
            it["outstanding_share"] = oshare
            ok_turnover += 1
        else:
            f = flow_map.get(ticker)
            if f and f.get("turnover_ratio") is not None:
                it["turnover_ratio"] = f["turnover_ratio"]
                it["outstanding_share"] = None
                ok_turnover += 1
            else:
                it["turnover_ratio"] = None
                it["outstanding_share"] = None

        # 资金净流入
        f = flow_map.get(ticker)
        if f and f.get("net_inflow") is not None:
            it["main_net_inflow"] = f["net_inflow"]
            ok_flow += 1
        else:
            it["main_net_inflow"] = None

        time.sleep(0.1)

    raw["limit_up_pool"] = lu
    raw["_extra_enriched_at"] = datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    raw["_extra_source"] = "akshare(新浪换手率 + 同花顺资金流即时榜)"

    with open(raw_path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)

    print(f"换手率: 补齐 {ok_turnover}/{len(items)}")
    print(f"资金净流入: 补齐 {ok_flow}/{len(items)}")


if __name__ == "__main__":
    main()
