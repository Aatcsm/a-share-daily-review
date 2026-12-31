"""分时数据采集 - AKShare 新浪分时（stock_intraday_sina）

为每只涨停股拉取当日分时逐笔数据，降采样为分钟级序列（价格 + 分钟成交量），
用于看板"复刻今日走势动画 + 底部量能柱"。

用法: python fetch_intraday.py [交易日YYYY-MM-DD]
输出: 更新 data/raw_snapshot.json 里每只涨停股的 intraday 字段

intraday 结构（分钟级降采样）:
  [{ "t": "09:30", "p": 3.49, "v": 12345600 }, ...]
  t=分钟时间, p=该分钟最新价, v=该分钟成交量(股，逐笔求和)
"""
import os
import json
import time
import sys
from datetime import datetime, timezone, timedelta
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed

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


def find_latest_trade_date(thscode, start_date, max_back=7):
    """从 start_date 往前找第一个有分时数据的交易日（凌晨/非交易时段回退）。"""
    symbol = code_to_sina(thscode)
    d = datetime.strptime(start_date, "%Y-%m-%d")
    for i in range(max_back):
        date = (d - timedelta(days=i)).strftime("%Y%m%d")
        try:
            df = ak.stock_intraday_sina(symbol=symbol, date=date)
            if df is not None and not df.empty and "ticktime" in df.columns and len(df) > 0:
                return date
        except Exception:
            continue
        time.sleep(0.1)
    return None


def get_intraday_sina(thscode, trade_date):
    """拉取分时逐笔并降采样为分钟级。返回 (data, 实际交易日) 或 (None, None)。

    优化说明：
    - 优先直连目标交易日，成功即返回（收盘后数据已就绪，绝大多数命中）
    - 仅在直连失败时回退最近交易日，且最多回退 3 天（原 7 天）
    - 全程由调用方并发控制，这里不再做逐日慢回退
    """
    symbol = code_to_sina(thscode)
    date = trade_date.replace("-", "")
    try:
        df = ak.stock_intraday_sina(symbol=symbol, date=date)
    except Exception:
        df = None
    if df is None or df.empty or "ticktime" not in df.columns:
        # 回退到最近交易日（缩短为最多3天，且只做这一次回退尝试）
        fallback = find_latest_trade_date(thscode, trade_date, max_back=3)
        if fallback is None:
            return None, None
        date = fallback
        try:
            df = ak.stock_intraday_sina(symbol=symbol, date=date)
        except Exception:
            return None, None
        if df is None or df.empty:
            return None, None

    # 分钟聚合：同一分钟内，价格取最后一笔，成交量求和
    minute_map = OrderedDict()
    for _, r in df.iterrows():
        tt = str(r["ticktime"]).strip()
        if len(tt) < 5:
            continue
        # 取 HH:MM
        hm = tt[:5]
        price = r.get("price")
        vol = r.get("volume")
        if price is None or pd_isna(price):
            continue
        try:
            price = float(price)
            vol = float(vol) if vol is not None and not pd_isna(vol) else 0.0
        except (ValueError, TypeError):
            continue
        if hm in minute_map:
            minute_map[hm]["p"] = price
            minute_map[hm]["v"] += vol
        else:
            minute_map[hm] = {"p": price, "v": vol}

    # 转成列表，价格保留2位小数，成交量取整
    out = []
    for hm, d in minute_map.items():
        out.append({
            "t": hm,
            "p": round(d["p"], 2),
            "v": int(round(d["v"])),
        })
    return out, date


def pd_isna(v):
    try:
        import pandas as pd
        return pd.isna(v)
    except Exception:
        return v is None


def main():
    if not HAS_AK:
        print("未安装 akshare，退出")
        return

    raw_path = os.path.join(DATA_DIR, "raw_snapshot.json")
    with open(raw_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    lu = raw.get("limit_up_pool")
    if not lu or not lu.get("item"):
        print("无涨停池数据，退出")
        return

    # 交易日：命令行参数 > 涨停统计 trade_date > raw target_date
    target_date = None
    if len(sys.argv) > 1:
        target_date = sys.argv[1]
    if not target_date:
        st = raw.get("limit_up_statistics") or {}
        target_date = st.get("trade_date") or raw.get("target_date")
    if not target_date:
        target_date = datetime.now(SH_TZ).strftime("%Y-%m-%d")
    print(f"分时目标交易日: {target_date}")

    items = lu["item"]
    ok = 0
    actual_date = None

    # 并发拉取：涨停股数量通常 60-100 只，串行约 10-15 分钟，并发 8 线程可压到 1-2 分钟
    CONCURRENCY = int(os.environ.get("INTRA_DAY_CONCURRENCY", "8"))
    results = {}
    total = len(items)

    def _fetch(i, code):
        return i, get_intraday_sina(code, target_date)

    with ThreadPoolExecutor(max_workers=CONCURRENCY) as ex:
        futs = {ex.submit(_fetch, i, it["thscode"]): i for i, it in enumerate(items)}
        done = 0
        for fut in as_completed(futs):
            i, (intraday, adate) = fut.result()
            done += 1
            results[i] = (intraday, adate)
            if done % 10 == 0 or done == total:
                print(f"  分时进度 {done}/{total}")

    for i, it in enumerate(items):
        intraday, adate = results.get(i, (None, None))
        if intraday and len(intraday) > 5:
            it["intraday"] = intraday
            ok += 1
            if actual_date is None:
                actual_date = adate
        else:
            it["intraday"] = []

    raw["limit_up_pool"] = lu
    raw["_intraday_at"] = datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    raw["_intraday_source"] = "akshare(新浪分时, 分钟降采样)"
    raw["_intraday_trade_date"] = actual_date

    with open(raw_path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)

    print(f"分时数据: 补齐 {ok}/{len(items)} 只涨停股")


if __name__ == "__main__":
    main()
