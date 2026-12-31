"""同花顺 A股每日复盘看板 - 数据采集层
直连同花顺官方 REST API，拉取复盘核心数据并落成 JSON 快照。
用法: python fetch_data.py [--date YYYY-MM-DD]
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

# 从 .env 读取（若未设置环境变量）
if not API_KEY:
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("HITHINK_FINANCE_API_KEY="):
                    API_KEY = line.split("=", 1)[1].strip()

SH_TZ = timezone(timedelta(hours=8))

# 核心指数（上证/深证/创业板/科创50/北证50/沪深300）
INDEX_CODES = ["000001.SH", "399001.SZ", "399006.SZ", "000688.SH", "899050.BJ", "000300.SH"]


def _get(path, params=None):
    """发送 GET 请求，返回业务 data 字段。"""
    if not API_KEY:
        raise RuntimeError("缺少 HITHINK_FINANCE_API_KEY，请配置 .env")
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-api-key": API_KEY})
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if body.get("code") != 0:
        raise RuntimeError(f"接口 {path} 返回业务错误 code={body.get('code')} msg={body.get('message')}")
    return body.get("data")


def fetch_all(target_date):
    """拉取全部复盘数据，返回一个 dict。"""
    result = {"fetch_time": datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S"),
              "target_date": target_date}

    # 1. 指数快照
    try:
        result["indices"] = _get("/api/a-share-index/prices/snapshot",
                                 {"thscodes": ",".join(INDEX_CODES)})
    except Exception as e:
        result["indices"] = None
        result["_err_indices"] = str(e)

    # 2. 涨停股票池（全量，size=200）
    try:
        params = {"page": 1, "size": 200, "sort_field": "continue_day_cnt", "sort_dir": "desc"}
        if target_date:
            params["date"] = target_date
        result["limit_up_pool"] = _get("/api/a-share/special-data/limit-up-pool", params)
    except Exception as e:
        result["limit_up_pool"] = None
        result["_err_limit_up_pool"] = str(e)

    # 3. 跌停股票池
    try:
        params = {"page": 1, "size": 200}
        if target_date:
            params["date"] = target_date
        result["limit_down_pool"] = _get("/api/a-share/special-data/limit-down-pool", params)
    except Exception as e:
        result["limit_down_pool"] = None
        result["_err_limit_down_pool"] = str(e)

    # 4. 炸板股票池
    try:
        params = {"page": 1, "size": 200}
        if target_date:
            params["date"] = target_date
        result["limit_break_pool"] = _get("/api/a-share/special-data/limit-break-pool", params)
    except Exception as e:
        result["limit_break_pool"] = None
        result["_err_limit_break_pool"] = str(e)

    # 5. 涨停市场统计（封板率、晋级率、连板家数）
    try:
        params = {}
        if target_date:
            params["date"] = target_date
        result["limit_up_statistics"] = _get("/api/a-share/special-data/limit-up-statistics", params)
    except Exception as e:
        result["limit_up_statistics"] = None
        result["_err_limit_up_statistics"] = str(e)

    # 6. 连板天梯（近30日连板矩阵）
    try:
        result["limit_up_ladder"] = _get("/api/a-share/special-data/limit-up-ladder")
    except Exception as e:
        result["limit_up_ladder"] = None
        result["_err_limit_up_ladder"] = str(e)

    # 7. 龙虎榜（全部榜 + 机构榜 + 游资榜）
    try:
        params = {"board_type": "all"}
        if target_date:
            params["date"] = target_date
        result["dragon_tiger_all"] = _get("/api/a-share/special-data/dragon-tiger-list", params)
    except Exception as e:
        result["dragon_tiger_all"] = None
        result["_err_dragon_tiger_all"] = str(e)

    try:
        params = {"board_type": "hot_money"}
        if target_date:
            params["date"] = target_date
        result["dragon_tiger_hot_money"] = _get("/api/a-share/special-data/dragon-tiger-list", params)
    except Exception as e:
        result["dragon_tiger_hot_money"] = None
        result["_err_dragon_tiger_hot_money"] = str(e)

    # 8. 热股榜单
    try:
        result["hot_stock_list"] = _get("/api/a-share/special-data/hot-stock-list",
                                        {"limit": 50})
    except Exception as e:
        result["hot_stock_list"] = None
        result["_err_hot_stock_list"] = str(e)

    # 9. 概念板块列表（用于后续取板块涨幅）
    try:
        result["concept_index_list"] = _get("/api/a-share-index/catalog/ths-index-list",
                                            {"tag": "cn_concept"})
    except Exception as e:
        result["concept_index_list"] = None
        result["_err_concept_index_list"] = str(e)

    # 10. 行业板块列表
    try:
        result["industry_index_list"] = _get("/api/a-share-index/catalog/ths-index-list",
                                             {"tag": "industry"})
    except Exception as e:
        result["industry_index_list"] = None
        result["_err_industry_index_list"] = str(e)

    # ===== 涨停股明细补充（资金/板块/日K） =====
    _enrich_limit_up(result)

    return result


def _enrich_limit_up(result):
    """为涨停池每只股补充：行情快照（成交额/成交量）、所属板块、日K线。"""
    lu = result.get("limit_up_pool")
    if not lu or not lu.get("item"):
        return
    up_items = lu["item"]
    codes = [it["thscode"] for it in up_items]

    # (a) 批量行情快照：成交额、成交量、涨跌幅、最高最低
    snapshot_map = {}
    try:
        for i in range(0, len(codes), 50):
            batch = codes[i:i + 50]
            data = _get("/api/a-share/prices/snapshot", {"thscodes": ",".join(batch)})
            for it in data.get("item", []):
                snapshot_map[it["thscode"]] = it
    except Exception as e:
        result["_err_limit_up_snapshot"] = str(e)

    # (b) 批量反查所属板块（概念+行业），一次最多100个
    sector_map = {}
    try:
        for i in range(0, len(codes), 100):
            batch = codes[i:i + 100]
            data = _get("/api/a-share-index/constituents/ths-index-list-by-stock",
                        {"thscode": ",".join(batch)})
            for grp in data.get("item", []):
                concepts = []
                industries = []
                for idx in grp.get("index_list", []):
                    if idx.get("type") == "industry":
                        industries.append(idx.get("name"))
                    else:
                        concepts.append(idx.get("name"))
                sector_map[grp["thscode"]] = {
                    "concepts": concepts[:6],
                    "industries": industries[:3],
                }
    except Exception as e:
        result["_err_limit_up_sector"] = str(e)

    # (c) 日K线（每只一个请求，近30日）
    now_ms = int(time.time() * 1000)
    start_ms = int((time.time() - 40 * 86400) * 1000)
    kline_map = {}
    for code in codes:
        try:
            data = _get("/api/a-share/prices/historical",
                        {"thscode": code, "interval": "1d",
                         "start": start_ms, "end": now_ms, "adjust": "forward"})
            kline_map[code] = data.get("item", [])
        except Exception as e:
            kline_map[code] = []
        time.sleep(0.08)  # 轻微限速，避免触发限流

    # 合并进涨停池
    for it in up_items:
        code = it["thscode"]
        snap = snapshot_map.get(code, {})
        it["turnover"] = snap.get("turnover")          # 成交额
        it["volume"] = snap.get("volume")              # 成交量
        it["high_price"] = snap.get("high_price")
        it["low_price"] = snap.get("low_price")
        it["open_price"] = snap.get("open_price")
        it["prev_price"] = snap.get("prev_price")
        sec = sector_map.get(code, {})
        it["concepts"] = sec.get("concepts", [])
        it["industries"] = sec.get("industries", [])
        it["kline"] = kline_map.get(code, [])

    result["limit_up_pool"] = lu


def _resolve_target_date():
    """未显式指定日期时，自动探测最近交易日。

    用「涨停统计」接口的 trade_date 作为依据（收盘后=当天，切换及时）。
    避免龙虎榜接口默认日期 T+1 延迟导致数据错位。
    """
    try:
        st = _get("/api/a-share/special-data/limit-up-statistics", {})
        td = st.get("trade_date") if st else None
        if td:
            return td
    except Exception:
        pass
    return datetime.now(SH_TZ).strftime("%Y-%m-%d")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=None, help="目标交易日 YYYY-MM-DD，默认最近交易日")
    parser.add_argument("--out", default=None, help="输出 JSON 路径")
    args = parser.parse_args()

    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(data_dir, exist_ok=True)

    target_date = args.date or _resolve_target_date()
    print(f"目标交易日: {target_date}")

    result = fetch_all(target_date)

    out_path = args.out or os.path.join(data_dir, "raw_snapshot.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    # 打印摘要
    print(f"采集完成 -> {out_path}")
    for key in ["indices", "limit_up_pool", "limit_down_pool", "limit_break_pool",
                "limit_up_statistics", "limit_up_ladder", "dragon_tiger_all",
                "dragon_tiger_hot_money", "hot_stock_list"]:
        val = result.get(key)
        if val is None:
            print(f"  [FAIL] {key}: {result.get('_err_' + key, 'unknown')}")
        else:
            if key == "indices" and val.get("item"):
                print(f"  [OK] indices: {len(val['item'])} 只指数")
            elif key == "limit_up_pool" and val.get("pagination"):
                print(f"  [OK] limit_up_pool: total={val['pagination']['total']}")
            elif key == "limit_up_statistics":
                print(f"  [OK] limit_up_statistics: trade_date={val.get('trade_date')}")
            else:
                print(f"  [OK] {key}")


if __name__ == "__main__":
    main()
