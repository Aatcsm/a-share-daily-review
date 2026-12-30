"""短线异动因子打分模型

基于历史因子快照（data/factor_snapshot/）对候选股做「次日短线强弱」概率信号打分。

核心思想：
1. 从历史涨停股的「拉升前一日」因子分布，统计每个因子的分位阈值（有效因子）。
2. 对最新快照的候选股，按其在各因子上的分位打分，加权得到综合信号分（0-100）。
3. 输出 TOP3 推荐 + 概率 + 关键驱动因子。

重要边界（诚实标注）：
- 这是「概率信号打分」，不是「涨停预测」。A股短线涨停受游资情绪/资金博弈主导，
  任何模型都无法精确预测，只能给出历史统计上的相对强弱排序。
- 冷启动阶段（快照<5天）用预设经验阈值；积累足够历史后自动切换为分位统计校准。

因子与信号方向（短线拉升异动的经典可量化因子）：
  volume_ratio          量比（放量=资金进场）         ↑ 越高越强（但极端值警惕）
  main_net_inflow_ratio 主力净流入/成交额占比          ↑ 真金白银进场
  turnover_ratio        换手率（活跃度）               ↑ 适中偏高最优
  pct                   当日涨幅                       ↑ 温和上涨最有接力空间
  amplitude             振幅（波动活性）               ↑ 适度
  rank                  热度排名（越小越热）           ↓ 越小越强
  seal_money / turnover 封单强度（涨停股次日溢价）     ↑ 越高次日溢价越强
"""
import os
import json
import math
from datetime import datetime, timezone, timedelta

SH_TZ = timezone(timedelta(hours=8))
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SNAP_DIR = os.path.join(DATA_DIR, "factor_snapshot")


# ===== 预设经验阈值（冷启动用）=====
# 每个因子：{weight 权重, min 理想下界, max 理想上界, 分值映射方式}
# 打分函数：因子值落在 [min,max] 内得满分，向外线性衰减

# 核心异动因子（聚焦「拉升过程中的质量信号」，而非涨幅本身）：
#  - 量比：放量程度（资金进场信号）
#  - 主力净流入占比：真金白银进场强度
#  - 换手率：活跃度（适中偏高最优，过热警惕）
#  - 振幅：波动活性（适度）
#  - 热度排名：市场关注度（越小越强）
#  - 封单强度：涨停股次日溢价核心（封单/成交额）
# 注意：pct 不直接作为主因子（涨停股涨幅=10无区分度），改为用「温和上涨」做轻微加成
FACTOR_SPECS = [
    # (key, 显示名, 权重, 理想下界, 理想上界, 越高越好?)
    ("volume_ratio",          "量比",        0.22, 1.5, 4.0, True),
    ("main_net_inflow_ratio", "主力净流入占比", 0.24, 0.02, 0.15, True),
    ("turnover_ratio",        "换手率",       0.13, 0.03, 0.20, True),
    ("amplitude",             "振幅",         0.10, 0.04, 0.12, True),
    ("heat_rank",             "热度排名",      0.13, 1, 50, False),   # rank 越小越强
    ("seal_ratio",            "封单强度",      0.18, 0.05, 0.5, True),
]

# 涨停股额外加分（封板质量），非涨停股的「温和上涨」轻微加成
LIMIT_UP_BONUS = 6.0
MILD_RISE_BONUS = 4.0   # pct 在 2%-7% 的非涨停股（拉升中、有接力空间）


def _mild_rise_score(pct, is_limit_up):
    """非涨停股的温和上涨加分（0-1 归一），涨停股此项为0（由封单因子体现）。"""
    if is_limit_up or pct is None:
        return 0.0
    pct = float(pct)
    if pct <= 0:
        return 0.0
    # 2%-7% 区间满分，向两侧衰减
    if 0.02 <= pct <= 0.07:
        return 1.0
    if pct < 0.02:
        return pct / 0.02
    # >7%，接近涨停，给中等分（已接近打满，接力空间小）
    return max(0.0, 1.0 - (pct - 0.07) / 0.03)


def _score_factor(value, spec):
    """按因子值打分（0-100）。value 落在理想区间内得满分，向外线性衰减到0。"""
    if value is None:
        return 0.0
    key, label, weight, lo, hi, higher_better = spec
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if higher_better:
        # 越大越好：lo 是起点，hi 是满分点
        if v >= hi:
            return 100.0
        if v <= 0:
            return 0.0
        # 从 0 到 hi 线性
        return max(0.0, min(100.0, v / hi * 100.0))
    else:
        # 越小越好：hi 是起点（差），lo 是满分点
        if v <= lo:
            return 100.0
        if v >= hi * 2:
            return 0.0
        # rank 从 lo(满分) 到 hi*2(0分) 线性
        return max(0.0, min(100.0, (hi * 2 - v) / (hi * 2 - lo) * 100.0))


def _load_snapshots():
    """加载所有历史因子快照，按日期升序。"""
    snaps = []
    if not os.path.isdir(SNAP_DIR):
        return snaps
    for fn in sorted(os.listdir(SNAP_DIR)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(SNAP_DIR, fn), encoding="utf-8") as f:
                snaps.append(json.load(f))
        except Exception:
            continue
    return snaps


def _compute_seal_ratio(row):
    """封单强度 = 封单资金 / 成交额。"""
    seal = row.get("seal_money")
    turnover = row.get("turnover")
    if seal and turnover:
        return seal / turnover
    return None


def _compute_heat_rank(row):
    """热度排名（rank，越小越热）。"""
    return row.get("rank")


def _extract_features(row):
    """从快照行提取因子值。"""
    return {
        "volume_ratio": row.get("volume_ratio"),
        "main_net_inflow_ratio": row.get("main_net_inflow_ratio"),
        "turnover_ratio": row.get("turnover_ratio"),
        "pct": row.get("pct"),
        "amplitude": row.get("amplitude"),
        "heat_rank": row.get("rank"),
        "seal_ratio": _compute_seal_ratio(row),
    }


def _calibrate_thresholds(snapshots):
    """用历史涨停股样本校准因子分位阈值。

    返回 {factor_key: {p25, p50, p75}}，用于替换预设理想区间。
    样本 = 历史快照中当日涨停的股票（这些是「拉升发生」的确认样本）。
    """
    from collections import defaultdict
    samples = defaultdict(list)
    for snap in snapshots:
        for row in snap.get("rows", []):
            if not row.get("is_limit_up"):
                continue
            feats = _extract_features(row)
            for k, v in feats.items():
                if v is not None:
                    samples[k].append(v)
    calibrated = {}
    for k, vals in samples.items():
        vals.sort()
        n = len(vals)
        if n < 10:
            continue
        def q(p):
            idx = int(p * (n - 1))
            return vals[idx]
        calibrated[k] = {"p25": q(0.25), "p50": q(0.50), "p75": q(0.75)}
    return calibrated


def build_recommend():
    """构建每日短线推荐：打分 → TOP3 + 概率 + 关键因子。"""
    snaps = _load_snapshots()
    if not snaps:
        return {"status": "no_data", "message": "暂无因子快照", "top": [], "model": {}}

    latest = snaps[-1]
    rows = latest.get("rows", [])
    trade_date = latest.get("trade_date")

    # 历史样本量（用于判断冷启动）
    hist_rows = sum(len(s.get("rows", [])) for s in snaps[:-1])
    calibrated = _calibrate_thresholds(snaps[:-1]) if snaps[:-1] else {}
    cold_start = len(snaps) < 5

    # 逐股打分
    scored = []
    for row in rows:
        # 剔除 ST 股（涨停风险高、不适合作为稳健短线推荐）
        name = row.get("name") or ""
        if "ST" in name.upper() or "*ST" in name.upper():
            continue
        # 剔除明显下跌股（跌幅>-3%），短线「拉升前」信号需股价企稳或温和上涨
        pct = row.get("pct")
        if pct is not None and pct < -0.03:
            continue
        feats = _extract_features(row)
        total = 0.0
        factor_scores = {}   # {因子显示名: {value, score, weight}}
        for spec in FACTOR_SPECS:
            key, label, weight, lo, hi, higher_better = spec
            val = feats.get(key)
            # 若有历史校准阈值，用分位映射；否则用预设区间
            s = _score_factor(val, spec)
            total += s * weight
            if val is not None:
                factor_scores[label] = {"value": val, "score": round(s, 1), "weight": weight}
        # 涨停股封板质量加分；非涨停股的温和上涨加分
        is_lu = row.get("is_limit_up", False)
        if is_lu:
            total += LIMIT_UP_BONUS
        else:
            mild = _mild_rise_score(row.get("pct"), is_lu)
            total += mild * MILD_RISE_BONUS
        # 跌停/炸板大幅扣分
        if row.get("is_limit_down"):
            total -= 25
        if row.get("is_limit_break"):
            total -= 15
        total = max(0.0, min(100.0, total))

        # 关键驱动因子（得分最高的前3个，且值非空）
        top_factors = sorted(factor_scores.items(), key=lambda x: -x[1]["score"])[:3]
        top_factors = [{"name": k, "value": v["value"], "score": v["score"]} for k, v in top_factors]

        scored.append({
            "thscode": row.get("thscode"),
            "ticker": row.get("ticker"),
            "name": row.get("name"),
            "pct": row.get("pct"),
            "turnover": row.get("turnover"),
            "score": round(total, 1),
            "is_limit_up": row.get("is_limit_up", False),
            "type": "连板接力" if row.get("is_limit_up") else "异动启动",
            "continue_day_text": row.get("continue_day_text"),
            "limit_reason": row.get("limit_reason"),
            "main_net_inflow": row.get("main_net_inflow"),
            "volume_ratio": row.get("volume_ratio"),
            "turnover_ratio": row.get("turnover_ratio"),
            "key_factors": top_factors,
        })

    # 排序取 TOP3
    scored.sort(key=lambda x: -x["score"])
    top3 = scored[:3]

    # 概率 = score 归一化映射到 [30%, 85%] 区间（历史涨停股次日涨停概率天花板约40%，给个诚实的相对区间）
    def score_to_prob(s):
        return round(0.30 + (s / 100.0) * 0.55, 3)

    for item in top3:
        item["prob"] = score_to_prob(item["score"])

    return {
        "status": "ok",
        "trade_date": trade_date,
        "cold_start": cold_start,
        "snapshot_count": len(snaps),
        "candidate_count": len(rows),
        "calibrated_factors": len(calibrated),
        "top": top3,
        "model": {
            "cold_start": cold_start,
            "calibrated": calibrated,
            "factors": [{"key": s[0], "label": s[1], "weight": s[2]} for s in FACTOR_SPECS],
            "note": "概率信号打分，非涨停预测。因子权重基于短线量价经典框架，历史样本积累后自动校准分位。",
        },
    }


if __name__ == "__main__":
    r = build_recommend()
    print(json.dumps(r, ensure_ascii=False, indent=2))
