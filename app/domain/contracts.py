PROFILE = {
    "title": "瓦汊纸包·批发询价分流",
    "summary": "瓦汊纸包的 14 人批发团队对照等箱价与零余量排序。商采账户在同一门户只能进入一个实验，询价失败按已登记的曝光归因，触线即回落到基础排法。",
    "direction": "A/B 实验流量互斥与在线熔断",
    "object": "瓦楞纸箱批发询价选型页的账户曝光与报价回执",
    "outcome": "含稳定分流、精确曝光归因和熔断回落原因的整垛选型清单",
    "workflow": [
        "08:45 按供货点同步整垛箱规、含税金额和每垛箱数。",
        "09:00 同门户的整垛排序与加急排序实验登记互斥组。",
        "09:10 商采客户提交板型和需要箱数，记录首次选型曝光。",
        "09:20 报价队回传接受或失败，只核算经源请求登记的回执。",
        "09:30 实验达到样本与失败率阈值后，后续访问直接回落。",
        "10:00 值班员复核控制组基线和独立实验的分流边界。",
    ],
}

RECORDS = [
    {"id": "CT-40", "kind": "offer", "board": "eb", "pack": 48, "price": 7990, "lead": 1, "active": True},
    {"id": "CT-50", "kind": "offer", "board": "eb", "pack": 100, "price": 15500, "lead": 2, "active": True},
    {"id": "CT-70", "kind": "offer", "board": "eb", "pack": 100, "price": 9300, "lead": 1, "active": False},
    {"id": "CT-81", "kind": "offer", "board": "bc", "pack": 32, "price": 4800, "lead": 3, "active": True},
    {"id": "CT-86", "kind": "offer", "board": "eb", "pack": 120, "price": 19400, "lead": 0, "active": True},
    {"id": "trial-fill", "kind": "experiment", "state": "open", "epoch": 1, "surface": "bulk"},
    {"id": "trial-lead", "kind": "experiment", "state": "open", "epoch": 1, "surface": "bulk"},
    {"id": "trial-showroom", "kind": "experiment", "state": "open", "epoch": 1, "surface": "showroom"},
]

POLICY = {
    "routing_salt": "wholesale-2026q4-0", "min_count": 2, "bad_basis_points": 5000,
    "bad_lift_basis_points": 2500,
    "surfaces": {"bulk": [["trial-fill", 8500, "fill"], ["trial-lead", 1500, "lead"]],
                 "showroom": [["trial-showroom", 10000, "lead"]]},
}
OTHER_POLICY = {**POLICY, "min_count": 4}
REQUEST = {"board": "eb", "boxes": 100, "surface": "bulk"}
DEMOS = [(REQUEST, "CT-50"), ({"board": "bc", "boxes": 32}, "CT-81"),
         ({"board": "ef", "boxes": 32}, None), ({"board": "eb", "boxes": 48, "days": 1}, "CT-40")]

COMMANDS = {
    "store_impression": "为认证账户保存互斥分流的询价曝光，仅可写入本人请求。",
    "accept_quote_receipt": "用曝光编号和被选纸箱登记报价结果，有足够证据时切断变化组。",
    "experiment_status": "逐实验查看当前启停状态和控制组、变化组计数。",
    "halt_experiment": "立即关闭指定实验并保留稳定分组标识，后续流量回落。",
}
VIEWER_COMMANDS = ("store_impression",)
PUBLISHER_COMMANDS = ("accept_quote_receipt", "halt_experiment")

# Sample-sheet defaults: the showroom batch of 96 households, each asking for 100 EB boxes.
FOCUS_PAPER = "CT-50"
SAMPLE_REQUEST = {"board": "eb", "boxes": 100, "surface": "showroom"}
