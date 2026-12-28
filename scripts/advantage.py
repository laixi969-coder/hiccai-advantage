#!/usr/bin/env python3
"""Evaluate independent binary contrasts for one scoped advantage decision."""
import argparse
from html import escape
import json
from math import isfinite, log, sqrt
from pathlib import Path
import re
from string import Template


# Each contrast has its own question, business threshold and missing-evidence action.
CHECKS = (
    ("先行增选", "仅我", "原局", "增选", "销售在同价、同曝光下对照原方案和改动方案，按全部分组对象统计成交。"),
    ("跟进后增选", "双方", "仅对手", "增选", "销售先查顾客会改选谁。让该备选也提供同类结果，随机比较我方改与不改时的成交率。"),
    ("自身达标", "我方", None, "达标", "运营在目标负载下抽查所有履约任务，核对承诺兑现率。"),
    ("跟进后领先", "我方", "对手", "领先", "运营用同一达标口径比较双方，纳入对手实现相同结果的其他做法。"),
    ("能力贡献", "我方", "停用", "能力", "运营在隔离演练中只切换所称能力，保持人员、承诺和负载一致。"),
    ("复测达标", "复测我方", None, "达标", "运营在期限末以新样本复测兑现率，保留所有失败记录。"),
    ("复测领先", "复测我方", "复测对手", "领先", "运营在期限末对照双方新样本，查对手是否已追平。"),
)
ARMS = {key for _, a, b, _, _ in CHECKS for key in (a, b) if key}
LIMITS = {r[3] for r in CHECKS}
STATES = ("通过", "待核", "不通过")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("存在重复字段")
    return obj


def fields(obj, keys, optional=()):
    if not isinstance(obj, dict):
        raise ValueError("预期对象")
    missing = set(keys) - obj.keys()
    extra = obj.keys() - set(keys) - set(optional)
    if missing or extra:
        raise ValueError(f"缺少字段 {sorted(missing)}，未知字段 {sorted(extra)}")
    for key in set(keys) - {"候选", "阈值", "记录"}:
        if not isinstance(obj[key], str) or not obj[key].strip():
            raise ValueError(f"{key} 应为非空文本")


def rate(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}/[0-9]{1,15}", value):
        raise ValueError("组计数应为成功数/总数，未测请省略")
    x, n = map(int, value.split("/"))
    if not n or x > n:
        raise ValueError("组计数超过范围")
    return 100*x/n, 1/n


def evaluate(row, k):
    fields(row, "名称 需求 能力 对标 跟进 指标 期限 设计 约束 核查 阈值 记录".split())
    if row["约束"] not in STATES or row["设计"] not in ("随机", "观察"):
        raise ValueError("约束或设计取值有误")
    limits, records = row["阈值"], row["记录"]
    fields(limits, [], LIMITS)
    fields(records, [], ARMS)
    for value in limits.values():
        if type(value) not in (int, float) or not 0 < value <= 100 or not isfinite(value):
            raise ValueError("阈值必须大于 0 且不超过 100")
    groups = {key: rate(v) for key, v in records.items()}
    tests = []
    for name, a, b, metric, follow in CHECKS:
        limit = limits.get(metric)
        test = {"项目": name, "单位": "个百分点" if b else "%", "门槛": limit,
                "状态": "未测", "补证": follow}
        if a in groups and (not b or b in groups):
            x, w = groups[a]
            y, v = groups[b] if b else (0, 0)
            delta = x - y
            test.update(估计=round(delta, 4), 状态="仅观察")
            if row["设计"] == "随机":
                radius = 100*sqrt(log(2*k/.05)*(w+v)/2)
                lo, hi = max(-100 if b else 0, delta-radius), min(100, delta+radius)
                test["范围"] = [round(lo, 4), round(hi, 4)]
                test["状态"] = ("未定门槛" if limit is None else "通过" if lo >= limit
                              else "未过" if hi < limit else "待复测")
                if limit is None:
                    test["补证"] = "先约定足以改变决策的最低标准，再用新样本复测。"
        tests.append(test)
    failures = [t for t in tests if t["状态"] == "未过"]
    pending = [t for t in tests if t["状态"] != "通过"]
    if row["约束"] == "不通过":
        status, action = "约束未过", "先解决成本、供给或准入问题，再评估是否主打。"
    elif failures:
        reason = failures[0]
        status = {"跟进后领先": "跟进后差距不足", "复测领先": "复测差距不足",
                  "自身达标": "先补交付", "复测达标": "先补交付",
                  "能力贡献": "能力贡献未达门槛"}.get(reason["项目"], "改选幅度不足")
        action = reason["补证"]
    elif pending:
        status, action = "待验证", pending[0]["补证"]
    elif row["约束"] == "待核":
        status, action = "约束待核", "财务与运营分别核对贡献、可用产能和履约风险。"
    else:
        status = "期限内通过"
        action = (f'运营在下一周期按同等负载复测。若我方达标率下界低于 {limits["达标"]}%，'
                  f'或双方差距下界低于 {limits["领先"]} 个百分点，撤回主打建议。')
    out = {**row, "核验": tests, "结论": status, "下一步": action}
    if "双方" in groups and "原局" in groups:
        out["双方相对原局百分点"] = round(groups["双方"][0] - groups["原局"][0], 4)
    return out


def analyze(data):
    fields(data, "项目 性质 场景 先守住 底线 依据 候选".split())
    if data["性质"] not in ("模拟", "实测") or data["底线"] not in STATES:
        raise ValueError("性质或底线取值有误")
    if not isinstance(data["候选"], list) or not data["候选"]:
        raise ValueError("至少填写一个候选")
    k = len(CHECKS) * len(data["候选"])
    rows = [evaluate(r, k) for r in data["候选"]]
    if len({r["名称"].strip() for r in rows}) != len(rows):
        raise ValueError("候选名称重复")
    passed = [r for r in rows if r["结论"] == "期限内通过"]
    pending = [r for r in rows if r["结论"] == "待验证"]
    pick = None
    if data["底线"] != "通过":
        result, follow = "先核查入围条件", "先逐项核查底线，未确认前暂停主打。"
    elif len(passed) == 1:
        pick = passed[0]["名称"]
        result = ("模拟入选 · " if data["性质"] == "模拟" else "建议主打 · ") + pick
        follow = passed[0]["下一步"]
        if passed[0]["双方相对原局百分点"] <= 0:
            follow = "双方跟进后没有超过原局，先查防守价值和新增成本，不能推断销量增长。"
    elif passed:
        result = "多项通过，暂不强排"
        follow = "销售在同价同场景直接比较通过项，以真实成交和履约成本决定先做哪一项。"
    else:
        result = "暂无可确认的尖刀优势"
        if len(rows) == 1:
            follow = rows[0]["下一步"]
        elif len(pending) == 1:
            follow = pending[0]["名称"] + " · " + pending[0]["下一步"]
        elif all(r["结论"] in ("跟进后差距不足", "复测差距不足") for r in rows):
            follow = "运营先查对手追平的区域、时段和实现方式。仅在仍有客户受阻的场景重新做同负载对照。"
        else:
            follow = "复核各项未过的证据。选出最可能改变交付结果的环节，先做一次受控对照。"
    return {**data, "候选": rows, "预留比较数": k, "入选方向": pick,
            "主打": pick if data["性质"] == "实测" else None, "结论": result, "下一步": follow}


def number(value, signed=False):
    if value is None:
        return "未测"
    return ("+" if signed and value > 0 else "") + f"{value:.2f}".rstrip("0").rstrip(".")


def render(data):
    rows, stories, audit = [], [], []
    pick = data["入选方向"]
    reason = "先核对入围条件和交付约束，再选择主打方向。"
    if not pick and data["底线"] == "通过":
        reason = ("直接比较通过项，再决定优先级。" if data["结论"].startswith("多项") else
                  "还未同时证实顾客会改选、我方交付领先、对手跟进后仍能守住，或经营约束尚未通过。")
    for item in data["候选"]:
        t = {key: escape(value) for key, value in item.items() if isinstance(value, str)}
        g = item["记录"]
        tests = item["核验"]
        selected = pick == item["名称"]
        tag = ' class="selected"' if selected else ""
        def gain(i):
            return number(tests[i].get("估计"), True)
        def percent(key):
            return number(rate(g[key])[0]) + "%"
        rows.append(f'<tr{tag}><td>{t["名称"]}</td><td>{gain(0)}</td><td>{gain(1)}</td>'
                    f'<td>{gain(6)}</td><td>{t["结论"]}</td></tr>')
        if selected:
            reason = (f'{t["跟进"]}。仅对方提供时，我方成交率为 {percent("仅对手")}，'
                      f'双方都提供时为 {percent("双方")}。期末我方履约率仍领先 '
                      f'{number(tests[6]["估计"])} 个百分点。')
        elif len(data["候选"]) == 1 and data["底线"] == "通过":
            if "估计" in tests[0] and "估计" not in tests[1]:
                reason = (f'成交率从 {percent("原局")} 变为 {percent("仅我")}。'
                          '目前只有对手未跟进时的选择记录，仍需验证相同条件下的差距。')
            else:
                reason = t["名称"] + " · " + t["结论"]
        evidence = []
        if "我方" in g and "对手" in g:
            evidence.append(f'{t["指标"]}，我方 {percent("我方")}，对手 {percent("对手")}。')
        if "停用" in g and "我方" in g:
            evidence.append(f'停用关键能力时我方为 {percent("停用")}。')
        if tests[4]["状态"] == "待复测":
            evidence.append("对照尚不能证明该能力带来了所需改善。")
        if "复测我方" in g and "复测对手" in g:
            evidence.append(f'期末双方分别为 {percent("复测我方")} 和 {percent("复测对手")}。')
        if "双方相对原局百分点" in item:
            change = item["双方相对原局百分点"]
            if change == 0:
                evidence.append(f'双方都提供后，成交率回到原来的 {percent("原局")}，有防守价值。')
            elif change < 0:
                evidence.append("双方改动后我方成交率低于原局，先核防守价值。")
        if not evidence:
            evidence.append(f'尚缺交付对照。需核验{t["指标"]}。')
        stories.append(f'<div{tag}><h3>{t["名称"]}</h3><p>{t["能力"]}。</p>'
                       f'<p>{"".join(evidence)}</p><small>{t["核查"]}</small></div>')
        audit.append(f'<h3>{t["名称"]} · {t["设计"]}</h3><p>{t["需求"]}。对标{t["对标"]}。'
                     f'{t["跟进"]}。期限为{t["期限"]}。约束{t["约束"]}。</p>')
        audit.append('<p>' + '　'.join(f'{key} {value}' for key, value in g.items()) + '</p>')
        if "双方相对原局百分点" in item:
            audit.append(f'<p>双方相对原局的成交率变化为 {number(item["双方相对原局百分点"], True)} 个百分点，只作描述。</p>')
        audit.append('<table><thead><tr><th>核验项</th><th>估计</th><th>区间</th><th>门槛</th><th>结论</th></tr></thead><tbody>')
        for test in tests:
            unit = "%" if test["单位"] == "%" else ""
            interval = " 至 ".join(number(x) for x in test.get("范围", [])) or "—"
            val = number(test.get("估计")) + unit if "估计" in test else "未测"
            limit = number(test["门槛"]) + unit if test["门槛"] is not None else "未定"
            audit.append(f'<tr><td>{test["项目"]}</td><td>{val}</td><td>{interval}</td>'
                         f'<td>{limit}</td><td>{test["状态"]}</td></tr>')
        audit.append('</tbody></table>')
    if data["底线"] == "通过" and len(data["候选"]) > 1 and all(
            r["结论"] in ("跟进后差距不足", "复测差距不足") for r in data["候选"]):
        reason = "对手已经能交付同类结果。即使顾客看重这些功能，双方差距仍未达到事先约定的领先幅度。"
    if data["底线"] == "通过" and not pick and any(
            r["结论"] == "待验证" and r["核验"][4]["状态"] == "待复测" for r in data["候选"]):
        reason = "能力对照还不够明确。即便履约领先，也要查明究竟是哪项能力带来了改善。"
    template = Path(__file__).resolve().parents[1] / "assets" / "card.html"
    return Template(template.read_text(encoding="utf-8")).substitute(
        project=escape(data["项目"]), scope=escape(data["场景"]), guard=escape(data["先守住"]),
        kind="模拟案例" if data["性质"] == "模拟" else "实测记录", headline=escape(data["结论"]),
        reason=reason, rows="".join(rows), stories="".join(stories), next_step=escape(data["下一步"]),
        source=escape(data["依据"]), audit="".join(audit), count=data["预留比较数"])


def main():
    parser = argparse.ArgumentParser(description="核验尖刀优势，示例见 assets/rental.json")
    parser.add_argument("file", type=Path)
    parser.add_argument("--html", action="store_true", help="生成离线决策卡")
    args = parser.parse_args()
    try:
        data = json.loads(args.file.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
        result = analyze(data)
        print(render(result) if args.html else json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
