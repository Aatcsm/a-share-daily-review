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

# 游资席位映射库（知名游资别名/席位 → 风格/手法）
try:
    from hot_money_seats import annotate_alias, annotate_seat
except ImportError:
    annotate_alias = lambda x: None
    annotate_seat = lambda x: None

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

    # ============ 6. 龙虎榜（深度分析） ============
    out["dragon_tiger"] = build_longhu_analysis(raw)
    # 游资席位近3天进出资金统计
    out["dragon_tiger"]["hot_money_3d"] = build_hot_money_3d(raw)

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

    # ============ 8.5 短线情绪分析（龙虎榜页用） ============
    out["shortline"] = build_shortline_emotion(out)

    # ============ 8.6 短线异动因子推荐（每日TOP3） ============
    try:
        from recommend_model import build_recommend
        out["recommend"] = build_recommend()
    except Exception as e:
        out["recommend"] = {"status": "error", "message": str(e)}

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


def build_shortline_emotion(out):
    """短线情绪分析：情绪分位带、连板天梯、涨停时间轴、封单强度、次日关注清单。

    基于 out（含 limit_up_detail / limit_stats / ladder / sentiment / dragon_tiger）。
    """
    lu = out.get("limit_up_detail", [])
    ls = out.get("limit_stats", {})
    sent = out.get("sentiment", {})
    lhb = out.get("dragon_tiger", {})

    up_cnt = ls.get("limit_up_count") or 0
    down_cnt = ls.get("limit_down_count") or 0
    break_cnt = ls.get("limit_break_count") or 0

    # ---------- 1. 情绪分位带（0-100，五档分位线 29/43/57/72） ----------
    # 综合评分复用 sent["score"]，另算炸板率/晋级率等明细
    score = sent.get("score", 50)
    touched = up_cnt + break_cnt
    seal_rate = round(up_cnt / touched, 4) if touched else None
    break_rate = round(break_cnt / touched, 4) if touched else None

    # 分位档（看带不看点）
    if score >= 72:
        band = "沸腾"
    elif score >= 57:
        band = "偏强"
    elif score >= 43:
        band = "中性"
    elif score >= 29:
        band = "偏弱"
    else:
        band = "冰点"
    # 仓位上限建议（情绪周期惯例映射）
    position_map = {"沸腾": 40, "偏强": 70, "中性": 50, "偏弱": 30, "冰点": 20}
    position = position_map[band]

    # ---------- 2. 连板天梯（按板位分档，含封单强度） ----------
    # 封单强度 = 封单资金 / 流通市值（用 turnover 作为成交额近似，缺失则用 seal_money 本身）
    ladder_by_board = {}
    for it in lu:
        b = it.get("board_num") or 1
        b = int(b) if b else 1
        if b < 2:
            continue  # 天梯只展示 2 板及以上（1 板在涨停列表里看）
        seal_money = it.get("seal_money") or 0
        turnover = it.get("turnover") or 0
        seal_ratio = round(seal_money / turnover, 3) if turnover else None
        ladder_by_board.setdefault(b, []).append({
            "name": it.get("name"),
            "ticker": it.get("ticker"),
            "thscode": it.get("thscode"),
            "board_num": b,
            "limit_up_time": it.get("limit_up_time"),
            "open_times": it.get("open_times"),
            "seal_money": seal_money,
            "turnover": turnover,
            "seal_ratio": seal_ratio,
            "turnover_ratio": it.get("turnover_ratio"),
            "reason": it.get("reason"),
            "concepts": it.get("concepts", [])[:3],
        })
    # 按板位降序排列，每档内按封单强度降序
    ladder_tiers = []
    for b in sorted(ladder_by_board.keys(), reverse=True):
        rows = sorted(ladder_by_board[b], key=lambda x: -(x.get("seal_ratio") or 0))
        ladder_tiers.append({"board": b, "stocks": rows})

    # ---------- 3. 涨停时间轴分布 ----------
    time_buckets = {"一字板": 0, "09:35前": 0, "09:35-10:00": 0, "10:00-11:30": 0,
                    "13:00-14:30": 0, "尾盘14:30后": 0}
    for it in lu:
        t = it.get("limit_up_time") or ""
        if not t:
            continue
        # 时间格式如 "09:35:00" 或 "093500"，统一取 HH:MM
        t = str(t).replace(":", "").replace(" ", "")
        if len(t) >= 4:
            hh = int(t[:2]); mm = int(t[2:4])
            minutes = hh * 60 + mm
        else:
            continue
        if minutes <= 9 * 60 + 25 + 1:  # 9:25 集合竞价一字
            time_buckets["一字板"] += 1
        elif minutes <= 9 * 60 + 35:
            time_buckets["09:35前"] += 1
        elif minutes <= 10 * 60:
            time_buckets["09:35-10:00"] += 1
        elif minutes <= 11 * 60 + 30:
            time_buckets["10:00-11:30"] += 1
        elif minutes <= 14 * 60 + 30:
            time_buckets["13:00-14:30"] += 1
        else:
            time_buckets["尾盘14:30后"] += 1
    # 早盘板占比（衡量封板质量：越早越强）
    early_cnt = time_buckets["一字板"] + time_buckets["09:35前"] + time_buckets["09:35-10:00"]
    early_ratio = round(early_cnt / len(lu), 3) if lu else None

    # ---------- 4. 涨停股平均开板次数（封板深度） ----------
    open_times_list = [it.get("open_times") for it in lu if it.get("open_times") is not None]
    avg_open = round(sum(open_times_list) / len(open_times_list), 2) if open_times_list else None

    # ---------- 5. 次日关注清单（机构/游资/净买/席位数 加权打分） ----------
    watchlist = []
    stocks = lhb.get("stocks", [])
    for s in stocks:
        org = s.get("org_net_value") or 0
        hm = s.get("hot_money_net_value") or 0
        net = s.get("net_value") or 0
        # 归一化到 0-100（用全榜单最大值做参考）
        # 先算基础分（机构、游资、净买三项各自按符号与量级打分）
        def norm(v, scale):
            return max(0, min(100, v / scale * 100)) if scale else 0
        score_org = norm(org, 5e8)
        score_hm = norm(hm, 5e8)
        score_net = norm(net, 5e8)
        # 加权：机构0.35 / 游资0.35 / 净买0.20 / 席位(用净买符号+概念数近似)0.10
        seat_score = 0
        if len(s.get("concepts", [])) >= 2:
            seat_score = 100
        elif s.get("concepts"):
            seat_score = 50
        total_score = score_org * 0.35 + score_hm * 0.35 + score_net * 0.20 + seat_score * 0.10
        watchlist.append({
            "name": s.get("name"),
            "ticker": s.get("ticker"),
            "thscode": s.get("thscode"),
            "change": s.get("change"),
            "net_value": net,
            "org_net_value": org,
            "hot_money_net_value": hm,
            "concepts": s.get("concepts", [])[:3],
            "score": round(total_score, 1),
            "reason": s.get("limit_reason"),
        })
    watchlist.sort(key=lambda x: -x["score"])
    watchlist = watchlist[:15]

    return {
        "score": score,
        "level": sent.get("level"),
        "band": band,
        "position": position,
        "seal_rate": seal_rate,
        "break_rate": break_rate,
        "up_count": up_cnt,
        "down_count": down_cnt,
        "break_count": break_cnt,
        "max_board": out.get("ladder", {}).get("max_board"),
        "promotion_2": sent.get("promotion_2"),
        "avg_open_times": avg_open,
        "early_ratio": early_ratio,
        "time_buckets": time_buckets,
        "ladder_tiers": ladder_tiers,
        "watchlist": watchlist,
        "reasons": sent.get("reasons", []),
    }


def build_longhu_analysis(raw):
    """龙虎榜深度分析：进出情况、板块概念聚合、游资席位识别、机构/游资结构。"""
    dt = raw.get("dragon_tiger_all") or {}
    dt_items = dt.get("stock_items", [])
    hm = raw.get("dragon_tiger_hot_money") or {}
    hm_items = hm.get("hot_money_items", [])

    result = {
        "trade_date": dt.get("trade_date") or hm.get("trade_date"),
        "stock_count": dt.get("stock_count") or len(dt_items),
    }

    # ---------- 1. 上榜个股明细（含概念、进出、机构/游资结构、席位标注） ----------
    stocks = []
    for it in dt_items:
        concepts = [c.get("name") for c in (it.get("concept_list") or []) if c.get("name")]
        stocks.append({
            "thscode": it.get("thscode"),
            "ticker": it.get("ticker"),
            "name": it.get("name"),
            "change": it.get("change"),               # 涨跌幅（小数）
            "range_days": it.get("range_days"),       # 上榜天数/连板
            "concepts": concepts,
            "limit_reason": it.get("limit_reason"),
            "net_value": it.get("net_value"),         # 龙虎榜净买入
            "net_rate": it.get("net_rate"),           # 净买占比
            "buy_value": it.get("buy_value"),         # 买入总额
            "sell_value": it.get("sell_value"),       # 卖出总额
            "org_net_value": it.get("org_net_value"),  # 机构净买入
            "hot_money_net_value": it.get("hot_money_net_value"),  # 游资净买入
            "hot_rank": it.get("hot_rank"),           # 热度排名
        })
    # 按净买入额降序
    stocks.sort(key=lambda x: -(x.get("net_value") or 0))
    result["stocks"] = stocks

    # 净买入前10 / 净卖出前10
    result["top_net_buy"] = [s for s in stocks if (s.get("net_value") or 0) > 0][:10]
    result["top_net_sell"] = [s for s in stocks if (s.get("net_value") or 0) < 0][-10:][::-1]

    # ---------- 2. 板块概念聚合（上榜股的概念出现次数 + 净买入合计） ----------
    concept_map = {}
    for s in stocks:
        for c in s["concepts"]:
            if c not in concept_map:
                concept_map[c] = {"name": c, "count": 0, "net_value": 0.0}
            concept_map[c]["count"] += 1
            concept_map[c]["net_value"] += (s.get("net_value") or 0)
    concept_rank = sorted(concept_map.values(),
                          key=lambda x: (-x["count"], -(x["net_value"] or 0)))
    result["concept_rank"] = concept_rank[:20]

    # ---------- 3. 游资席位分析（识别知名游资 + 风格备注 + 操作标的） ----------
    hot_money = []
    for it in hm_items:
        name = it.get("name") or ""
        annot = annotate_alias(name)  # 优先按别名匹配
        rows = it.get("rows") or []
        # 每只操作标的标注买卖结构与概念
        stock_rows = []
        for r in rows:
            stock_rows.append({
                "name": r.get("name"),
                "ticker": r.get("ticker"),
                "thscode": r.get("thscode"),
                "change": r.get("change"),
                "net_value": r.get("net_value"),
                "buy_value": r.get("buy_value"),
                "sell_value": r.get("sell_value"),
                "org_net_value": r.get("org_net_value"),
                "hot_money_net_value": r.get("hot_money_net_value"),
                "concepts": [c.get("name") for c in (r.get("concept_list") or []) if c.get("name")],
                "limit_reason": r.get("limit_reason"),
            })
        hot_money.append({
            "name": name,
            "buying": it.get("buying"),       # 该席位当日买入总额
            "alias": annot["alias"] if annot else None,
            "style": annot["style"] if annot else None,
            "type": annot["type"] if annot else "未识别",
            "desc": annot["desc"] if annot else None,
            "known": annot is not None,       # 是否识别为知名游资
            "stocks": stock_rows,
        })
    # 按买入额降序
    hot_money.sort(key=lambda x: -(x.get("buying") or 0))
    result["hot_money"] = hot_money
    result["hot_money_known_count"] = sum(1 for h in hot_money if h["known"])

    # ---------- 4. 汇总统计 ----------
    total_net = sum((s.get("net_value") or 0) for s in stocks)
    total_org = sum((s.get("org_net_value") or 0) for s in stocks if s.get("org_net_value") is not None)
    org_buy_cnt = sum(1 for s in stocks if (s.get("org_net_value") or 0) > 0)
    org_sell_cnt = sum(1 for s in stocks if (s.get("org_net_value") or 0) < 0)
    result["summary"] = {
        "stock_count": len(stocks),
        "total_net_value": total_net,
        "total_org_net_value": total_org,
        "org_buy_count": org_buy_cnt,
        "org_sell_count": org_sell_cnt,
        "up_count": sum(1 for s in stocks if (s.get("change") or 0) > 0),
        "down_count": sum(1 for s in stocks if (s.get("change") or 0) < 0),
    }

    return result


def build_hot_money_3d(raw):
    """游资席位近3天进出个股资金统计。

    读取 data/hot_money_3d.json（由 fetch_hot_money_3d.py 采集），
    按席位别名聚合近3个交易日：净买入总额、买入/卖出、上榜次数、操作个股明细、偏好概念。
    口径：个股进出资金用 hot_money_item_net_value（该游资在个股上的净买入）。
    """
    import glob as _glob
    # 优先用独立采集的 hot_money_3d.json
    path = os.path.join(DATA_DIR, "hot_money_3d.json")
    if not os.path.exists(path):
        return {"days": [], "seats": [], "seat_count": 0, "note": "无近3日游资数据"}

    with open(path, "r", encoding="utf-8") as f:
        data3 = json.load(f)

    days = data3.get("days", []) or []
    daily = data3.get("daily", {}) or {}

    # 按席位名聚合：{ name: {buy, sell, net, rows_by_date} }
    agg = {}
    for d in days:
        day_data = daily.get(d, {})
        seats = day_data.get("seats", [])
        for s in seats:
            name = (s.get("name") or "").strip()
            if not name:
                continue
            entry = agg.setdefault(name, {
                "name": name, "buy": 0.0, "sell": 0.0, "net": 0.0,
                "days_on_board": 0, "stock_count": 0,
                "daily_net": {},       # {date: net}
                "stocks": [],          # 近3天操作个股明细（去重按 ticker）
                "daily_detail": {},    # {date: [逐股明细]} 用于单游资追踪
                "concepts": {},        # 概念偏好计数
            })
            entry["days_on_board"] += 1
            day_net = 0.0
            seen_tickers = set(x["ticker"] for x in entry["stocks"])
            day_rows = []  # 本日逐股明细
            for r in s.get("rows", []):
                item_net = r.get("hot_money_item_net_value") or 0.0
                # 若 item 字段缺失，退回 hot_money_net_value
                if item_net == 0.0 and r.get("hot_money_net_value"):
                    item_net = r.get("hot_money_net_value")
                buy = max(item_net, 0.0)
                sell = max(-item_net, 0.0)
                entry["buy"] += buy
                entry["sell"] += sell
                entry["net"] += item_net
                day_net += item_net
                # 概念偏好
                for c in (r.get("concepts") or []):
                    if c:
                        entry["concepts"][c] = entry["concepts"].get(c, 0) + 1
                # 逐日明细（保留原始买卖方向，供单游资追踪）
                day_rows.append({
                    "name": r.get("name"),
                    "ticker": r.get("ticker"),
                    "thscode": r.get("thscode"),
                    "change": r.get("change"),
                    "net_value": round(item_net, 2),
                    "buy_value": r.get("buy_value"),
                    "sell_value": r.get("sell_value"),
                    "hot_money_net_value": r.get("hot_money_net_value"),
                    "concepts": (r.get("concepts") or [])[:3],
                    "limit_reason": r.get("limit_reason"),
                })
                # 个股明细（按 ticker 去重，合并多日）
                ticker = r.get("ticker") or r.get("name")
                if ticker not in seen_tickers:
                    seen_tickers.add(ticker)
                    entry["stocks"].append({
                        "name": r.get("name"),
                        "ticker": r.get("ticker"),
                        "change": r.get("change"),
                        "net_value": item_net,
                        "concepts": (r.get("concepts") or [])[:3],
                        "limit_reason": r.get("limit_reason"),
                        "first_date": d,
                    })
                else:
                    # 已在列表，累加净买并记录出现日期
                    for st in entry["stocks"]:
                        if st["ticker"] == ticker:
                            st["net_value"] = (st.get("net_value") or 0.0) + item_net
                            break
            entry["daily_net"][d] = round(day_net, 2)
            entry["daily_detail"][d] = sorted(day_rows, key=lambda x: -(x.get("net_value") or 0))
            entry["stock_count"] = len(entry["stocks"])

    # 转列表，标注知名游资，排序
    seats_out = []
    for name, e in agg.items():
        annot = annotate_alias(name)
        top_concepts = sorted(e["concepts"].items(), key=lambda x: -x[1])[:5]
        seats_out.append({
            "name": name,
            "buy": round(e["buy"], 2),
            "sell": round(e["sell"], 2),
            "net": round(e["net"], 2),
            "days_on_board": e["days_on_board"],
            "stock_count": e["stock_count"],
            "daily_net": e["daily_net"],
            "daily_detail": e["daily_detail"],
            "stocks": sorted(e["stocks"], key=lambda x: -(x.get("net_value") or 0))[:8],
            "concepts": [{"name": k, "count": v} for k, v in top_concepts],
            "alias": annot["alias"] if annot else None,
            "style": annot["style"] if annot else None,
            "type": annot["type"] if annot else "未识别",
            "desc": annot["desc"] if annot else None,
            "known": annot is not None,
        })
    # 按近3天净买入额降序
    seats_out.sort(key=lambda x: -x["net"])

    # 汇总：净买前10、净卖前10
    net_buy = [s for s in seats_out if s["net"] > 0][:10]
    net_sell = sorted([s for s in seats_out if s["net"] < 0], key=lambda x: x["net"])[:10]

    return {
        "days": days,
        "seat_count": len(seats_out),
        "known_count": sum(1 for s in seats_out if s["known"]),
        "seats": seats_out,
        "top_net_buy": net_buy,
        "top_net_sell": net_sell,
    }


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
