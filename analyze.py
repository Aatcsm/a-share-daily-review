"""同花顺 A股每日复盘看板 - 分析引擎
读取 raw_snapshot.json，计算：
1. 板块涨跌幅排名（题材资金动向）
2. 市场情绪定级（冰点/低迷/修复/回暖/高潮/过热）
3. 龙头梯队与题材聚合
4. 生成分析结论 JSON，供看板展示
用法: python analyze.py
"""
import os
import json
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

BASE_URL = "https://fuyao.aicubes.cn"
SH_TZ = timezone(timedelta(hours=8))

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _load_api_key():
    key = os.environ.get("HITHINK_FINANCE_API_KEY", "")
    if key:
        return key
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("HITHINK_FINANCE_API_KEY="):
                    return line.split("=", 1)[1].strip()
    return ""


def _get(path, params=None):
    key = _load_api_key()
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-api-key": key})
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if body.get("code") != 0:
        raise RuntimeError(f"接口 {path} code={body.get('code')}")
    return body.get("data")


def fetch_sector_quotes(thscodes):
    """批量取板块指数快照，返回 {thscode: {name, pct, turnover}}"""
    result = {}
    codes = list(thscodes)
    # 分批，每批 50 个
    for i in range(0, len(codes), 50):
        batch = codes[i:i + 50]
        try:
            data = _get("/api/a-share-index/prices/snapshot", {"thscodes": ",".join(batch)})
            for it in data.get("item", []):
                result[it["thscode"]] = {
                    "thscode": it["thscode"],
                    "last_price": it.get("last_price"),
                    "pct": it.get("price_change_ratio_pct"),
                    "turnover": it.get("turnover"),
                }
        except Exception as e:
            print(f"  板块快照批次失败: {e}")
    return result


def analyze():
    raw_path = os.path.join(DATA_DIR, "raw_snapshot.json")
    with open(raw_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    out = {
        "generated_at": datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "target_date": raw.get("target_date"),
    }

    # ============ 1. 指数概览 ============
    indices = []
    for it in (raw.get("indices") or {}).get("item", []):
        indices.append({
            "thscode": it["thscode"],
            "name": INDEX_NAME.get(it["thscode"], it.get("ticker", "")),
            "last_price": it.get("last_price"),
            "pct": it.get("price_change_ratio_pct"),
            "turnover": it.get("turnover"),
        })
    out["indices"] = indices

    # ============ 2. 涨停/跌停/炸板池统计 ============
    lu = raw.get("limit_up_pool")
    ld = raw.get("limit_down_pool")
    lb = raw.get("limit_break_pool")
    up_items = (lu or {}).get("item", [])
    down_items = (ld or {}).get("item", [])
    break_items = (lb or {}).get("item", [])

    # 连板分布（从涨停池 continue_day_cnt 聚合）
    ladder_dist = {}
    for it in up_items:
        cnt = it.get("continue_day_cnt") or 1
        ladder_dist[cnt] = ladder_dist.get(cnt, 0) + 1

    out["limit_stats"] = {
        "limit_up_count": (lu or {}).get("pagination", {}).get("total", len(up_items)),
        "limit_down_count": (ld or {}).get("pagination", {}).get("total", len(down_items)),
        "limit_break_count": (lb or {}).get("pagination", {}).get("total", len(break_items)),
    }
    out["ladder_dist"] = ladder_dist

    # 连板天梯：最高板 + 梯队
    max_board = 0
    top_ladder_stocks = []
    for it in up_items:
        cnt = it.get("continue_day_cnt") or 1
        if cnt > max_board:
            max_board = cnt
    for it in up_items:
        if (it.get("continue_day_cnt") or 1) == max_board:
            top_ladder_stocks.append({
                "name": it.get("name"),
                "ticker": it.get("ticker"),
                "reason": it.get("limit_up_reason"),
                "seal_money": it.get("seal_money"),
                "limit_up_time": it.get("limit_up_time"),
                "board": it.get("continue_day_text"),
            })
    out["ladder"] = {
        "max_board": max_board,
        "top_stocks": top_ladder_stocks,
    }

    # ============ 3. 情绪定级 ============
    st = raw.get("limit_up_statistics") or {}
    seal_rate = st.get("seal_rate")
    up_count = out["limit_stats"]["limit_up_count"]
    break_count = out["limit_stats"]["limit_break_count"]
    down_count = out["limit_stats"]["limit_down_count"]

    # 晋级率（2板晋级率作为赚钱效应核心指标）
    promotion_2 = None
    for b in (st.get("page_boards") or []):
        if b.get("board_level") == "two":
            promotion_2 = b.get("promotion_rate")

    # 炸板率
    touched = st.get("touched_limit_up_stock_count", 0)
    break_rate = None
    if touched and touched > 0:
        break_rate = round(break_count / touched, 4)

    # 情绪评分（0-100）
    score = 50
    reasons = []
    if up_count is not None:
        if up_count >= 100:
            score += 20
            reasons.append(f"涨停{up_count}家，情绪亢奋")
        elif up_count >= 60:
            score += 12
            reasons.append(f"涨停{up_count}家，情绪偏暖")
        elif up_count >= 30:
            score += 4
            reasons.append(f"涨停{up_count}家，情绪中性")
        else:
            score -= 15
            reasons.append(f"涨停仅{up_count}家，情绪偏冷")
    if break_count is not None and up_count:
        if break_count > up_count:
            score -= 18
            reasons.append(f"炸板{break_count}家多于涨停，亏钱效应明显")
        elif break_count >= up_count * 0.5:
            score -= 8
            reasons.append(f"炸板{break_count}家，封板不稳")
    if down_count is not None:
        if down_count >= 20:
            score -= 15
            reasons.append(f"跌停{down_count}家，恐慌蔓延")
        elif down_count >= 8:
            score -= 6
            reasons.append(f"跌停{down_count}家，局部风险")
    if promotion_2 is not None:
        if promotion_2 >= 0.5:
            score += 10
            reasons.append(f"2板晋级率{round(promotion_2*100)}%，赚钱效应强")
        elif promotion_2 <= 0.2:
            score -= 10
            reasons.append(f"2板晋级率仅{round(promotion_2*100)}%，接力乏力")
    if seal_rate is not None:
        if seal_rate >= 0.75:
            score += 8
            reasons.append(f"封板率{round(seal_rate*100)}%，封板质量高")
        elif seal_rate <= 0.5:
            score -= 8
            reasons.append(f"封板率仅{round(seal_rate*100)}%，封板质量差")

    score = max(0, min(100, score))
    if score >= 80:
        level = "高潮"
    elif score >= 65:
        level = "回暖"
    elif score >= 50:
        level = "修复"
    elif score >= 35:
        level = "低迷"
    else:
        level = "冰点"

    out["sentiment"] = {
        "score": score,
        "level": level,
        "seal_rate": seal_rate,
        "break_rate": break_rate,
        "promotion_2": promotion_2,
        "reasons": reasons,
    }

    # ============ 4. 题材聚合（从涨停池的涨停原因提取题材关键词） ============
    theme_counter = {}
    for it in up_items:
        reason = it.get("limit_up_reason") or ""
        # 涨停原因用 + 分隔，每段可能含多个关键词
        for seg in reason.split("+"):
            seg = seg.strip()
            if seg and len(seg) <= 12:  # 过滤过长描述
                theme_counter[seg] = theme_counter.get(seg, 0) + 1
    themes = sorted(theme_counter.items(), key=lambda x: -x[1])[:15]
    out["themes"] = [{"theme": k, "count": v} for k, v in themes]

    # ============ 5. 板块涨跌幅排名（题材资金动向） ============
    concept_list = (raw.get("concept_index_list") or {}).get("item", [])
    industry_list = (raw.get("industry_index_list") or {}).get("item", [])

    # 名称映射
    name_map = {}
    for it in concept_list + industry_list:
        name_map[it["thscode"]] = it["name"]

    all_codes = [it["thscode"] for it in concept_list + industry_list]
    print(f"  拉取 {len(all_codes)} 个板块行情...")
    quotes = fetch_sector_quotes(all_codes)

    sector_rows = []
    for code, q in quotes.items():
        if q.get("pct") is None:
            continue
        sector_rows.append({
            "thscode": code,
            "name": name_map.get(code, code),
            "pct": q["pct"],
            "turnover": q.get("turnover"),
        })
    sector_rows.sort(key=lambda x: -(x["pct"] or 0))

    out["sector_top_gainers"] = sector_rows[:15]
    out["sector_top_losers"] = sector_rows[-15:][::-1]

    # ============ 6. 龙虎榜 ============
    dt = raw.get("dragon_tiger_all") or {}
    dt_items = dt.get("stock_items", [])
    # 按净买入排序取前10
    dt_sorted = sorted(dt_items, key=lambda x: -(x.get("net_value") or 0))[:10]
    out["dragon_tiger"] = {
        "trade_date": dt.get("trade_date"),
        "stock_count": dt.get("stock_count"),
        "top_net_buy": [
            {
                "name": it.get("name"),
                "ticker": it.get("ticker"),
                "net_value": it.get("net_value"),
                "org_net_value": it.get("org_net_value"),
                "change": it.get("change"),
                "reason": it.get("limit_reason"),
            } for it in dt_sorted
        ],
    }
    # 游资榜
    hm = raw.get("dragon_tiger_hot_money") or {}
    hm_items = hm.get("hot_money_items", [])
    hm_sorted = sorted(hm_items, key=lambda x: -(x.get("buying") or 0))[:10]
    out["hot_money"] = [
        {"name": it.get("name"), "buying": it.get("buying"),
         "stocks": [r.get("name") for r in (it.get("rows") or [])[:3]]}
        for it in hm_sorted
    ]

    # ============ 7. 热股榜 ============
    hs = raw.get("hot_stock_list") or {}
    out["hot_stocks"] = (hs.get("item") or [])[:15]

    # ============ 8. 涨停股明细（热门涨停核心） ============
    # 先聚合板块涨停家数（供 main_sector 排序用）
    GENERIC_SECTORS = {"融资融券", "沪股通", "深股通", "一带一路", "粤港澳大湾区",
                       "京津冀一体化", "转融券标的", "标普道琼斯A股", "MSCI概念",
                       "富时罗素概念", "两融标的", "证金持股", "中字头股票", "央企国企改革"}
    _sector_cnt = {}
    for _it in up_items:
        for _c in _it.get("concepts", []):
            if _c in GENERIC_SECTORS:
                continue
            _sector_cnt[_c] = _sector_cnt.get(_c, 0) + 1

    limit_up_detail = []
    for it in up_items:
        limit_up_detail.append({
            "thscode": it.get("thscode"),
            "ticker": it.get("ticker"),
            "name": it.get("name"),
            "board": it.get("continue_day_text"),
            "board_num": it.get("continue_day_cnt"),
            "last_price": it.get("last_price"),
            "pct": it.get("price_change_ratio_pct"),
            "prev_price": it.get("prev_price"),
            "limit_up_time": it.get("limit_up_time"),
            "reason": it.get("limit_up_reason"),
            "seal_money": it.get("seal_money"),
            "max_seal_money": it.get("max_seal_money"),
            "open_times": it.get("open_times"),
            "turnover": it.get("turnover"),
            "volume": it.get("volume"),
            "turnover_ratio": it.get("turnover_ratio"),        # 换手率（小数）
            "main_net_inflow": it.get("main_net_inflow"),      # 主力净流入（元）
            "concepts": it.get("concepts", []),
            "industries": it.get("industries", []),
            "kline": it.get("kline", []),
            "intraday": it.get("intraday", []),                # 分时分钟级序列
        })
    out["limit_up_detail"] = limit_up_detail

    # 同板块对比：为每只涨停股找同概念板块的其它涨停股
    for it in limit_up_detail:
        own = set(c for c in it["concepts"] if c not in GENERIC_SECTORS)
        peers = []
        for other in limit_up_detail:
            if other["thscode"] == it["thscode"]:
                continue
            shared = own & set(c for c in other["concepts"] if c not in GENERIC_SECTORS)
            if shared:
                peers.append({
                    "thscode": other["thscode"],
                    "ticker": other["ticker"],
                    "name": other["name"],
                    "board": other["board"],
                    "pct": other["pct"],
                    "turnover": other["turnover"],
                    "turnover_ratio": other["turnover_ratio"],
                    "main_net_inflow": other["main_net_inflow"],
                    "shared_sectors": list(shared),
                })
        # 按共享板块数量排序，取前 8
        peers.sort(key=lambda x: -len(x["shared_sectors"]))
        it["same_sector_peers"] = peers[:8]
        it["main_sector"] = sorted(own, key=lambda c: _sector_cnt.get(c, 0), reverse=True)[:3] if own else []

    # 板块涨停家数聚合（复用上面已算好的 _sector_cnt）
    sector_rank = sorted(_sector_cnt.items(), key=lambda x: -x[1])[:15]
    out["sector_limit_rank"] = [{"name": k, "count": v} for k, v in sector_rank]

    # 按成交额排序的涨停股（资金量维度）
    by_turnover = sorted(limit_up_detail, key=lambda x: -(x.get("turnover") or 0))
    out["limit_up_by_turnover"] = [
        {"name": x["name"], "ticker": x["ticker"], "board": x["board"],
         "turnover": x["turnover"], "reason": x["reason"]}
        for x in by_turnover[:10]
    ]

    # ============ 9. 生成复盘建议 ============
    out["suggestion"] = build_suggestion(out)

    out_path = os.path.join(DATA_DIR, "analysis.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"分析完成 -> {out_path}")
    print(f"  情绪定级: {level} (评分 {score}/100)")
    print(f"  涨停 {out['limit_stats']['limit_up_count']} / 跌停 {out['limit_stats']['limit_down_count']} / 炸板 {out['limit_stats']['limit_break_count']}")
    print(f"  最高连板: {max_board}板")
    return out


def build_suggestion(o):
    """基于情绪定级 + 题材 + 梯队，生成复盘建议文案。"""
    s = o["sentiment"]
    level = s["level"]
    ladder = o["ladder"]
    themes = o["themes"]
    tips = []

    # 情绪维度建议
    level_advice = {
        "高潮": "情绪亢奋，追高风险大。明日重点关注高位股分歧信号，警惕退潮，适合兑现利润、控制仓位。",
        "回暖": "赚钱效应回升，可适度参与主线题材的补涨与低位首板，但需观察晋级率能否持续。",
        "修复": "情绪中性偏弱，建议轻仓试错，聚焦有辨识度的龙头，避免打无逻辑的首板。",
        "低迷": "情绪偏冷，接力意愿弱。建议空仓观望或只做超跌反抽，等待冰点后的修复信号。",
        "冰点": "情绪冰点，往往孕育反转。可留意新题材首板与逆势抗跌品种，但仓位务必保守，等右侧确认。",
    }
    tips.append({"title": "情绪判断", "content": level_advice.get(level, "")})

    # 题材维度
    if themes:
        top3 = "、".join([t["theme"] for t in themes[:3]])
        tips.append({"title": "主线题材", "content": f"今日涨停题材集中在：{top3}。关注这些方向是否有持续性（明日晋级率是关键验证）。"})

    # 梯队维度
    if ladder["max_board"] >= 3:
        top_names = "、".join([s2["name"] for s2 in ladder["top_stocks"][:3]])
        tips.append({"title": "龙头梯队", "content": f"最高 {ladder['max_board']} 板（{top_names}），梯队高度反映市场风险偏好，关注龙头能否继续打开空间。"})
    elif ladder["max_board"] == 2:
        tips.append({"title": "龙头梯队", "content": "最高仅2板，连板高度受限，说明市场缺乏持续赚钱效应，短线谨慎。"})
    else:
        tips.append({"title": "龙头梯队", "content": "无连板股，市场高度被压制，短线情绪极弱，观望为主。"})

    # 风险提示
    risks = []
    if o["limit_stats"]["limit_down_count"] >= 8:
        risks.append(f"跌停{o['limit_stats']['limit_down_count']}家，注意亏钱效应扩散")
    if o["limit_stats"]["limit_break_count"] > o["limit_stats"]["limit_up_count"]:
        risks.append("炸板数超过涨停数，封板意愿极弱")
    if s["promotion_2"] is not None and s["promotion_2"] <= 0.2:
        risks.append("2板晋级率偏低，接力情绪差")
    if not risks:
        risks.append("暂无显著系统性风险信号，但仍需遵守纪律、控制仓位")
    tips.append({"title": "风险提示", "content": "；".join(risks) + "。"})

    return tips


INDEX_NAME = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000688.SH": "科创50",
    "899050.BJ": "北证50",
    "000300.SH": "沪深300",
}


if __name__ == "__main__":
    analyze()
