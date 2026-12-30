"""同花顺 A股每日复盘看板 - 游资近3日进出资金采集
拉取近3个交易日的龙虎榜游资榜（board_type=hot_money），逐日落盘，
供 analyze.py 按席位聚合近3天进出个股资金。
用法: python fetch_hot_money_3d.py [--days 3]
"""
import os
import sys
import json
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


def _get(path, params=None):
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


def recent_trade_dates(days=3, end=None):
    """从 end（默认今天）往前回溯 days 个有数据的交易日。
    通过尝试查询龙虎榜接口（date 参数）判断某日是否为交易日（code=0 且有数据）。
    """
    dates = []
    cur = end or datetime.now(SH_TZ).date()
    probe = 0
    # 最多往前回退 15 个自然日找交易日（须有席位数据才算有效交易日）
    while len(dates) < days and probe < 15:
        dstr = cur.strftime("%Y-%m-%d")
        try:
            data = _get("/api/a-share/special-data/dragon-tiger-list",
                        {"board_type": "hot_money", "date": dstr})
            # 只有当该日返回的 trade_date 有效、且有游资席位数据时才算有效交易日
            if data and data.get("trade_date") and data.get("hot_money_items"):
                dates.append(dstr)
        except Exception:
            pass  # 非交易日/无数据，跳过
        cur -= timedelta(days=1)
        probe += 1
    return dates


def fetch_date(dstr):
    """拉取某交易日的游资榜原始数据（仅保留聚合所需字段）。"""
    data = _get("/api/a-share/special-data/dragon-tiger-list",
                {"board_type": "hot_money", "date": dstr})
    items = data.get("hot_money_items", [])
    seats = []
    for it in items:
        rows = []
        for r in it.get("rows", []):
            rows.append({
                "name": r.get("name"),
                "ticker": r.get("ticker"),
                "thscode": r.get("thscode"),
                "change": r.get("change"),
                "net_value": r.get("net_value"),
                "hot_money_net_value": r.get("hot_money_net_value"),
                "hot_money_item_net_value": r.get("hot_money_item_net_value"),
                "concepts": [c.get("name") for c in (r.get("concept_list") or []) if c.get("name")],
                "limit_reason": r.get("limit_reason"),
            })
        seats.append({
            "name": it.get("name"),
            "buying": it.get("buying"),
            "rows": rows,
        })
    return {"trade_date": data.get("trade_date"), "seats": seats}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=3, help="回溯交易日数量，默认3")
    parser.add_argument("--out", default=None, help="输出 JSON 路径")
    args = parser.parse_args()

    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(data_dir, exist_ok=True)

    dates = recent_trade_dates(args.days)
    print(f"近 {args.days} 个交易日: {dates}")

    result = {"fetch_time": datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S"),
              "days": dates, "daily": {}}
    for d in dates:
        try:
            result["daily"][d] = fetch_date(d)
            print(f"  [OK] {d}: {len(result['daily'][d]['seats'])} 个席位")
        except Exception as e:
            print(f"  [FAIL] {d}: {e}")
            result["daily"][d] = {"trade_date": d, "seats": [], "_err": str(e)}

    out_path = args.out or os.path.join(data_dir, "hot_money_3d.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"采集完成 -> {out_path}")


if __name__ == "__main__":
    main()
