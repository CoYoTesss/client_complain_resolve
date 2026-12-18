"""把《客诉登记-问题汇总.xlsx》提炼的 9 类问题配置导入到 cfg_* 表。

- 仅在对应配置表为空时写入，不覆盖用户在前端的修改。
- 可重复运行，幂等。
- 管理员、群、负责人留空，由用户在前端填写。
"""
import json
import config as cfgmod
from state import State

# 来源：客诉登记-问题汇总.xlsx 的「问题汇总」与「客服标准回复」子表
ISSUE_CONFIG = [
    {
        "issue_type": "品质不良",
        "depts": ["品控", "采购"],
        "keywords": ["烂", "坏", "变质", "腐烂", "发黑", "发霉", "不新鲜", "异味", "压坏", "品质"],
        "reply": "您好，您反馈的商品品质问题我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "错发/品牌不符",
        "depts": ["计调", "仓储分拣", "配送"],
        "keywords": ["错发", "发错", "品种不符", "品牌不符", "不是这个牌子", "拿错", "给错"],
        "reply": "您好，您反馈的发错/品牌不符问题我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "数量短缺",
        "depts": ["仓储分拣", "配送"],
        "keywords": ["少", "缺", "漏配", "少了", "数量不对", "不够", "不足"],
        "reply": "您好，您反馈的数量短缺问题我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "规格不符",
        "depts": ["计调", "品控", "仓储分拣"],
        "keywords": ["规格", "大小不对", "尺寸", "规格不符", "偏大", "偏小"],
        "reply": "您好，您反馈的规格不符问题我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "退换要求",
        "depts": ["客服销售", "计调"],
        "keywords": ["退货", "换货", "退", "换", "退换"],
        "reply": "您好，您的退换需求我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "其他",
        "depts": ["计调", "仓储分拣"],
        "keywords": ["沟通不清", "点位错投", "临时调整"],
        "reply": "您好，您反馈的问题我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "加工不符",
        "depts": ["加工"],
        "keywords": ["加工", "切块", "去皮", "去骨", "绞肉", "对半切", "切法", "加工不符"],
        "reply": "您好，您反馈的加工不符问题我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "异物卫生",
        "depts": ["品控", "采购"],
        "keywords": ["异物", "脏", "卫生", "虫子", "头发", "药残", "不洁"],
        "reply": "您好，您反馈的异物卫生问题我们已收到，正在核实，稍后回复您。",
    },
    {
        "issue_type": "包装资质",
        "depts": ["品控", "采购"],
        "keywords": ["包装", "资质", "标签", "合格证", "检测报告", "生产日期"],
        "reply": "您好，您反馈的包装资质问题我们已收到，正在核实，稍后回复您。",
    },
]

# 7 个部门（负责人用户名留空，等用户在前端填）
DEPARTMENTS = ["品控", "采购", "计调", "仓储分拣", "配送", "加工", "客服销售"]


def seed():
    cfg = cfgmod.load_config()
    st = State(cfg["db_path"])
    added = {"issue_types": 0, "depts": 0, "groups": 0}

    # 群：仅当配置表为空时，把 config.yaml 里的群导入（直接读 yaml，避免 effective_config 覆盖）
    if not st.get_cfg_groups():
        import yaml
        with open(cfgmod.BASE_DIR / "config.yaml", "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        groups = [{"chat_name": g.get("chat_name"), "customer_name": g.get("customer_name", ""),
                   "enabled": g.get("enabled", True)} for g in raw.get("groups", []) if g.get("chat_name")]
        if groups:
            st.replace_cfg_groups(groups)
            added["groups"] = len(groups)

    # 问题类别映射：仅当配置表为空时导入
    if not st.get_cfg_issue_depts():
        mapping, keywords, replies = [], {}, {}
        for it in ISSUE_CONFIG:
            name = it["issue_type"]
            for d in it["depts"]:
                mapping.append({"issue_type": name, "dept_name": d})
            keywords[name] = it["keywords"]
            replies[name] = it["reply"]
        st.replace_cfg_issue_depts(mapping, keywords, replies)
        added["issue_types"] = len(ISSUE_CONFIG)

    # 部门：仅当没有负责人配置时，建空壳行（用户名留空，前端补全）
    existing_depts = {(d["dept_name"], d["owner_name"]) for d in st.get_cfg_departments()}
    new_depts = [{"dept_name": d, "owner_name": ""} for d in DEPARTMENTS
                 if not any(dn == d for dn, _ in existing_depts)]
    if new_depts:
        # 追加而非替换，保留用户已填的负责人
        rows = [{"dept_name": d["dept_name"], "owner_name": d["owner_name"]}
                for d in st.get_cfg_departments()] + new_depts
        st.replace_cfg_departments(rows)
        added["depts"] = len(new_depts)

    return added


if __name__ == "__main__":
    r = seed()
    print(f"[seed] 导入问题类别 {r['issue_types']} 类，部门空壳 {r['depts']} 个，群 {r['groups']} 个")
